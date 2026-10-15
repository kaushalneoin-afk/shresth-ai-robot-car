"""ESP32 serial link abstractions.

- `LoopbackLink`: in-memory transport for tests and simulations.
- `SimulatedEsp32`: an in-band ESP32 simulator (ping/pong, motor ACK, battery,
  sonar, estop). Lets the full safety chain run end-to-end with no hardware.
- `SerialLink`: real pyserial transport (hardware-test mode only).
- `Esp32LinkClient`: the ONLY high-level API for sending frames; frames are
  produced by checkerboard-controller -> safety gate -> protocol encoder and
  written here. Nothing else in the app may touch the link.
"""

from __future__ import annotations

import logging
import threading
import time
from abc import ABC, abstractmethod

from app.communication.protocol import (
    DiagCommand,
    Frame,
    FrameType,
    ProtocolError,
    StatusFlags,
    build_battery_poll,
    build_diag,
    build_diag_resp,
    build_motor,
    build_sonar_all,
    build_status,
    decode_frame,
    encode_message,
    parse_battery,
    parse_diag,
    parse_diag_resp,
    parse_motor,
    parse_sonar,
    parse_status,
)

logger = logging.getLogger("robot.communication")


class LinkError(ConnectionError):
    """Link-level failure (unplugged, timeout, malformed stream)."""


class LinkBase(ABC):
    """Raw byte transport for complete frames (each call transfers one frame)."""

    name: str = "link"

    @abstractmethod
    def open(self) -> None:
        raise NotImplementedError

    @abstractmethod
    def close(self) -> None:
        raise NotImplementedError

    @abstractmethod
    def write_frame(self, frame: bytes) -> None:
        raise NotImplementedError

    @abstractmethod
    def read_frame(self, timeout_s: float) -> bytes:
        raise NotImplementedError

    @property
    @abstractmethod
    def is_open(self) -> bool:
        raise NotImplementedError

    def wait_ready(self, timeout_s: float = 5.0) -> None:
        """Called after `open`; blocks until the peer actually answers.

        In-memory transports are live the instant they open, so the default is
        a no-op. Only a real serial link has to wait it out.
        """
        return None


class LoopbackLink(LinkBase):
    """In-memory transport: write appends to `outbox`, read pops `inbox`."""

    name = "loopback"

    def __init__(self) -> None:
        self.outbox: list[bytes] = []
        self.inbox: list[bytes] = []
        self._open = False

    def open(self) -> None:
        self._open = True

    def close(self) -> None:
        self._open = False

    def write_frame(self, frame: bytes) -> None:
        self.outbox.append(frame)

    def read_frame(self, timeout_s: float = 0.5) -> bytes:  # noqa: ARG002
        if not self.inbox:
            raise LinkError("no frame in loopback inbox")
        return self.inbox.pop(0)

    @property
    def is_open(self) -> bool:
        return self._open

    def inject(self, frame: bytes) -> None:
        self.inbox.append(frame)


class SerialLink(LinkBase):
    """Real serial transport to the ESP32. ONLY usable in hardware-test mode."""

    name = "serial"

    def __init__(self, port: str, baudrate: int = 115200, rx_timeout_s: float = 0.5) -> None:
        self.port = port
        self.baudrate = baudrate
        self.rx_timeout_s = rx_timeout_s
        self._serial = None
        self._open = False

    def open(self) -> None:
        if self._open:
            return
        try:
            import serial
        except ImportError as exc:
            raise LinkError("pyserial not installed; cannot open serial link") from exc
        try:
            # Configure the modem lines BEFORE opening, not after. The
            # constructor form opens the port immediately, and the kernel
            # asserts DTR on open; on the ESP32-S3 USB-Serial/JTAG that pulse
            # resets the chip mid-session, so it stops ACKing through its boot
            # and the Pi heartbeat watchdog fires.
            self._serial = serial.Serial()
            self._serial.port = self.port
            self._serial.baudrate = self.baudrate
            self._serial.timeout = self.rx_timeout_s
            self._serial.dtr = False
            self._serial.rts = False
            self._serial.open()
            self._serial.reset_input_buffer()
        except (serial.SerialException, OSError, ValueError) as exc:
            raise LinkError(f"cannot open {self.port}: {exc}") from exc
        self._open = True

    def close(self) -> None:
        if self._serial is not None:
            try:
                self._serial.close()
            finally:
                self._serial = None
                self._open = False

    def wait_ready(self, timeout_s: float = 5.0) -> None:
        """Absorb the ESP32 boot window before the session is declared usable.

        Opening the tty pulses DTR, and the ESP32-S3's native USB resets on
        that. Without this wait the runtime arms its 2 s heartbeat watchdog
        against a chip that is still booting, which is what surfaced as the
        logged "OPEN FAULT — Pi/ESP32 link heartbeat loss".
        """
        deadline = time.monotonic() + timeout_s
        probe = encode_message(FrameType.PING, b"", seq=0)
        while True:
            try:
                self.write_frame(probe)
                resp = decode_frame(self.read_frame(0.3))
                if resp.frame_type is FrameType.PONG:
                    return
            except (LinkError, ProtocolError):
                pass
            if time.monotonic() >= deadline:
                raise LinkError(
                    f"ESP32 did not answer PING within {timeout_s:.1f}s of opening {self.port}"
                )
            time.sleep(0.1)

    def write_frame(self, frame: bytes) -> None:
        if self._serial is None or not self._open:
            raise LinkError("serial link is not open")
        self._serial.write(frame)
        self._serial.flush()

    def read_frame(self, timeout_s: float = 0.5) -> bytes:
        if self._serial is None or not self._open:
            raise LinkError("serial link is not open")
        self._serial.timeout = timeout_s
        # Read until we hold the 5-byte header. The ESP32 firmware emits
        # complete frames synchronously in reply, but the link may carry stray
        # bytes; resynchronize on the AA55 sync marker instead of failing.
        header = self._serial.read(5)
        if len(header) < 5:
            raise LinkError("no frame from ESP32 within timeout")
        if header[:2] != b"\xAA\x55":
            sync = header.find(b"\xAA\x55")
            if sync >= 0:
                header = header[sync:]
            else:
                while True:
                    b = self._serial.read(1)
                    if not b:
                        raise LinkError("bad sync bytes (never resynced)")
                    header = header[1:] + b
                    if header[:2] == b"\xAA\x55":
                        break
        payload_len = header[4]
        payload = self._serial.read(payload_len + 1)
        if len(payload) != payload_len + 1:
            raise LinkError("truncated frame from ESP32")
        return header + payload

    @property
    def is_open(self) -> bool:
        return self._open


# --------------------------------------------------------------------------- #
# Simulated ESP32 (in-band responder)
# --------------------------------------------------------------------------- #


class SimulatedEsp32(LinkBase):
    """Acts as the ESP32: replies to PING/PONG, ACKs MOTOR, serves battery
    and sonar telemetry, and latches an e-stop. Values are simulated.

    Mirrors the phase-2 firmware behaviour closely: STATUS replies carry a
    fault-flag bank plus an uptime timestamp, DIAG commands answer from a
    virtual pin map / counters, and an optional watchdog/stall flag can be
    forced for link-level tests.
    """

    name = "simulated-esp32"
    fw_version = "sim-2.1.0"

    def __init__(
        self,
        battery_mv: int = 7_800,
        ultrasonic_cm: dict[str, float] | None = None,
        seed_seq: int = 0,
    ) -> None:
        self.battery_mv = battery_mv
        self.ultrasonic_cm = ultrasonic_cm or {
            "front_left": 120.0,
            "front_center": 34.0,
            "front_right": 85.0,
            "rear": 200.0,
        }
        self._to_host: list[bytes] = []
        self._open = False
        self.motor_log: list[tuple[int, int, bool]] = []
        self.last_motor: tuple[int, int, bool] | None = None
        self.estop_latched = False
        self.watchdog_stall = False
        self.last_heartbeat_seq: int | None = None
        self._seq = seed_seq
        self._uptime_ms = 0
        self._stats = {"frames_rx": 0, "crc_errors": 0, "nacks": 0, "estops": 0}

    def open(self) -> None:
        self._open = True

    def close(self) -> None:
        self._open = False

    @property
    def is_open(self) -> bool:
        return self._open

    def write_frame(self, frame: bytes) -> None:
        if not self._open:
            raise LinkError("simulated esp32 not open")
        parsed = decode_frame(frame)  # lets missing-corrupt frames fail loudly
        self._handle(parsed)

    def read_frame(self, timeout_s: float = 0.5) -> bytes:  # noqa: ARG002
        if not self._to_host:
            raise LinkError("simulated esp32 produced no reply")
        return self._to_host.pop(0)

    # -- new firmware behaviour ------------------------------------------- #

    @property
    def status_flags(self) -> int:
        flags = StatusFlags.POWERED_ON
        if self.estop_latched:
            flags |= StatusFlags.ESTOP_LATCHED
        if self.watchdog_stall:
            flags |= StatusFlags.WATCHDOG_STOP
        if self.battery_mv < 6_200:
            flags |= StatusFlags.BATTERY_CRITICAL
        elif self.battery_mv < 6_600:
            flags |= StatusFlags.BATTERY_LOW
        return flags.value

    def _reply(self, frame_type: FrameType, payload: bytes = b"") -> None:
        self._seq = (self._seq + 1) & 0xFF
        self._to_host.append(encode_message(frame_type, payload, seq=self._seq))

    def _diag(self, sub: int) -> str:
        lines = {
            DiagCommand.INFO: (
                f"piebot-esp32 {self.fw_version}; uptime_ms={self._uptime_ms}"
            ),
            DiagCommand.PINS: (
                # identical keyword layout to the firmware diag PINS reply
                "m12,13,14,8,10,11 s4,16,18,21,6,17,5,7 a9 e1 l2"
            ),
            DiagCommand.STATS: (
                f"frx={self._stats['frames_rx']} ce={self._stats['crc_errors']} "
                f"na={self._stats['nacks']} es={self._stats['estops']} mo=0"
            ),
            DiagCommand.WATCHDOG_CFG: "hb_to=2000ms obs=15cm bav=6200/6600 pwm=1000",
            DiagCommand.SELF_TEST: (
                f"battery_mv={self.battery_mv} sonar_valid={len(self.ultrasonic_cm)} "
                f"halted={'yes' if self.estop_latched or self.watchdog_stall else 'no'}"
            ),
        }
        return lines.get(DiagCommand(sub), "unknown diag")

    def _handle(self, frame: Frame) -> None:
        self._stats["frames_rx"] += 1
        try:
            if frame.frame_type is FrameType.PING:
                self._reply(FrameType.PONG)
            elif frame.frame_type is FrameType.HEARTBEAT:
                self.last_heartbeat_seq = frame.seq
                self._reply(FrameType.ACK)
            elif frame.frame_type is FrameType.MOTOR:
                left, right, brake = parse_motor(frame.payload)
                if (self.estop_latched or self.watchdog_stall) and not brake:
                    # Latched e-stop / watchdog hold: reject motion, ACK a stop.
                    self._stats["nacks"] += 1
                    self._reply(FrameType.NACK)
                    return
                if brake:
                    self.last_motor = (0, 0, True)
                    self.motor_log.append(self.last_motor)
                    self._reply(FrameType.ACK)
                    return
                self.last_motor = (left, right, brake)
                self.motor_log.append(self.last_motor)
                self._reply(FrameType.ACK)
            elif frame.frame_type is FrameType.ESTOP:
                self.estop_latched = True
                self._stats["estops"] += 1
                self.last_motor = (0, 0, True)
                self._reply(FrameType.ACK)
            elif frame.frame_type is FrameType.RESET:
                self.estop_latched = False
                self._reply(FrameType.ACK)
            elif frame.frame_type is FrameType.BATTERY_POLL:
                self._reply(FrameType.BATTERY_RESP, voltage_to_payload(self.battery_mv))
            elif frame.frame_type is FrameType.SONAR_ALL:
                self._reply(FrameType.SONAR_RESP, sonars_to_payload(self.ultrasonic_cm))
            elif frame.frame_type is FrameType.STATUS:
                self._uptime_ms += 1234
                self._reply(FrameType.STATUS, build_status(self.status_flags, self._uptime_ms))
            elif frame.frame_type is FrameType.DIAG:
                sub, _args = parse_diag(frame.payload)
                self._reply(FrameType.DIAG_RESP, build_diag_resp(sub, self._diag(sub)))
            else:
                self._stats["nacks"] += 1
                self._reply(FrameType.NACK)
        except Exception:
            self._stats["crc_errors"] += 1  # malformed/mismatched frame body
            raise


def voltage_to_payload(voltage_mv: int) -> bytes:
    import struct

    return struct.pack("<H", voltage_mv)


def sonars_to_payload(distances: dict[str, float | None]) -> bytes:
    import struct

    labels = ("front_left", "front_center", "front_right", "rear")
    raw = [0xFFFF if distances.get(label) is None else int(distances[label]) for label in labels]
    valid = sum(1 << i for i, r in enumerate(raw) if r != 0xFFFF)
    return struct.pack("<HHHHB", *raw, valid)


# --------------------------------------------------------------------------- #
# High-level client used by the safety/navigation layers
# --------------------------------------------------------------------------- #


class Esp32LinkClient:
    """Encodes and sends commands; parses replies. Built ONLY by the factory.

    The safety gate produces a MotorCommand; the caller encodes it through
    `send_motor`. There is deliberately no raw frame escape hatch here.

    `_tx_lock` makes one exchange atomic. The transport has a single reply
    stream, so two threads that both write-then-read on it consume each other's
    answers - which shows up as a CRC mismatch or a motor ACK handed to a sonar
    reader, never as a clean error.
    """

    def __init__(self, link: LinkBase, default_timeout_s: float = 0.5, retries: int = 1) -> None:
        self.link = link
        self.default_timeout_s = default_timeout_s
        self.retries = retries
        self._tx_seq = 0
        self._tx_lock = threading.Lock()

    @property
    def is_open(self) -> bool:
        return self.link.is_open

    def open(self, ready_timeout_s: float = 5.0) -> None:
        self.link.open()
        self.link.wait_ready(ready_timeout_s)

    def close(self) -> None:
        self.link.close()

    def _next_seq(self) -> int:
        self._tx_seq = (self._tx_seq + 1) & 0xFF
        return self._tx_seq

    def _transact(
        self, frame_type: FrameType, payload: bytes = b"", expect: FrameType | None = None
    ) -> Frame:
        with self._tx_lock:
            frame = encode_message(frame_type, payload, seq=self._next_seq())
            self.link.write_frame(frame)
            if expect is None:
                return Frame(frame_type, frame[3], payload)
            attempt = 0
            while True:
                try:
                    resp = decode_frame(self.link.read_frame(self.default_timeout_s))
                    if resp.frame_type in (FrameType.NACK,):
                        raise LinkError("ESP32 NACK (command rejected)")
                    if resp.frame_type is expect:
                        return resp
                except (LinkError, ProtocolError):
                    attempt += 1
                    if attempt >= self.retries:
                        raise
                    self.link.write_frame(frame)

    def ping(self) -> bool:
        try:
            self._transact(FrameType.PING, expect=FrameType.PONG)
            return True
        except LinkError:
            return False

    def heartbeat(self) -> None:
        self._transact(FrameType.HEARTBEAT, expect=FrameType.ACK)

    def send_motor(self, left_duty: int, right_duty: int, brake: bool = False) -> None:
        frame = build_motor(left_duty, right_duty, brake)
        self._transact(FrameType.MOTOR, frame, expect=FrameType.ACK)

    def request_estop(self) -> None:
        self._transact(FrameType.ESTOP, expect=FrameType.ACK)

    def reset(self) -> None:
        """Clear a latched e-stop on the ESP32 (RESET frame, ACK expected)."""
        self._transact(FrameType.RESET, expect=FrameType.ACK)

    def read_battery_mv(self) -> int:
        frame = build_battery_poll()
        resp = self._transact(FrameType.BATTERY_POLL, frame, expect=FrameType.BATTERY_RESP)
        return parse_battery(resp.payload)

    def read_sonar(self) -> dict[str, float | None]:
        resp = self._transact(FrameType.SONAR_ALL, build_sonar_all(), expect=FrameType.SONAR_RESP)
        return parse_sonar(resp.payload)

    def read_status(self) -> tuple[int, int]:
        """(status_flags, uptime_ms) from the ESP32 telemetry register."""
        resp = self._transact(FrameType.STATUS, expect=FrameType.STATUS)
        return parse_status(resp.payload)

    def diagnostic(self, command: DiagCommand) -> tuple[int, str]:
        """Issue a firmware diagnostic command; returns (subcommand, text)."""
        resp = self._transact(FrameType.DIAG, build_diag(command), expect=FrameType.DIAG_RESP)
        return parse_diag_resp(resp.payload)
