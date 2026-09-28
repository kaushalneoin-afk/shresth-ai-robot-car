"""Tests for the health monitor: battery classification, events, labelling."""

from __future__ import annotations

from app.config.loader import load_robot_config
from app.config.models import RobotConfig
from app.core.event_bus import EventBus
from app.diagnostics.battery import BatteryHealth
from app.diagnostics.health_monitor import HealthMonitor
from app.hardware.simulation import (
    MockBatteryMonitor,
    MockUltrasonicArray,
)


def _monitor(
    voltage_mv: int,
    config: RobotConfig | None = None,
    bus: EventBus | None = None,
    with_ultrasonic: bool = True,
) -> HealthMonitor:
    cfg = config or load_robot_config()
    return HealthMonitor(
        cfg,
        MockBatteryMonitor(voltage_mv=voltage_mv),
        MockUltrasonicArray() if with_ultrasonic else None,
        simulated=True,
        bus=bus,
    )


class TestBatteryClassification:
    def test_ok_above_low(self) -> None:
        sample = _monitor(7_800).battery_sample()
        assert sample.health is BatteryHealth.OK
        assert sample.simulated

    def test_low_between_thresholds(self) -> None:
        cfg = load_robot_config()
        # below low (6600 mV) but above critical (6200 mV) -> LOW
        sample = _monitor(6_500, config=cfg).battery_sample()
        assert sample.health is BatteryHealth.LOW

    def test_critical_at_or_below_critical(self) -> None:
        cfg = load_robot_config()
        sample = _monitor(cfg.battery.critical_voltage_mv, config=cfg).battery_sample()
        assert sample.health is BatteryHealth.CRITICAL

    def test_none_voltage_is_unknown(self) -> None:
        cfg = load_robot_config()

        class _Silent:
            def read_mv(self) -> int | None:
                return None

        mon = HealthMonitor(cfg, _Silent(), None, simulated=True)
        sample = mon.battery_sample()
        assert sample.health is BatteryHealth.UNKNOWN
        assert sample.voltage_mv is None


class TestHealthReport:
    def test_battery_events_published(self) -> None:
        bus = EventBus()
        seen: list[dict] = []
        bus.subscribe("health.battery", lambda _t, p: seen.append(p))
        _monitor(7_800, bus=bus).sample()
        assert seen[-1]["voltage_mv"] == 7_800
        assert seen[-1]["health"] == "ok"
        assert seen[-1]["simulated"] is True

    def test_report_published_with_context(self) -> None:
        bus = EventBus()
        seen: list[dict] = []
        bus.subscribe("health.report", lambda _t, p: seen.append(p))
        report = _monitor(7_800, bus=bus).sample()
        assert report.battery_ok is True
        assert report.simulated is True
        assert report.front_clearance_cm is not None
        assert seen[-1]["heartbeat_ok"] is True

    def test_low_battery_report_flags_battery_ok_false(self) -> None:
        cfg = load_robot_config()
        report = _monitor(6_000, config=cfg).sample()  # below critical 6200
        assert report.battery_health is BatteryHealth.CRITICAL
        assert report.battery_ok is False

    def test_missing_ultrasonic_still_makes_report(self) -> None:
        report = _monitor(7_800, with_ultrasonic=False).sample()
        assert report.ultrasonic_ok is True
        assert report.front_clearance_cm is None
