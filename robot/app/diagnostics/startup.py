"""Startup diagnostics: a fail-fast checklist run before the robot enters READY.

Every step is either pass/fail/skip. A failing *critical* check aborts startup
(robot enters FAULT, motors never armed); a failing *non-critical* check is
reported as a warning but does not stop the boot. Results are logged and
available as a machine-readable `StartupReport`.
"""

from __future__ import annotations

import logging
import time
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

    def read_battery_mv(self) -> int | None: ...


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

        # Whether an unreadable battery is allowed to end the drive system.
        # `protect_motion` is the operator's declaration about that, not a
        # bypass invented here: with it true, "no plausible reading" stays a
        # critical failure and motion is refused fail-closed. With it false the
        # battery is advisory (declared 2026-09-30, and again for this bench,
        # where the GPIO9 divider is physically disconnected and the pack is
        # watched with an external meter), so the same reading is a loud WARN.
        # Treating it as critical was what silently tore down a healthy drive
        # link: the chip answered PING and all four sonars, yet the runtime
        # rebuilt itself as vision-only and no motor test could run.
        battery_gates_motion = self.config.battery.protect_motion and not vision_only
        try:
            mv = self.esp32.read_battery_mv()
            sim = " (simulated)" if self.hardware.simulated else ""
            if mv is None:
                detail = (
                    f"battery UNAVAILABLE: the ESP32 answers but reports no plausible "
                    f"ADC sample, so the pack is not being sensed{sim}"
                )
                detail += (
                    " - motion refused, because battery.protect_motion is true"
                    if battery_gates_motion else
                    " - ADVISORY only: battery.protect_motion is false, so nothing "
                    "gates motion on it; monitor the pack with an external meter"
                )
            else:
                detail = f"battery read {mv} mV{sim}"
            checks.append(StartupCheck(
                "battery", ok=mv is not None, detail=detail,
                critical=battery_gates_motion))
            if mv is not None:
                # `ok=mv is not None` only proves the link answered. A 2S pack
                # reading 1.4 V is a broken sense path, and calling that PASS
                # would be exactly the "model failure shown as hardware status"
                # this file is supposed to prevent. Advisory, because the
                # operator declared the divider unreliable on 2026-09-30.
                lo = self.config.battery.plausible_min_mv
                hi = self.config.battery.plausible_max_mv
                checks.append(StartupCheck(
                    "battery-sense", ok=lo <= mv <= hi, critical=False,
                    detail=(f"battery {mv} mV is inside the plausible {lo}-{hi} mV "
                            f"window for this pack"
                            if lo <= mv <= hi else
                            f"battery {mv} mV is OUTSIDE the plausible {lo}-{hi} mV "
                            f"window: the sense path (GPIO9 divider) is not reading "
                            f"the pack; treat the number as unusable")))
        except Exception as exc:  # noqa: BLE001
            logger.warning("battery read raised: %s", exc)
            # A dead link is already a critical `esp32-link` failure, so this
            # detail adds the same fact: the pack is not being read.
            checks.append(StartupCheck(
                "battery", ok=False,
                detail=f"battery read failed: {exc} - the pack is not being sensed",
                critical=battery_gates_motion))

        self._check_sonar(checks, vision_only=vision_only)

        checks.append(StartupCheck("state-dir", ok=self.state_writable,
                                    detail="robot state persistence writable"
                                    if self.state_writable else "state dir not writable",
                                    critical=True))

        report = StartupReport(checks=checks)
        for check in checks:
            logger.info("%s", check)
        return report


    def _check_sonar(self, checks: list[StartupCheck], *, vision_only: bool) -> None:
        """Name every dead HC-SR04 channel, because one of them can stop the robot.

        The firmware holds ALL motion on `sonar_fault_`, which is "fewer than
        four channels have ever echoed since the last good reading" - fail-closed,
        and correct. But until this check the operator's only clue was a STATUS
        bit and a NACK, which says that a sonar is unhappy and not which wire to
        look at. Opening the port also resets the ESP32, and it samples one
        sensor per slot, so a single read straight after boot can legitimately
        show nothing yet: this takes several reads and keeps the best per channel
        so a slow first cycle cannot be reported as a dead sensor.

        Advisory (`critical=False`) on purpose: a robot with three working
        sonars still has a working camera and microphone, and booting it is more
        useful than faulting it. What it must never be is silent.
        """
        if vision_only:
            return
        best: dict[str, float] = {}
        seen: set[str] = set()
        last_error = ""
        for attempt in range(4):
            if attempt:
                time.sleep(0.3)
            try:
                reading = self.esp32.read_sonar()
            except Exception as exc:  # noqa: BLE001 - diagnostics must not raise
                last_error = f"{type(exc).__name__}: {exc}"
                break
            if not isinstance(reading, dict) or "available" in reading:
                # A disabled/simulated controller answers with a status dict, not
                # distances. Saying "no echo on front_left" about a chip that was
                # never asked would be a fabricated sensor reading.
                last_error = "the sonar controller returned no distance map"
                break
            for label, value in reading.items():
                seen.add(str(label))
                if value is not None:
                    best[str(label)] = float(value)
            if len(best) >= len(seen) and seen:
                break
        labels = sorted(seen) or ["front_left", "front_center", "front_right", "rear"]
        dead = [label for label in labels if label not in best]
        if last_error and not best:
            checks.append(StartupCheck("sonar", ok=False, critical=False,
                                       detail=f"sonar read failed: {last_error}"))
            return
        detail = (f"all {len(labels)} sonars echo (worst clearance "
                  f"{min(best.values()):.0f} cm)" if not dead else
                  f"{len(best)}/{len(labels)} sonars echo; NO ECHO EVER FROM "
                  f"{', '.join(dead)}: at boot a face that has never answered has "
                  f"no proof of life, so the ESP32 holds SONAR_FAULT and refuses "
                  f"every motion command until each channel echoes once. Check that "
                  f"sensor's trigger/echo pair and its 5V->3.3V echo divider, and "
                  f"put something inside 400 cm of that face - an HC-SR04 aimed at "
                  f"nothing cannot prove itself")
        checks.append(StartupCheck("sonar", ok=not dead, critical=False,
                                   detail=detail))
        if not best:
            return
        # The near field is the other half of "why will it not move", and it is
        # independent of the fault above: measured on this bench all four beams
        # echoed and front_left reported a constant 6 cm off its own mount, so
        # every channel was VALID and the firmware still held the wheels.
        stop_cm = min(self.config.ultrasonic.front_clearance_cm,
                      self.config.ultrasonic.rear_clearance_cm)
        close = [f"{label} at {value:.0f} cm" for label, value in sorted(best.items())
                 if value <= stop_cm]
        if close:
            checks.append(StartupCheck(
                "sonar-near-field", ok=False, critical=False,
                detail=f"{', '.join(close)} is at or inside the {stop_cm:.0f} cm "
                       f"clearance the safety chain stops for; that is "
                       f"OBSTACLE_STOP, and on a stand it is usually the sensor "
                       f"reading its own mount"))


__all__ = ["StartupCheck", "StartupDiagnostics", "StartupReport"]
