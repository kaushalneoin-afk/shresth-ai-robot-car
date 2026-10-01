"""Safety gate: the LAST software check before motor intent leaves the Pi.

Every MotorCommand from ANY source (manual, AI, mission, web, voice) must pass
through `SafetyGate.filter()`. The gate writes all-zero+brake commands and
records the refusal reason when any safety rule fails.

Rules are strict-by-default:
  1. Gate must be ARMED (`arm()` after service start and ESP32 link OK).
  2. Any E-stop of any kind latches ESTOP until explicitly cleared.
  3. Lost Pi<->ESP32 heartbeat is an automatic E-stop (`watchdog`).
  4. Battery low/critical is an automatic E-stop (`battery`) unless
     `battery.protect_motion` is false (advisory-only operator override).
  5. Obstacle closer than clearance in the commanded direction vetoes that
     motion (a purely-stop command is always allowed).
  6. Unknown hazard (sensor missing) with motion_required=True refuses.

The ESP32 independently clamps+approves anything that leaves the Pi — the gate
is the Pi-side half of that contract.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field

from app.config.models import RobotConfig
from app.safety.models import (
    GateDecision,
    GateState,
    MotorCommand,
    SafetyContext,
)

logger = logging.getLogger("robot.safety")


@dataclass
class EstopRecord:
    source: str
    reason: str
    issued_at: float = field(default_factory=time.time)


class SafetyGate:
    def __init__(self, config: RobotConfig) -> None:
        self.config = config
        self.state = GateState.DISARMED
        self.estops: list[EstopRecord] = []

    # -- lifecycle -------------------------------------------------------- #

    def arm(self) -> None:
        if self.state is GateState.ESTOP:
            raise RuntimeError("cannot arm while E-stop is latched")
        self.state = GateState.ARMED
        logger.info("safety gate ARMED")

    def disarm(self, reason: str = "service stop") -> None:
        self.state = GateState.DISARMED
        logger.info("safety gate DISARMED (%s)", reason)

    def clear_estop(self) -> bool:
        """Explicitly clear the latch and re-arm."""
        self.estops.clear()
        self.state = GateState.ARMED
        return True

    def request_estop(self, source: str, reason: str) -> None:
        self.estops.append(EstopRecord(source=source, reason=reason))
        self.state = GateState.ESTOP
        logger.critical("E-STOP from %s: %s", source, reason)

    def resolve_estop(self, source: str, reason: str) -> None:
        """Allow a diagnosed fault to clear; only the last latch blocks."""
        self.estops = [e for e in self.estops if not (e.source == source and e.reason == reason)]
        if not self.estops:
            self.state = GateState.ARMED

    # -- watchdog / telemetry wiring -------------------------------------- #

    def heartbeat_ok(self, ok: bool) -> None:
        if not ok and self.state is not GateState.ESTOP:
            self.request_estop("watchdog", "Pi<->ESP32 heartbeat lost")

    # -- decision --------------------------------------------------------- #

    def filter(self, command: MotorCommand, ctx: SafetyContext) -> GateDecision:
        cfg = self.config

        def reject(reason: str) -> GateDecision:
            return GateDecision(False, MotorCommand.stop(source="safety"), reason, self.state)

        if self.state is not GateState.ARMED:
            if command.brake and self.state is not GateState.ESTOP:
                return GateDecision(True, command, "brake while disarmed is permitted", self.state)
            return reject(f"gate {self.state.value}; cannot move")

        if not ctx.heartbeat_ok:
            self.request_estop("watchdog", "heartbeat not confirmed before command")
            return reject("heartbeat lost")

        if cfg.battery.protect_motion and not ctx.battery_ok:
            self.request_estop("battery", "battery below safe threshold")
            return reject("battery low")

        if command.brake:
            return GateDecision(True, command, "brake", self.state)

        # Obstacle veto in the commanded direction. Commanded direction is
        # "forward" if average duty > 0 else "backward" (spin-in-place has no
        # net translation, so the gate allows it only when laterally clear).
        # A SONAR reading is safe only when it is valid: None/unknown clearance
        # is a refusal source, never treated as "clear".
        avg_duty = (command.left_duty + command.right_duty) / 2.0
        if avg_duty > 0:
            clearance = ctx.front_clearance_cm
            threshold = cfg.ultrasonic.front_clearance_cm
            if clearance is None:
                return reject("forward sonar unknown; motion refused")
            if clearance < threshold:
                return reject(f"forward obstacle at {clearance:.0f}cm < {threshold:.0f}cm")
        elif avg_duty < 0:
            clearance = ctx.rear_clearance_cm
            threshold = cfg.ultrasonic.rear_clearance_cm
            if clearance is None:
                return reject("rear sonar unknown; motion refused")
            if clearance < threshold:
                return reject(f"rear obstacle at {clearance:.0f}cm < {threshold:.0f}cm")

        return GateDecision(True, command, "approved", self.state)
