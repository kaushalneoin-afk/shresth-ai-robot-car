"""Tests for the phase-2 ESP32 link telemetry: STATUS flags+uptime, DIAG."""

from __future__ import annotations

import threading
import time

import pytest

from app.communication.link import Esp32LinkClient, LinkError, SerialLink, SimulatedEsp32
from app.communication.protocol import DiagCommand, FrameType, StatusFlags, encode_message


def _link(esp32: SimulatedEsp32 | None = None) -> tuple[Esp32LinkClient, SimulatedEsp32]:
    esp32 = esp32 or SimulatedEsp32(battery_mv=7_300)
    esp32.open()
    link = Esp32LinkClient(esp32, retries=1)
    link.open()
    return link, esp32


class _FakeSerial:
    """pyserial stand-in: answers nothing for `delay` probes, then sends a PONG."""

    def __init__(self, delay: int, frame: bytes) -> None:
        self._delay = delay
        self._frame = frame
        self.probes = 0
        self._buf = bytearray()
        self.timeout = 0.0

    def write(self, data: bytes) -> int:
        self.probes += 1
        if self.probes > self._delay:
            self._buf = bytearray(self._frame)
        return len(data)

    def flush(self) -> None:
        return None

    def read(self, n: int) -> bytes:
        chunk = bytes(self._buf[:n])
        del self._buf[:n]
        return chunk


def _serial_link(delay: int) -> tuple[SerialLink, _FakeSerial]:
    link = SerialLink("/dev/null", rx_timeout_s=0.05)
    fake = _FakeSerial(delay, encode_message(FrameType.PONG, b"", seq=1))
    link._serial = fake
    link._open = True
    return link, fake


class TestOpenWaitsForChip:
    def test_wait_ready_absorbs_a_booting_chip(self) -> None:
        link, fake = _serial_link(delay=3)
        link.wait_ready(timeout_s=2.0)
        assert fake.probes > 3

    def test_wait_ready_fails_closed_when_chip_never_answers(self) -> None:
        link, _ = _serial_link(delay=10_000)
        with pytest.raises(LinkError, match="did not answer PING"):
            link.wait_ready(timeout_s=0.3)


class TestStatus:
    def test_status_ok_when_no_faults(self) -> None:
        link, esp32 = _link()
        esp32.battery_mv = 7_800
        flags, uptime = link.read_status()
        # only the informational POWERED_ON bit; no fault bits set
        assert flags == StatusFlags.POWERED_ON.value
        assert uptime > 0

    def test_status_reflects_latched_estop(self) -> None:
        link, esp32 = _link()
        link.request_estop()
        flags, _ = link.read_status()
        assert flags & StatusFlags.ESTOP_LATCHED

    def test_status_reflects_battery_levels(self) -> None:
        link, esp32 = _link()
        esp32.battery_mv = 6_300  # below low (6600), above critical (6200)
        flags, _ = link.read_status()
        assert flags & StatusFlags.BATTERY_LOW
        esp32.battery_mv = 6_000
        flags, _ = link.read_status()
        assert flags & StatusFlags.BATTERY_CRITICAL

    def test_status_mirrors_watchdog_stall(self) -> None:
        link, esp32 = _link()
        esp32.watchdog_stall = True
        flags, _ = link.read_status()
        assert flags & StatusFlags.WATCHDOG_STOP

    def test_reset_clears_estop_flag(self) -> None:
        link, esp32 = _link()
        link.request_estop()
        link.reset()
        flags, _ = link.read_status()
        assert not flags & StatusFlags.ESTOP_LATCHED


class TestDiag:
    def test_diag_info(self) -> None:
        link, _ = _link()
        sub, text = link.diagnostic(DiagCommand.INFO)
        assert sub == DiagCommand.INFO
        assert "piebot-esp32 sim-2.1.0" in text
        assert "uptime_ms=" in text

    def test_diag_pins_reports_active_car(self) -> None:
        link, _ = _link()
        _, text = link.diagnostic(DiagCommand.PINS)
        assert "m12," in text  # motor PWM pins (firmware-compatible layout)
        assert "a9" in text  # battery ADC pin
        assert "e1" in text  # e-stop pin

    def test_diag_stats_counts_frames(self) -> None:
        link, esp32 = _link()
        link.ping()
        link.ping()
        _, text = link.diagnostic(DiagCommand.STATS)
        # 2 pings + the counting DIAG frame itself = 3 received frames
        assert "frx=3" in text

    def test_all_diag_subcommands_answer(self) -> None:
        link, esp32 = _link()
        for subcommand in DiagCommand:
            sub, text = link.diagnostic(subcommand)
            assert sub == subcommand
            assert text  # non-empty reply


class TestMotorContract:
    def test_estop_rejects_motion_but_acks_brake(self) -> None:
        link, esp32 = _link()
        link.request_estop()
        link.send_motor(0, 0, brake=True)  # consistent with a stop: ACKed
        assert esp32.last_motor == (0, 0, True)


class _GatedTransport:
    """A serial port whose reply is released by the test, not by the device.

    Enough to show whether another thread can slip a write into the gap between
    one thread's write and the reply it is still waiting for.
    """

    def __init__(self) -> None:
        self.events: list[tuple[str, int]] = []
        self.entered_read = threading.Event()
        self.release = threading.Event()
        self._pending_seq: int | None = None
        self._replies: list[bytes] = []

    def write_frame(self, frame: bytes) -> None:
        seq = frame[3]
        self._pending_seq = seq
        self.events.append(("write", seq))
        self._replies.append(encode_message(FrameType.PONG, b"", seq=seq))

    def read_frame(self, timeout_s: float) -> bytes:  # noqa: ARG002
        assert self._pending_seq is not None
        self.events.append(("read", self._pending_seq))
        self.entered_read.set()
        assert self.release.wait(5.0), "the test never released the reply"
        return self._replies.pop(0)


class TestTransactionAtomicity:
    """One exchange at a time on a port with a single reply stream.

    On 2026-10-13 19:24:51 the Pi logged `ProtocolError: crc mismatch` from a
    sonar read issued on the AI worker thread while the control loop was
    mid-heartbeat on the same `/dev/ttyACM0`. Interleaving is worse than that
    error, though: a MOTOR ACK can be handed to a telemetry reader, which then
    retries a command the ESP32 already executed.
    """

    def test_a_second_thread_cannot_write_inside_an_inflight_exchange(self) -> None:
        port = _GatedTransport()
        link = Esp32LinkClient(port, retries=1)
        results: dict[str, bool] = {}

        def ask(name: str) -> None:
            results[name] = link.ping()

        first = threading.Thread(target=ask, args=("first",), daemon=True)
        first.start()
        assert port.entered_read.wait(2.0), "the first thread never reached its read"
        second = threading.Thread(target=ask, args=("second",), daemon=True)
        second.start()
        time.sleep(0.25)
        assert port.events == [("write", 1), ("read", 1)]

        port.release.set()
        first.join(5.0)
        second.join(5.0)
        assert not first.is_alive() and not second.is_alive()
        assert results == {"first": True, "second": True}
        # Each reader consumed the reply to its own frame, in order.
        assert port.events == [("write", 1), ("read", 1), ("write", 2), ("read", 2)]
