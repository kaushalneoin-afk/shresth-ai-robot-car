"""Health monitoring: periodic samples of battery, link, and sonar.

`HealthMonitor.sample()` produces a labelled `HealthReport` (never guesses:
every value carries its simulated/real flag) and publishes events on the bus:

- `health.battery`  : one BatterySample dict
- `health.report`   : full HealthReport dict

It does not move the robot; the runtime decides what to *do* with a bad
sample (see app.main and the safety gate).
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any

from app.config.models import BatteryConfig, RobotConfig
from app.core.event_bus import EventBus
from app.diagnostics.battery import BatteryHealth, BatterySample
from app.hardware.base import BatteryMonitor as BatteryBackend
from app.hardware.base import UltrasonicArray

logger = logging.getLogger("robot.health")


@dataclass
class HealthReport:
    """One labelled snapshot."""

    ts: float = field(default_factory=time.time)
    battery_mv: int | None = None
    battery_health: BatteryHealth = BatteryHealth.UNKNOWN
    battery_ok: bool = True
    heartbeat_ok: bool = True
    ultrasonic_ok: bool = True
    front_clearance_cm: float | None = None
    rear_clearance_cm: float | None = None
    simulated: bool = True
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ts": self.ts,
            "battery_mv": self.battery_mv,
            "battery_health": self.battery_health.value,
            "battery_ok": self.battery_ok,
            "heartbeat_ok": self.heartbeat_ok,
            "ultrasonic_ok": self.ultrasonic_ok,
            "front_clearance_cm": self.front_clearance_cm,
            "rear_clearance_cm": self.rear_clearance_cm,
            "simulated": self.simulated,
            "warnings": list(self.warnings),
        }


class HealthMonitor:
    def __init__(
        self,
        config: RobotConfig,
        battery: BatteryBackend,
        ultrasonic: UltrasonicArray | None = None,
        simulated: bool = True,
        bus: EventBus | None = None,
    ) -> None:
        self.config = config
        self.battery = battery
        self.ultrasonic = ultrasonic
        self.simulated = simulated
        self.bus = bus
        self._last_sample_ts = 0.0
        # Latest scan/report, kept so the UI can show per-channel readings
        # without issuing an extra sonar poll on the serial link.
        self.last_scan = None
        self.last_scan_error = ""
        self.last_report: HealthReport | None = None
        # Wall clock of the newest scan. `last_scan` alone cannot say whether the
        # clearances it holds are current, and spoken answers must not present an
        # old scan as a reading of now.
        self.last_scan_ts = 0.0

    def battery_sample(self) -> BatterySample:
        """Read + classify the battery, labelling it simulated when applicable."""
        cfg: BatteryConfig = self.config.battery
        mv = self.battery.read_mv()
        sample = BatterySample.classify(mv, cfg.low_voltage_mv, cfg.critical_voltage_mv,
                                        plausible_min_mv=cfg.plausible_min_mv,
                                        plausible_max_mv=cfg.plausible_max_mv)
        sample.simulated = self.simulated
        if self.bus is not None:
            self.bus.publish(
                "health.battery",
                {
                    "voltage_mv": sample.voltage_mv,
                    "health": sample.health.value,
                    "simulated": sample.simulated,
                    "note": sample.note,
                },
            )
        return sample

    def sample(self) -> HealthReport:
        """Collect a labelled snapshot and publish `health.report`."""
        try:
            battery = self.battery_sample()
        except Exception as exc:  # noqa: BLE001 - a dead sensor must not kill the loop
            logger.exception("battery sample failed")
            battery = BatterySample(None, simulated=False, note=f"read failed: {exc}")
        battery_ok = battery.health is BatteryHealth.OK

        ultrasonic_ok = True
        front = rear = None
        if self.ultrasonic is not None:
            try:
                scan = self.ultrasonic.scan()
                self.last_scan = scan
                self.last_scan_ts = time.time()
                self.last_scan_error = ""
                front = scan.front_clearance_cm()
                rear = scan.rear_clearance_cm()
            except Exception as exc:  # noqa: BLE001
                logger.exception("ultrasonic scan failed")
                self.last_scan = None
                self.last_scan_error = f"{type(exc).__name__}: {exc}"
                ultrasonic_ok = False

        report = HealthReport(
            battery_mv=battery.voltage_mv,
            battery_health=battery.health,
            battery_ok=battery_ok and (battery.voltage_mv is not None),
            ultrasonic_ok=ultrasonic_ok or self.ultrasonic is None,
            front_clearance_cm=front,
            rear_clearance_cm=rear,
            simulated=self.simulated,
        )
        if battery.voltage_mv is None:
            report.warnings.append("battery monitor reported no voltage")
        if not self.simulated:
            report.warnings.append("hardware values are real (hardware-test mode)")

        self._last_sample_ts = report.ts
        self.last_report = report
        if self.bus is not None:
            self.bus.publish("health.report", report.to_dict())
        logger.debug("health: battery=%s mv=%s front=%s sim=%s",
                     report.battery_health.value, report.battery_mv,
                     report.front_clearance_cm, report.simulated)
        return report


__all__ = ["HealthMonitor", "HealthReport"]
