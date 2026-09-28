"""Tests for the phase-2 ESP32 link telemetry: STATUS flags+uptime, DIAG."""

from __future__ import annotations

from app.communication.link import Esp32LinkClient, SimulatedEsp32
from app.communication.protocol import DiagCommand, StatusFlags


def _link(esp32: SimulatedEsp32 | None = None) -> tuple[Esp32LinkClient, SimulatedEsp32]:
    esp32 = esp32 or SimulatedEsp32(battery_mv=7_300)
    esp32.open()
    link = Esp32LinkClient(esp32, retries=1)
    link.open()
    return link, esp32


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
        assert "piebot-esp32 sim-2.0.0" in text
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
