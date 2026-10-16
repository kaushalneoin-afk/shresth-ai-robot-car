"""Startup diagnostics: a fail-fast checklist run before the robot enters READY.

Every step is either pass/fail/skip. A failing *critical* check aborts startup
(robot enters FAULT, motors never armed); a failing *non-critical* check is
reported as a warning but does not stop the boot. Results are logged and
available as a machine-readable `StartupReport`.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Protocol

from app.config.models import RobotConfig
from app.core.modes import RobotMode
from app.diagnostics.health import collect_health
from app.hardware.disabled import MOTION_DISABLED_REASON

if TYPE_CHECKING:  # pragma: no cover - typing only
    # `HardwareBundle` is used in annotations only, and `from __future__ import
    # annotations` makes those strings, so this stays a lazy import. Importing it
    # here instead would close a cycle: `import app.hardware` runs its package
    # init, which loads `app.hardware.factory`, which loads this module's
    # package init (`app.diagnostics` -> `startup`) while `factory` is still
    # half-initialised - and that raised ImportError for anyone who imported the
    # hardware layer first, which is what a bench script does.
    from app.hardware.factory import HardwareBundle

logger = logging.getLogger("robot.diagnostics.startup")


class Esp32Probe(Protocol):
    """Minimal subset of Esp32Controller used by startup diagnostics."""

    def ping(self) -> bool: ...

    def read_battery_mv(self) -> int: ...


@dataclass
class StartupCheck:
    name: str
    ok: bool
    detail: str = ""
    critical: bool = True

    def __str__(self) -> str:
        verdict = "PASS" if self.ok else ("WARN" if not self.critical else "FAIL")
        return f"[{verdict}] {self.name}: {self.detail}"


@dataclass
class StartupReport:
    checks: list[StartupCheck] = field(default_factory=list)

    @property
    def all_ok(self) -> bool:
        return all(check.ok for check in self.checks if check.critical)

    @property
    def passed(self) -> list[str]:
        return [c.name for c in self.checks if c.ok]

    @property
    def failed(self) -> list[str]:
        """Critical checks that failed. Non-critical misses are `warnings`."""
        return [c.name for c in self.checks if not c.ok and c.critical]

    @property
    def warnings(self) -> list[str]:
        return [c.detail for c in self.checks if not c.ok and not c.critical]

    def summary(self) -> dict:
        return {
            "all_ok": self.all_ok,
            "passed": self.passed,
            "failed": self.failed,
            "checks": [{"name": c.name, "ok": c.ok, "critical": c.critical, "detail": c.detail}
                       for c in self.checks],
        }


class StartupDiagnostics:
    """Runs the checklist. Pure checks call no device; only signal-required
    ones touch the (simulated or real) ESP32 link."""

    def __init__(
        self,
        config: RobotConfig,
        mode: RobotMode,
        hardware: HardwareBundle,
        esp32: Esp32Probe,
        state_writable: bool = True,
    ) -> None:
        self.config = config
        self.mode = mode
        self.hardware = hardware
        self.esp32 = esp32
        self.state_writable = state_writable

    def run(self) -> StartupReport:
        vision_only = self.mode is RobotMode.VISION_ONLY
        snap = collect_health(
            self.mode.value,
            # Vision-only genuinely has real cameras attached, so claiming "all
            # backends simulated" here would be false in the opposite direction
            # from every other mode.
            simulated=[] if vision_only else ["all backends"],
            real=["camera"] if vision_only else [],
        )
        checks: list[StartupCheck] = []

        checks.append(
            StartupCheck(
                "config",
                ok=bool(self.config.robot_name),
                detail=f"robot={self.config.robot_name} platform={self.config.platform}",
            )
        )
        checks.append(
            # `is_simulated` is the mode's privilege level, not a claim about the
            # backends: vision-only runs real capture over absent motion backends,
            # so the boot line states both facts instead of one ambiguous flag.
            StartupCheck("mode", ok=True, detail=f"mode={self.mode.value} "
                        f"backends={'simulated' if self.hardware.simulated else 'real'} "
                        f"motion={'available' if self.mode.motion_available else 'UNAVAILABLE'}")
        )
        checks.append(StartupCheck("backends", ok=bool(self.hardware),
                                    detail=str(self.hardware)))
        checks.append(StartupCheck("host", ok=True, detail=f"{snap.host} {snap.os_name} "
                                   f"{snap.os_release} py{snap.python}"))
        for warning in snap.warnings:
            checks.append(StartupCheck("host-warning", ok=False, detail=warning,
                                       critical=False))

        esp32_ok = False
        try:
            esp32_ok = self.esp32.ping()
        except Exception as exc:  # noqa: BLE001 - report, don't die in diagnostics
            logger.warning("esp32 ping raised: %s", exc)
        esp32_detail = (
            "ESP32 reachable (real)" if esp32_ok and not self.hardware.simulated
            else "ESP32 reachable (simulated)" if esp32_ok
            else ("ESP32 not connected (vision-only mode: no motor link was "
                  "opened, so motion is unavailable)" if vision_only
                  else "ESP32 not reachable")
        )
        checks.append(
            StartupCheck(
                "esp32-link",
                ok=esp32_ok,
                detail=esp32_detail,
                # In vision-only the chip is absent by design, so this is a
                # stated fact rather than a fault: it must not block the
                # perception stack, and it must not be quietly reported as fine.
                critical=not vision_only,
            )
        )
        if vision_only:
            checks.append(
                StartupCheck("motion", ok=False, critical=False,
                             detail=MOTION_DISABLED_REASON)
            )

        try:
            mv = self.esp32.read_battery_mv()
            sim = " (simulated)" if self.hardware.simulated else ""
            checks.append(StartupCheck("battery", ok=mv is not None,
                                       detail=f"battery {mv} mV{sim}",
                                       critical=not vision_only))
        except Exception as exc:  # noqa: BLE001
            logger.warning("battery read raised: %s", exc)
            checks.append(StartupCheck("battery", ok=False,
                                        detail=f"battery read failed: {exc}",
                                        critical=not vision_only))

        checks.append(StartupCheck("state-dir", ok=self.state_writable,
                                    detail="robot state persistence writable"
                                    if self.state_writable else "state dir not writable",
                                    critical=True))

        report = StartupReport(checks=checks)
        for check in checks:
            logger.info("%s", check)
        return report


__all__ = ["StartupCheck", "StartupDiagnostics", "StartupReport"]
