"""ESP32 framing protocol (mirrored by the ESP32 firmware in esp32/firmware/).

Frame layout (all little-endian, no escaping needed — fixed sync bytes):
    byte 0       0xAA     sync
    byte 1       0x55     sync
    byte 2       type     command id / frame type (see FrameType)
    byte 3       seq      rolling transaction id, u8 (per-sender)
    byte 4       n        payload length (0..60)
    bytes 5..    payload  n bytes
    last         crc8     CRC-8/SAE-J1850 over bytes 2..(5+n-1)

`type` is the command identity; `seq` is the per-sender transaction/command id
so replies can be matched. ESP32-to-Pi telemetry carries its own timestamp in
the STATUS payload (`uptime_ms`), so no wall-clock sync is required.
Two hosts must agree on exactly this layout and CRC; see docs/ESP32_PROTOCOL.md.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from enum import IntEnum, IntFlag

SYNC_BYTES = (0xAA, 0x55)
MAX_PAYLOAD = 60

# The label order every SONAR_RESP byte position maps to, shared by the
# parser, the simulator's encoder and the ultrasonic backend.
SONAR_LABELS = ("front_left", "front_center", "front_right", "rear")

# BATTERY_RESP sentinel: the firmware has no usable pack reading (not sampled
# yet, or the GPIO9 divider is out of its physical window). It is deliberately
# not 0 mV, because 0 mV is also what a pack tied to GND reads.
BATTERY_UNAVAILABLE_MV = 0xFFFF


class FrameType(IntEnum):
    PING = 0x01
    PONG = 0x02
    MOTOR = 0x10
    ESTOP = 0x11
    RESET = 0x12
    ACK = 0x20
    NACK = 0x21
    HEARTBEAT = 0x31
    STATUS = 0x32
    BATTERY_POLL = 0x40
    BATTERY_RESP = 0x41
    SONAR_ALL = 0x50
    SONAR_RESP = 0x51
    DIAG = 0x52
    DIAG_RESP = 0x53


class StatusFlags(IntFlag):
    """ESP32 status/fault flags. Bit-identical to the firmware (status.h).

    Bit 7 (POWERED_ON) is set on every STATUS reply that follows a hardware or
    RESET replan — it tags "this report reflects this boot, no latched fault".
    """

    NONE = 0x00
    ESTOP_LATCHED = 0x01
    WATCHDOG_STOP = 0x02
    OBSTACLE_STOP = 0x04
    SONAR_FAULT = 0x08
    BATTERY_LOW = 0x10
    BATTERY_CRITICAL = 0x20
    MOTOR_FAULT = 0x40
    POWERED_ON = 0x80


class DiagCommand(IntEnum):
    INFO = 0x01
    PINS = 0x02
    STATS = 0x03
    WATCHDOG_CFG = 0x04
    SELF_TEST = 0x05
    SONAR_DIAG = 0x06


class ProtocolError(ValueError):
    """Malformed, corrupted, or unknown frame."""


@dataclass
class Frame:
    frame_type: FrameType
    seq: int
    payload: bytes

    @property
    def name(self) -> str:
        return self.frame_type.name


def crc8_byte(data: bytes) -> int:
    """CRC-8/SAE-J1850: poly 0x1D, init 0xFF, no reflection, xorout 0xFF."""
    crc = 0xFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1D) & 0xFF if crc & 0x80 else (crc << 1) & 0xFF
    return crc ^ 0xFF


def encode_message(frame_type: FrameType, payload: bytes = b"", seq: int = 0) -> bytes:
    if not 0 <= seq <= 0xFF:
        raise ValueError(f"seq {seq} out of range")
    if len(payload) > MAX_PAYLOAD:
        raise ValueError(f"payload too large: {len(payload)} > {MAX_PAYLOAD}")
    body = bytes([frame_type, seq & 0xFF, len(payload)]) + payload
    return bytes(SYNC_BYTES) + body + bytes([crc8_byte(body)])


def decode_frame(data: bytes) -> Frame:
    if len(data) != len(b"\xaa\x55") + 3 and len(data) < 6:
        raise ProtocolError("frame too short")
    if data[0] != SYNC_BYTES[0] or data[1] != SYNC_BYTES[1]:
        raise ProtocolError("bad sync bytes")
    body = data[2:-1]
    expected_crc = data[-1]
    if crc8_byte(body) != expected_crc:
        raise ProtocolError("crc mismatch")
    frame_type, seq, payload_len = struct.unpack("<BBB", body[:3])
    if payload_len != len(body) - 3:
        raise ProtocolError("payload length mismatch")
    try:
        ftype = FrameType(frame_type)
    except ValueError:
        raise ProtocolError(f"unknown frame type {frame_type:#x}") from None
    return Frame(frame_type=ftype, seq=seq, payload=body[3:])


# --------------------------------------------------------------------------- #
# Payload builders / parsers
# --------------------------------------------------------------------------- #


def build_motor(left_duty: int, right_duty: int, brake: bool = False) -> bytes:
    if not -100 <= left_duty <= 100 or not -100 <= right_duty <= 100:
        raise ValueError("duty must be within [-100, 100]")
    flags = 1 if brake else 0
    return struct.pack("<bbB", left_duty, right_duty, flags)


def parse_motor(payload: bytes) -> tuple[int, int, bool]:
    if len(payload) != 3:
        raise ProtocolError("MOTOR payload must be 3 bytes")
    left_duty, right_duty, flags = struct.unpack("<bbB", payload)
    return left_duty, right_duty, bool(flags & 0x01)


def build_battery_poll() -> bytes:
    return b""


def parse_battery(payload: bytes) -> int | None:
    """Decode a BATTERY_RESP. Returns mV, or None when the chip says unavailable.

    The firmware sends `BATTERY_UNAVAILABLE_MV` (0xFFFF) whenever the ADC has no
    plausible sample — the GPIO9 divider on this bench is disconnected, so the
    pin floats and reads full-scale. 65535 mV is not a low battery and is not a
    charged battery; it is "not measured", and only the sentinel makes that
    distinction survive the wire.
    """
    if len(payload) != 2:
        raise ProtocolError("BATTERY_RESP payload must be 2 bytes (mV u16)")
    (voltage_mv,) = struct.unpack("<H", payload)
    return None if voltage_mv == BATTERY_UNAVAILABLE_MV else voltage_mv


def build_sonar_all(interval_us: int = 60_000) -> bytes:
    return struct.pack("<H", int(interval_us))


def sonar_validity(payload: bytes) -> dict[str, bool]:
    """Per-beam validity exactly as the firmware's trailing u8 bitmap states it.

    This is the half of SONAR_RESP that the distance dict cannot express: a
    channel whose bit is clear is a FAULT, and the operator needs the label of
    the dead one (front_right at trig 18 / echo 5), not just "some sonar is
    unhappy".
    """
    if len(payload) != 9:
        raise ProtocolError("SONAR_RESP payload must be 9 bytes")
    raw = struct.unpack("<HHHHB", payload)
    bitmap = raw[4]
    return {label: bool(bitmap & (1 << index)) and raw[index] != 0xFFFF
            for index, label in enumerate(SONAR_LABELS)}


def parse_sonar(payload: bytes) -> dict:
    """SONAR_RESP: 4x u16 (cm, 0xFFFF = out of range) + 1x u8 validity bitset.

    Label order: front_left, front_center, front_right, rear.

    A number only becomes a clearance when BOTH halves of the frame agree the
    echo exists: the u16 is not 0xFFFF AND its bit is set. The bitmap used to be
    parsed and dropped here, which meant the Pi could trust a stale distance the
    firmware had already marked invalid - and the firmware holds the motors on
    that same bitmap, so the two halves of one contract disagreed about whether
    the way was clear.
    """
    validity = sonar_validity(payload)
    raw = struct.unpack("<HHHHB", payload)
    return {label: (float(raw[index]) if validity[label] else None)
            for index, label in enumerate(SONAR_LABELS)}


# --------------------------------------------------------------------------- #
# STATUS telemetry (flags + ESP32 uptime timestamp) and DIAG commands
# --------------------------------------------------------------------------- #


def build_status(flags: int, uptime_ms: int) -> bytes:
    if not 0 <= flags <= 0xFF:
        raise ValueError(f"status flags {flags} out of range")
    if not 0 <= uptime_ms <= 0xFFFFFFFF:
        raise ValueError(f"uptime_ms {uptime_ms} out of range")
    return struct.pack("<BI", flags, uptime_ms)


def parse_status(payload: bytes) -> tuple[int, int]:
    """STATUS payload: u8 status_flags + u32 uptime_ms (little-endian)."""
    if len(payload) != 5:
        raise ProtocolError("STATUS payload must be 5 bytes (flags u8 + uptime_ms u32)")
    flags, uptime_ms = struct.unpack("<BI", payload)
    return flags, uptime_ms


def build_diag(command: DiagCommand | int, args: bytes = b"") -> bytes:
    cmd = command.value if isinstance(command, DiagCommand) else command
    if not 0 <= cmd <= 0xFF:
        raise ValueError(f"diag command {cmd} out of range")
    if len(args) > MAX_PAYLOAD - 1:
        raise ValueError(f"diag args too large: {len(args)} bytes")
    return bytes([cmd]) + args


def parse_diag(payload: bytes) -> tuple[int, bytes]:
    """DIAG payload: u8 subcommand + optional args."""
    if not payload:
        raise ProtocolError("DIAG payload must include a subcommand byte")
    return payload[0], payload[1:]


def parse_diag_resp(payload: bytes) -> tuple[int, str]:
    """DIAG_RESP payload: u8 echoed subcommand + printable ASCII lines."""
    if not payload:
        raise ProtocolError("DIAG_RESP payload too short")
    try:
        text = payload[1:].decode("ascii")
    except UnicodeDecodeError as exc:
        raise ProtocolError("DIAG_RESP text is not printable ASCII") from exc
    return payload[0], text


def build_diag_resp(command: DiagCommand | int, text: str) -> bytes:
    cmd = command.value if isinstance(command, DiagCommand) else command
    body = text.encode("ascii", errors="replace")
    if len(body) > MAX_PAYLOAD - 1:
        raise ValueError(f"DIAG_RESP text too long: {len(body)} bytes")
    return bytes([cmd]) + body
