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


def _healthy_mv() -> int:
    """A pack voltage the configured thresholds must call OK on any chemistry.

    Written from the config rather than a literal because this bench's pack was
    re-dimensioned from 2S to 3S; a pinned millivolt value is only true of one
    of them and fails on a board configured for the other.
    """
    batt = load_robot_config().battery
    return (batt.low_voltage_mv + batt.full_voltage_mv) // 2


class TestBatteryClassification:
    def test_ok_above_low(self) -> None:
        sample = _monitor(_healthy_mv()).battery_sample()
        assert sample.health is BatteryHealth.OK
        assert sample.simulated

    def test_low_between_thresholds(self) -> None:
        cfg = load_robot_config()
        # below low_voltage_mv but above critical_voltage_mv -> LOW
        between = (cfg.battery.low_voltage_mv + cfg.battery.critical_voltage_mv) // 2
        sample = _monitor(between, config=cfg).battery_sample()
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


    def test_a_voltage_no_2s_pack_can_hold_is_not_a_voltage(self) -> None:
        # Measured on the bench with the GPIO9 divider disconnected: the ADC
        # answers 0 mV. Neither OK nor CRITICAL is true about the pack, so the
        # answer has to be UNKNOWN - unavailable, named, and never a green line.
        cfg = load_robot_config()
        sample = _monitor(0, config=cfg).battery_sample()
        assert sample.health is BatteryHealth.UNKNOWN
        assert sample.voltage_mv == 0  # the reading is kept, the verdict is not
        assert "outside the plausible" in sample.note

    def test_a_float_reading_above_the_pack_ceiling_is_unknown(self) -> None:
        cfg = load_robot_config()
        sample = _monitor(cfg.battery.plausible_max_mv + 400, config=cfg).battery_sample()
        assert sample.health is BatteryHealth.UNKNOWN

    def test_plausibility_does_not_replace_the_low_voltage_verdict(self) -> None:
        # The window must not become a way to hide a genuinely flat pack.
        cfg = load_robot_config()
        sample = _monitor(cfg.battery.critical_voltage_mv, config=cfg).battery_sample()
        assert sample.health is BatteryHealth.CRITICAL

    def test_a_dead_sense_path_is_not_reported_as_a_flat_pack(self) -> None:
        # The runtime e-stops on LOW/CRITICAL only. UNKNOWN must stay out of that
        # set, or a disconnected divider would brake a charged robot.
        cfg = load_robot_config()
        report = _monitor(0, config=cfg).sample()
        assert report.battery_health is BatteryHealth.UNKNOWN
        assert report.battery_health not in (BatteryHealth.LOW, BatteryHealth.CRITICAL)
        assert report.battery_ok is False  # telemetry says "not known"


    def test_battery_events_published(self) -> None:
        bus = EventBus()
        seen: list[dict] = []
        bus.subscribe("health.battery", lambda event: seen.append(event.data))
        _monitor(_healthy_mv(), bus=bus).sample()
        assert seen[-1]["voltage_mv"] == _healthy_mv()
        assert seen[-1]["health"] == "ok"
        assert seen[-1]["simulated"] is True

    def test_report_published_with_context(self) -> None:
        bus = EventBus()
        seen: list[dict] = []
        bus.subscribe("health.report", lambda event: seen.append(event.data))
        report = _monitor(_healthy_mv(), bus=bus).sample()
        assert report.battery_ok is True
        assert report.simulated is True
        assert report.front_clearance_cm is not None
        assert seen[-1]["heartbeat_ok"] is True

    def test_low_battery_report_flags_battery_ok_false(self) -> None:
        cfg = load_robot_config()
        report = _monitor(cfg.battery.critical_voltage_mv - 200, config=cfg).sample()
        assert report.battery_health is BatteryHealth.CRITICAL
        assert report.battery_ok is False

    def test_missing_ultrasonic_still_makes_report(self) -> None:
        report = _monitor(_healthy_mv(), with_ultrasonic=False).sample()
        assert report.ultrasonic_ok is True
        assert report.front_clearance_cm is None
