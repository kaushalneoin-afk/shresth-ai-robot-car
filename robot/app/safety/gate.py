"""Safety gate: the LAST software check before motor intent leaves the Pi.

Every MotorCommand from ANY source (manual, AI, mission, web, voice) must pass
through `SafetyGate.filter()`. The gate writes all-zero+brake commands and
records the refusal reason when any safety rule fails.

Sensor state model (three explicit states):

    CLEAR     - Valid reading, distance >= clearance threshold. Safe to move.
    BLOCKED   - Valid reading, distance < clearance threshold. Obstacle present.
    UNKNOWN   - No valid reading ever received (disconnected, timeout, stale).
    STALE     - Last valid reading is older than max_age_s.

UNKNOWN is NEVER silently promoted to CLEAR. A sensor that has never proven
itself is a hazard, not clearance.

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
    LinearAngular,
    MotorCommand,
    SafetyContext,
    SensorReading,
    SensorState,
)

logger = logging.getLogger("robot.safety")


@dataclass
class EstopRecord:
    """Record of an E-stop request."""

    source: str
    reason: str
    issued_at: float = field(default_factory=time.time)


@dataclass
class NackRecovery:
    """Bounded NACK recovery state tracked by the gate.

    A NACK cancels the pending movement, commands a stop, and forces a fresh
    sensor re-evaluation before any new motion command is issued. The recovery
    counter bounds how many times the same rejected direction can be retried
    before the gate enters a safe STOPPED state.
    """

    consecutive_nacks: int = 0
    last_nack_reason: str | None = None
    last_nack_ts: float = 0.0
    cancelled_command: bool = False  # a NACK cancelled a pending movement
    recovery_until: float = 0.0  # gate refuses new motion until this time
    blocked_direction: str | None = None  # "forward" | "reverse" | "left" | "right"


@dataclass
class CircuitBreaker:
    """Circuit breaker for safety-critical systems.

    When tripped, all motion is refused until explicitly reset.
    Prevents cascading failures from repeated safety violations.
    """

    tripped: bool = False
    trip_count: int = 0
    last_trip_at: float | None = None
    last_trip_reason: str | None = None
    reset_count: int = 0
    last_reset_at: float | None = None


@dataclass
class SafetyAuditRecord:
    """Audit record for safety-critical events."""

    timestamp: float
    # "nack", "estop", "circuit_breaker_trip", "circuit_breaker_reset",
    # "gate_reject"
    event_type: str
    source: str
    reason: str
    details: dict = field(default_factory=dict)


class SafetyGate:
    def __init__(self, config: RobotConfig) -> None:
        self.config = config
        self.state = GateState.DISARMED
        self.nack = NackRecovery()
        self._estops: list[tuple[str, str]] = []
        self.circuit_breaker = CircuitBreaker()
        self.audit_trail: list[SafetyAuditRecord] = []
        self._max_audit_entries: int = 1000

    @property
    def estops(self) -> list[tuple[str, str]]:
        """Backward-compatible access to e-stop records."""
        return self._estops

    # -- lifecycle -------------------------------------------------------- #

    def arm(self) -> None:
        if self.state is GateState.ESTOP:
            raise RuntimeError("cannot arm while E-stop is latched")
        self.state = GateState.ARMED
        self.nack = NackRecovery()
        logger.info("safety gate ARMED")

    def disarm(self, reason: str = "service stop") -> None:
        self.state = GateState.DISARMED
        self.nack = NackRecovery()
        logger.info("safety gate DISARMED (%s)", reason)

    def clear_estop(self) -> bool:
        """Explicitly clear the latch and re-arm."""
        self._estops.clear()
        self.state = GateState.ARMED
        self.nack = NackRecovery()
        logger.info("e-stop latch cleared, gate re-armed")
        return True

    def request_estop(self, source: str, reason: str) -> None:
        self._estops.append((source, reason))
        self.state = GateState.ESTOP
        self.nack = NackRecovery()
        self.circuit_breaker.tripped = True
        self.circuit_breaker.trip_count += 1
        self.circuit_breaker.last_trip_at = time.monotonic()
        self.circuit_breaker.last_trip_reason = reason
        logger.critical("E-STOP from %s: %s", source, reason)
        self._record_audit("estop", source, reason)

    def resolve_estop(self, source: str, reason: str) -> None:
        """Allow a diagnosed fault to clear; only the last latch blocks."""
        self._estops = [e for e in self._estops if not (e[0] == source and e[1] == reason)]
        if not self._estops:
            self.state = GateState.ARMED
            self.nack = NackRecovery()

    # -- audit trail -------------------------------------------------------- #

    def _record_audit(
        self,
        event_type: str,
        source: str,
        reason: str,
        details: dict | None = None,
    ) -> None:
        """Record a safety audit event."""
        record = SafetyAuditRecord(
            timestamp=time.monotonic(),
            event_type=event_type,
            source=source,
            reason=reason,
            details=details or {},
        )
        self.audit_trail.append(record)
        if len(self.audit_trail) > self._max_audit_entries:
            self.audit_trail = self.audit_trail[-self._max_audit_entries:]

    # -- circuit breaker ---------------------------------------------------- #

    def trip_circuit_breaker(self, reason: str) -> None:
        """Trip the circuit breaker, refusing all motion until reset."""
        self.circuit_breaker.tripped = True
        self.circuit_breaker.trip_count += 1
        self.circuit_breaker.last_trip_at = time.monotonic()
        self.circuit_breaker.last_trip_reason = reason
        logger.critical("circuit breaker tripped: %s", reason)
        self._record_audit("circuit_breaker_trip", "safety_gate", reason)

    def reset_circuit_breaker(self, reason: str = "manual reset") -> None:
        """Reset the circuit breaker, allowing motion again."""
        self.circuit_breaker.tripped = False
        self.circuit_breaker.reset_count += 1
        self.circuit_breaker.last_reset_at = time.monotonic()
        logger.warning("circuit breaker reset: %s", reason)
        self._record_audit("circuit_breaker_reset", "safety_gate", reason)

    def is_circuit_breaker_tripped(self) -> bool:
        """Check if the circuit breaker is tripped."""
        return self.circuit_breaker.tripped

    # -- NACK recovery ------------------------------------------------------ #

    def record_nack(self, reason: str, direction: str, now: float) -> None:
        """Record a NACK from the ESP32 and start bounded recovery.

        Cancels any pending movement, commands a stop, and blocks new motion
        in the same direction until fresh sensor readings justify it.
        """
        self.nack.consecutive_nacks += 1
        self.nack.last_nack_reason = reason
        self.nack.last_nack_ts = now
        self.nack.cancelled_command = True
        self.nack.blocked_direction = direction
        # Back off: refuse new motion in the blocked direction for a bounded
        # window so the same rejected command is never retried blindly.
        self.nack.recovery_until = now + self.config.roaming.blocked_recheck_interval_s
        logger.warning(
            "NACK recorded: reason=%s direction=%s count=%d recovery_until=%.1f",
            reason, direction, self.nack.consecutive_nacks, self.nack.recovery_until,
        )
        self._record_audit("nack", "safety_gate", reason, {
            "direction": direction,
            "consecutive_nacks": self.nack.consecutive_nacks,
        })

        # Trip circuit breaker if max retries exceeded
        if self.nack.consecutive_nacks >= self.config.roaming.max_nack_retries:
            self.trip_circuit_breaker(
                f"max NACK retries ({self.nack.consecutive_nacks}) exceeded: {reason}"
            )

    def is_nack_recovery_active(self, now: float) -> bool:
        """True while the gate is in NACK recovery and blocking new motion."""
        if self.nack.consecutive_nacks == 0:
            return False
        if now < self.nack.recovery_until:
            return True
        # Recovery window expired: reset the counter but remember the direction
        # so the caller knows to re-evaluate before moving that way again.
        self.nack.consecutive_nacks = 0
        self.nack.cancelled_command = False
        return False

    def max_nack_retries_exceeded(self) -> bool:
        """True when bounded retry limit has been reached."""
        return self.nack.consecutive_nacks >= self.config.roaming.max_nack_retries

    # -- decision --------------------------------------------------------- #

    def _sensor_blocked(self, reading: SensorReading | None, threshold_cm: float) -> bool:
        """A sensor is BLOCKED when it has a valid reading under threshold."""
        if reading is None:
            return False  # UNKNOWN - handled separately
        return reading.state == SensorState.BLOCKED or (
            reading.distance_cm is not None and reading.distance_cm < threshold_cm
        )

    def _sensor_unknown(self, reading: SensorReading | None) -> bool:
        """A sensor is UNKNOWN when it has never proven itself."""
        if reading is None:
            return True
        return reading.state in (SensorState.UNKNOWN, SensorState.STALE)

    def filter(self, command: MotorCommand, ctx: SafetyContext) -> GateDecision:
        cfg = self.config
        now = time.monotonic()

        def reject(reason: str) -> GateDecision:
            return GateDecision(False, MotorCommand.stop(source="safety"), reason, self.state)

        # Circuit breaker check - if tripped, refuse all motion
        if self.circuit_breaker.tripped:
            return reject(
                f"circuit breaker tripped: {self.circuit_breaker.last_trip_reason}. "
                f"Manual reset required."
            )

        # 1. Gate must be ARMED
        if self.state is not GateState.ARMED:
            if command.brake and self.state is not GateState.ESTOP:
                return GateDecision(True, command, "brake while disarmed is permitted", self.state)
            return reject(f"gate {self.state.value}; cannot move")

        # 2. Heartbeat
        if not ctx.heartbeat_ok:
            self.request_estop("watchdog", "heartbeat not confirmed before command")
            return reject("heartbeat lost")

        # 3. Battery
        if cfg.battery.protect_motion and not ctx.battery_ok:
            self.request_estop("battery", "battery below safe threshold")
            return reject("battery low")

        # 4. Brake is always approved (stop command)
        if command.brake:
            self.nack = NackRecovery()  # clear NACK state on explicit stop
            return GateDecision(True, command, "brake", self.state)

        # 5. NACK recovery: if a NACK cancelled a pending movement, refuse new
        #    motion in the BLOCKED direction until recovery window expires.
        #    Escape maneuvers (turns or reversals away from the blocked direction) are permitted.
        cmd_dir = self.command_direction(command)
        if (
            self.nack.cancelled_command
            and now < self.nack.recovery_until
            and self.nack.blocked_direction
            and cmd_dir == self.nack.blocked_direction
        ):
            return reject(
                f"nack recovery: {self.nack.last_nack_reason} "
                f"(blocked direction={self.nack.blocked_direction}, "
                f"retry in {self.nack.recovery_until - now:.1f}s)"
            )

        # 6. Max NACK retries exceeded -> safe STOPPED state
        if self.max_nack_retries_exceeded():
            return reject(
                f"max NACK retries ({self.config.roaming.max_nack_retries}) exceeded; "
                f"robot stopped - manual intervention required"
            )

        # 7. Obstacle veto using dual-threshold model:
        # - In motion (motor duty > 0): estop threshold is 30 cm to prevent collisions at speed.
        # - Zero duty / pivot (avg_duty == 0): estop threshold instantly switches to 5 cm.
        avg_duty = (command.left_duty + command.right_duty) / 2.0
        if avg_duty > 0:
            front_threshold = max(30.0, cfg.ultrasonic.front_clearance_cm)
            rear_threshold = min(5.0, cfg.ultrasonic.rear_clearance_cm)
        elif avg_duty < 0:
            front_threshold = min(5.0, cfg.ultrasonic.front_clearance_cm)
            rear_threshold = max(30.0, cfg.ultrasonic.rear_clearance_cm)
        else:
            front_threshold = min(5.0, cfg.ultrasonic.front_clearance_cm)
            rear_threshold = min(5.0, cfg.ultrasonic.rear_clearance_cm)
        rear_state = ctx.rear_state()

        # Determine if we have new-style per-sensor readings
        has_front_readings = bool(ctx.front_readings)
        has_rear_reading = ctx.rear_reading is not None

        if avg_duty > 0:
            # FORWARD: all three front sensors must be CLEAR or no_target (empty) >= 30 cm
            if has_front_readings:
                # New path: per-sensor states. UNKNOWN/STALE -> refuse.
                front_states = {lbl: ctx.front_state(lbl) for lbl in
                                ("front_left", "front_center", "front_right")}
                unknown_front = [lbl for lbl, st in front_states.items()
                                 if st in (SensorState.UNKNOWN, SensorState.STALE)]
                blocked_front = [
                    lbl for lbl in ("front_left", "front_center", "front_right")
                    if ctx.front_readings.get(lbl) is not None
                    and ctx.front_readings[lbl].distance_cm is not None
                    and ctx.front_readings[lbl].distance_cm < front_threshold
                ]
                if unknown_front:
                    return reject(
                        f"forward blocked: unknown front sensors {unknown_front} "
                        f"(never promote UNKNOWN to CLEAR)"
                    )
                if blocked_front:
                    nearest = min(
                        (ctx.front_readings[lbl].distance_cm
                         for lbl in blocked_front
                         if lbl in ctx.front_readings
                         and ctx.front_readings[lbl].distance_cm is not None),
                        default=None,
                    )
                    return reject(
                        f"forward obstacle: {blocked_front} blocked"
                        + (f" nearest={nearest:.0f}c" if nearest is not None else "")
                        + f" < {front_threshold:.0f}c"
                    )
            else:
                # Old path: fall back to front_clearance_cm float.
                # None = unknown hazard -> refuse (never promote UNKNOWN to CLEAR).
                front = ctx.front_clearance_cm
                if front is None:
                    return reject(
                        "forward blocked: unknown front sonar (never promote UNKNOWN to CLEAR)"
                    )
                if front < front_threshold:
                    return reject(
                        f"forward obstacle at {front:.0f}cm < {front_threshold:.0f}cm"
                    )
            # All front sensors CLEAR -> check if NACK recovery direction was forward
            if self.nack.blocked_direction == "forward":
                if now < self.nack.recovery_until:
                    return reject(
                        "forward blocked by recent NACK; re-evaluate before retrying"
                    )
                self.nack.blocked_direction = None

        elif avg_duty < 0:
            # REVERSE: rear sensor must be CLEAR. UNKNOWN rear sensor prevents
            # reverse entirely - never reverse on an unknown rear.
            if has_rear_reading:
                if rear_state in (SensorState.UNKNOWN, SensorState.STALE):
                    return reject(
                        "reverse blocked: rear sensor UNKNOWN (never reverse on unknown rear)"
                    )
                dist = ctx.rear_reading.distance_cm if ctx.rear_reading else None
                if dist is not None and dist < rear_threshold:
                    return reject(
                        f"reverse obstacle: rear at {dist:.0f}c < {rear_threshold:.0f}c"
                    )
            else:
                # Old path: fall back to rear_clearance_cm float.
                # None = unknown hazard -> refuse (never reverse on unknown rear).
                rear = ctx.rear_clearance_cm
                if rear is None:
                    return reject(
                        "reverse blocked: rear sonar UNKNOWN (never reverse on unknown rear)"
                    )
                if rear < rear_threshold:
                    return reject(
                        f"reverse obstacle at {rear:.0f}cm < {rear_threshold:.0f}cm"
                    )

        else:
            # PIVOT (in-place turn): does not drive forward into an obstacle.
            # Refuse only when a sensor has an active obstacle below threshold (< 5 cm).
            # The ESP32 independently enforces hardware-level clearance (AGENTS.md rule 6).
            if has_front_readings or has_rear_reading:
                is_turn_left = command.left_duty < command.right_duty
                swing_label = "front_right" if is_turn_left else "front_left"
                swing_reading = ctx.front_readings.get(swing_label) if ctx.front_readings else None
                swing_dist = swing_reading.distance_cm if swing_reading else None

                if swing_dist is not None and swing_dist < front_threshold:
                    return reject(
                        f"pivot blocked: {swing_label} at {swing_dist:.0f}c "
                        f"< {front_threshold:.0f}c"
                    )
                # If rear is actively blocked under threshold, don't sweep into it
                rear_dist = ctx.rear_reading.distance_cm if ctx.rear_reading else None
                if (
                    ctx.rear_reading
                    and ctx.rear_reading.state == SensorState.BLOCKED
                    and rear_dist is not None
                    and rear_dist < rear_threshold
                ):
                    return reject(
                        f"pivot blocked: rear at {rear_dist:.0f}c < {rear_threshold:.0f}c"
                    )
            else:
                # Old path: fall back to floats. None = unknown hazard.
                front = ctx.front_clearance_cm
                rear = ctx.rear_clearance_cm
                front_unknown = front is None
                rear_unknown = rear is None
                if front_unknown or rear_unknown:
                    return reject(
                        "pivot blocked: unknown sensor state ahead/behind (cannot verify escape)"
                    )
                front_blocked = front < front_threshold
                rear_blocked = rear < rear_threshold
                if front_blocked or rear_blocked:
                    side = "ahead" if front_blocked else "behind"
                    return reject(f"pivot blocked: {side} is blocked")

        # 8. Approved - clear NACK recovery state
        self.nack = NackRecovery()
        return GateDecision(True, command, "approved", self.state)

    # -- convenience for computing LinearAngular -> MotorCommand direction -- #

    @staticmethod
    def direction_of(target: LinearAngular) -> str:
        """Classify a velocity intent as forward / reverse / left / right / stop."""
        if abs(target.linear_mps) < 0.01 and abs(target.angular_rps) < 0.01:
            return "stop"
        if abs(target.linear_mps) > abs(target.angular_rps) * 0.5:
            return "forward" if target.linear_mps > 0 else "reverse"
        return "left" if target.angular_rps > 0 else "right"

    @staticmethod
    def command_direction(command: MotorCommand) -> str:
        """Classify a MotorCommand duty intent as forward / reverse / left / right / stop."""
        if command.brake or (command.left_duty == 0 and command.right_duty == 0):
            return "stop"
        avg_duty = (command.left_duty + command.right_duty) / 2.0
        if avg_duty > 0:
            return "forward"
        if avg_duty < 0:
            return "reverse"
        if command.left_duty < command.right_duty:
            return "left"
        return "right"
