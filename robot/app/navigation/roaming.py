"""Continuous Autonomous Roaming Mode.

Architecture:

    RoamingEngine
        reads UltrasonicArray (4 sensors)
        runs RoamingStateMachine (IDLE -> SCANNING -> MOVING_FORWARD -> ...)
        emits LinearAngular intent
        routes through MotionPrimitives -> MotorService -> SafetyGate -> ESP32

The safety gate is the LAST word on every frame; roaming never bypasses it.
The ESP32 independently clamps + approves (obstacle stop, watchdog, sonar fault).

Designed per `docs/IMPLEMENTATION_PLAN.md` Stage 3-5: controlled movement +
obstacle avoidance + mission-independent continuous operation.

Works in both simulation and hardware-test modes. In `dev`/`simulation` the
ultrasonic backends are mocked and values are labelled `simulated`.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from enum import Enum

from app.config.models import RoamingConfig, RobotConfig
from app.core.command_arbiter import CommandPriority
from app.hardware.base import UltrasonicScan
from app.safety.models import (
    LinearAngular,
    SafetyContext,
    SensorReading,
    SensorState,
)

logger = logging.getLogger("robot.navigation.roaming")


# --------------------------------------------------------------------------- #
# Roaming state machine
# --------------------------------------------------------------------------- #

class RoamingState(str, Enum):
    """States of the autonomous roaming state machine.

    Every state has defined entry/exit conditions, movement limits, timeouts
    and sensor requirements. No movement is executed without re-assessing
    fresh sensor readings.
    """

    IDLE = "roam_idle"              # Mode active but not moving
    SCANNING = "roam_scanning"      # Stopped, evaluating all directions
    MOVING_FORWARD = "roam_forward" # Cruising straight
    OBSTACLE_DETECTED = "roam_obstacle"  # Obstacle detected, stopped
    EVALUATING_PATH = "roam_eval"   # Evaluating left/right/rear clearance
    TURNING = "roam_turning"        # Turning to escape obstacle
    RECOVERING = "roam_recovering"  # Reversing or manoeuvring to escape
    UTURN = "roam_uturn"            # 180° in-place spin away from dead end
    STOPPED = "roam_stopped"        # Safe stop - no progress possible


# --------------------------------------------------------------------------- #
# Decision output
# --------------------------------------------------------------------------- #

@dataclass
class RoamingDecision:
    """Output of one roaming decision cycle."""

    state: RoamingState
    target: LinearAngular
    reason: str
    reassess_after_s: float  # how soon to re-evaluate


@dataclass
class RoamingContext:
    """Mutable runtime state tracked by the engine, including loop prevention."""

    state: RoamingState = RoamingState.IDLE
    state_entered_at: float = 0.0
    last_scan: UltrasonicScan | None = None
    last_scan_ts: float = 0.0
    last_decision_ts: float = 0.0
    maneuver_started_at: float = 0.0
    previous_direction: str | None = None  # "forward" | "left" | "right" | "reverse"
    consecutive_blocked_cycles: int = 0
    is_active: bool = False

    # --- Loop prevention tracking ---
    last_successful_turn: str | None = None   # "left" | "right" | None
    recently_blocked: list[str] = field(default_factory=list)  # recently blocked directions
    failed_direction_cooldown: dict[str, float] = field(default_factory=dict)  # dir -> until
    consecutive_recovery_attempts: int = 0
    last_progress_ts: float = 0.0
    turn_flip_count: int = 0  # counts left-right flips for oscillation detection
    last_turn_direction: str | None = None  # last turn direction for oscillation
    uturn_direction_rps: float = 0.0

    def is_direction_cooled_down(self, direction: str, now: float) -> bool:
        """True when a previously-failed direction's cooldown has expired."""
        until = self.failed_direction_cooldown.get(direction, 0.0)
        return now >= until

    def set_direction_cooldown(self, direction: str, now: float, seconds: float) -> None:
        """Mark a direction as cooled-down for `seconds`."""
        self.failed_direction_cooldown[direction] = now + seconds

    def record_blocked(self, direction: str, now: float) -> None:
        """Record that a direction was blocked; maintain a bounded recent list."""
        if direction not in self.recently_blocked:
            self.recently_blocked.append(direction)
        if len(self.recently_blocked) > 8:
            self.recently_blocked.pop(0)

    def is_recently_blocked(self, direction: str) -> bool:
        """True when this direction has been blocked recently."""
        return direction in self.recently_blocked


# --------------------------------------------------------------------------- #
# Decision engine
# --------------------------------------------------------------------------- #


class RoamingEngine:
    """Pure decision logic for continuous autonomous roaming.

    Inputs: UltrasonicScan readings + RoamingConfig.
    Outputs: RoamingDecision with a LinearAngular velocity intent.

    The intent still passes through MotorService -> SafetyGate -> ESP32, so
    the safety gate is the final authority on every frame.
    """

    def __init__(self, config: RobotConfig, roaming_cfg: RoamingConfig) -> None:
        self.config = config
        self.rc = roaming_cfg
        self.ctx = RoamingContext()

    # -- public API ---------------------------------------------------------

    def activate(self) -> None:
        """Called when the user enables roaming mode."""
        self.ctx.is_active = True
        self.ctx.state = RoamingState.SCANNING
        self.ctx.state_entered_at = time.monotonic()
        self.ctx.maneuver_started_at = self.ctx.state_entered_at
        self.ctx.last_progress_ts = self.ctx.state_entered_at
        logger.info("roaming mode ACTIVE (state=SCANNING)")

    def deactivate(self) -> None:
        """Called when the user cancels roaming or a fault occurs."""
        self.ctx.is_active = False
        self.ctx.state = RoamingState.STOPPED
        self.ctx.state_entered_at = time.monotonic()
        logger.info("roaming mode DEACTIVATING (state=STOPPED)")

    def reset(self) -> None:
        """Full reset: clear all state, stop motors implied by caller."""
        self.ctx = RoamingContext()
        logger.info("roaming engine reset")

    def decide(self, scan: UltrasonicScan | None, now: float) -> RoamingDecision:
        """One roaming decision cycle.

        Call from the main tick loop at reassess_interval_s cadence.
        Returns a LinearAngular intent that the caller routes through
        MotorService (gate + ESP32).
        """
        if not self.ctx.is_active:
            return RoamingDecision(
                state=RoamingState.IDLE,
                target=LinearAngular(0.0, 0.0),
                reason="roaming inactive",
                reassess_after_s=self.rc.blocked_recheck_interval_s,
            )

        # Update scan cache
        if scan is not None:
            self.ctx.last_scan = scan
            self.ctx.last_scan_ts = now

        # Sensor freshness check
        scan_age = now - self.ctx.last_scan_ts if self.ctx.last_scan_ts else float("inf")
        sensors_stale = scan_age > self.rc.sensor_max_age_s
        sensors_missing = self.ctx.last_scan is None

        # --- Critical: no valid sensor data -> STOPPED ----------------------
        if sensors_missing or sensors_stale:
            self.ctx.consecutive_blocked_cycles += 1
            return self._transition(
                RoamingState.STOPPED,
                now,
                f"sensors stale ({scan_age:.1f}s) or missing",
                LinearAngular(0.0, 0.0),
                reassess_after_s=0.5,
            )

        # Read the four sonar channels with explicit state
        fl = self._reading("front_left")
        fc = self._reading("front_center")
        fr = self._reading("front_right")
        rr = self._reading("rear")

        # State machine
        if self.ctx.state == RoamingState.SCANNING:
            return self._state_scanning(fl, fc, fr, rr, now)
        if self.ctx.state == RoamingState.MOVING_FORWARD:
            return self._state_moving_forward(fl, fc, fr, rr, now)
        if self.ctx.state == RoamingState.OBSTACLE_DETECTED:
            return self._state_obstacle_detected(fl, fc, fr, rr, now)
        if self.ctx.state == RoamingState.EVALUATING_PATH:
            return self._state_evaluating_path(fl, fc, fr, rr, now)
        if self.ctx.state == RoamingState.TURNING:
            return self._state_turning(fl, fc, fr, rr, now)
        if self.ctx.state == RoamingState.RECOVERING:
            return self._state_recovering(fl, fc, fr, rr, now)
        if self.ctx.state == RoamingState.UTURN:
            return self._state_uturn(fl, fc, fr, rr, now)
        if self.ctx.state == RoamingState.STOPPED:
            return self._state_stopped(now)

        # Fallback
        return RoamingDecision(
            state=RoamingState.STOPPED,
            target=LinearAngular(0.0, 0.0),
            reason="unknown roaming state",
            reassess_after_s=0.5,
        )

    # -- per-state logic ------------------------------------------------------

    def _state_scanning(
        self, fl, fc, fr, rr, now
    ) -> RoamingDecision:
        """Stopped, evaluating all four directions for safe movement."""
        # If front center is CLEAR and all front sensors are clear -> forward
        if self._is_clear(fc) and self._is_clear(fl) and self._is_clear(fr):
            return self._transition(
                RoamingState.MOVING_FORWARD, now,
                "scanning: all front clear, moving forward",
                LinearAngular(self.rc.cruise_speed_mps, 0.0),
                reassess_after_s=self.rc.reassess_interval_s,
            )

        # Front blocked -> evaluate path
        return self._transition(
            RoamingState.EVALUATING_PATH, now,
            "scanning: front blocked or unknown, evaluating path",
            LinearAngular(0.0, 0.0),
            reassess_after_s=self.rc.reassess_interval_s,
        )

    def _state_moving_forward(
        self, fl, fc, fr, rr, now
    ) -> RoamingDecision:
        """Cruise straight; monitor all four sonars with instant reactive avoidance."""
        fc_dist = fc.distance_cm if fc and fc.distance_cm is not None else None
        fl_dist = fl.distance_cm if fl and fl.distance_cm is not None else None
        fr_dist = fr.distance_cm if fr and fr.distance_cm is not None else None
        rr_dist = rr.distance_cm if rr and rr.distance_cm is not None else None

        rear_state = rr.state if rr else SensorState.UNKNOWN
        rear_is_clear = (
            rear_state == SensorState.CLEAR
            and rr_dist is not None
            and rr_dist > self.rc.critical_clearance_cm
        )

        # 1. Front center is busy / blocked / obstacle detected
        if not self._is_clear(fc):
            self.ctx.consecutive_blocked_cycles += 1
            self.ctx.set_direction_cooldown("forward", now, 1.5)
            self.ctx.record_blocked("forward", now)

            # Instant decision: if rear is clear, immediately go back!
            if rear_is_clear:
                self.ctx.consecutive_recovery_attempts += 1
                return self._transition(
                    RoamingState.RECOVERING, now,
                    f"front busy ({fc_dist}cm): instant reverse (rear clear {rr_dist:.0f}cm)",
                    LinearAngular(-self.rc.reverse_speed_mps, 0.0),
                    reassess_after_s=self.rc.reassess_interval_s,
                )

            # Rear is not clear -> immediately take left or right toward clearer flank
            left_d = fl_dist or 0.0
            right_d = fr_dist or 0.0
            if left_d >= self.rc.warning_clearance_cm or right_d >= self.rc.warning_clearance_cm:
                turn_left = left_d >= right_d
                turn_dir = self.rc.turn_speed_rps if turn_left else -self.rc.turn_speed_rps
                turn_lbl = "left" if turn_left else "right"
                self.ctx.last_turn_direction = turn_lbl
                return self._transition(
                    RoamingState.TURNING, now,
                    f"front busy ({fc_dist}cm) & rear blocked: instant turn {turn_lbl}",
                    LinearAngular(0.0, turn_dir),
                    reassess_after_s=self.rc.turn_duration_s,
                )

            # All directions blocked
            return self._transition(
                RoamingState.STOPPED, now,
                "front busy, rear and flanks blocked",
                LinearAngular(0.0, 0.0),
                reassess_after_s=self.rc.blocked_recheck_interval_s,
            )

        # 2. Flank warnings -> turn away from blocked flank
        if self._is_blocked(fl) and self._is_clear(fr):
            return self._transition(
                RoamingState.TURNING, now,
                f"left flank blocked ({fl_dist}cm), turning right",
                LinearAngular(0.0, -self.rc.turn_speed_rps),
                reassess_after_s=self.rc.turn_duration_s,
            )
        if self._is_blocked(fr) and self._is_clear(fl):
            return self._transition(
                RoamingState.TURNING, now,
                f"right flank blocked ({fr_dist}cm), turning left",
                LinearAngular(0.0, self.rc.turn_speed_rps),
                reassess_after_s=self.rc.turn_duration_s,
            )
        if self._is_blocked(fl) and self._is_blocked(fr):
            if rear_is_clear:
                return self._transition(
                    RoamingState.RECOVERING, now,
                    "both flanks blocked: instant reverse",
                    LinearAngular(-self.rc.reverse_speed_mps, 0.0),
                    reassess_after_s=self.rc.reassess_interval_s,
                )
            return self._transition(
                RoamingState.TURNING, now,
                "both flanks blocked: turning left",
                LinearAngular(0.0, self.rc.turn_speed_rps),
                reassess_after_s=self.rc.turn_duration_s,
            )

        # 3. All clear -> keep cruising
        self.ctx.consecutive_blocked_cycles = 0
        self.ctx.last_progress_ts = now
        return self._transition(
            RoamingState.MOVING_FORWARD, now,
            "forward: all clear",
            LinearAngular(self.rc.cruise_speed_mps, 0.0),
            reassess_after_s=self.rc.reassess_interval_s,
        )

    def _state_obstacle_detected(
        self, fl, fc, fr, rr, now
    ) -> RoamingDecision:
        """Obstacle detected ahead; immediately reverse or resume."""
        # Front cleared -> resume forward
        if self._is_clear(fc):
            self.ctx.consecutive_blocked_cycles = 0
            return self._transition(
                RoamingState.MOVING_FORWARD, now,
                "obstacle cleared: resuming forward",
                LinearAngular(self.rc.cruise_speed_mps, 0.0),
                reassess_after_s=self.rc.reassess_interval_s,
            )
        rr_dist = rr.distance_cm if rr and rr.distance_cm is not None else None
        rear_state = rr.state if rr else SensorState.UNKNOWN
        rear_is_clear = (
            rear_state == SensorState.CLEAR
            and rr_dist is not None
            and rr_dist > self.rc.critical_clearance_cm
        )
        if rear_is_clear:
            return self._transition(
                RoamingState.RECOVERING, now,
                "obstacle detected: instant reverse",
                LinearAngular(-self.rc.reverse_speed_mps, 0.0),
                reassess_after_s=self.rc.reassess_interval_s,
            )
        return self._state_evaluating_path(fl, fc, fr, rr, now)

    def _state_evaluating_path(
        self, fl, fc, fr, rr, now
    ) -> RoamingDecision:
        """Evaluate left and right clearance; choose safest feasible turn, reverse, or U-turn."""
        # Check if all front channels have cleared
        if self._is_clear(fc) and self._is_clear(fl) and self._is_clear(fr):
            self.ctx.consecutive_blocked_cycles = 0
            self.ctx.consecutive_recovery_attempts = 0
            return self._transition(
                RoamingState.MOVING_FORWARD, now,
                "eval: all front clear, moving forward",
                LinearAngular(self.rc.cruise_speed_mps, 0.0),
                reassess_after_s=self.rc.reassess_interval_s,
            )

        # Get flank and rear distances
        fc_dist = fc.distance_cm if fc and fc.distance_cm is not None else None
        fl_dist = fl.distance_cm if fl and fl.distance_cm is not None else None
        fr_dist = fr.distance_cm if fr and fr.distance_cm is not None else None
        rr_dist = rr.distance_cm if rr and rr.distance_cm is not None else None

        # Rear clearance check
        rear_state = rr.state if rr else SensorState.UNKNOWN
        rear_is_clear = (
            rear_state == SensorState.CLEAR
            and rr_dist is not None
            and rr_dist > self.rc.critical_clearance_cm
        )

        # Dead end escape: if we already reversed once, execute 180° U-turn!
        if self.ctx.consecutive_recovery_attempts >= 1:
            uturn_dir = (
                self.rc.turn_speed_rps
                if (fl_dist or 0) >= (fr_dist or 0)
                else -self.rc.turn_speed_rps
            )
            self.ctx.uturn_direction_rps = uturn_dir
            self.ctx.last_turn_direction = "left" if uturn_dir > 0 else "right"
            self.ctx.consecutive_recovery_attempts = 0
            turn_lbl = self.ctx.last_turn_direction
            return self._transition(
                RoamingState.UTURN, now,
                f"eval: dead end recovery, U-turn ({turn_lbl})",
                LinearAngular(0.0, uturn_dir),
                reassess_after_s=self.rc.uturn_duration_s,
            )

        # If front is too close (< warning_clearance_cm), pivoting in place
        # sweeps the front corner into the obstacle (and SafetyGate will veto).
        # If rear is clear, reverse back first to create turning clearance.
        if fc_dist is not None and fc_dist < self.rc.warning_clearance_cm and rear_is_clear:
            if self.ctx.consecutive_recovery_attempts < self.rc.max_consecutive_recoveries:
                self.ctx.consecutive_recovery_attempts += 1
                return self._transition(
                    RoamingState.RECOVERING, now,
                    f"eval: front tight ({fc_dist:.0f}cm), reversing for turn space",
                    LinearAngular(-self.rc.reverse_speed_mps, 0.0),
                    reassess_after_s=self.rc.reverse_duration_s,
                )

        # Choose best clear flank (must be >= clear_clearance_cm)
        best_flank = None
        best_flank_dist = -1.0
        for label, dist in (("left", fl_dist), ("right", fr_dist)):
            if dist is not None and dist >= self.rc.clear_clearance_cm:
                if self.ctx.is_direction_cooled_down(label, now):
                    if dist > best_flank_dist:
                        best_flank = label
                        best_flank_dist = dist

        if best_flank is not None:
            # Turn toward the clear flank at high duty
            turn_dir = self.rc.turn_speed_rps if best_flank == "left" else -self.rc.turn_speed_rps
            # Oscillation detection: count left-right flips
            if self.ctx.last_turn_direction is not None \
                    and self.ctx.last_turn_direction != best_flank:
                self.ctx.turn_flip_count += 1
            else:
                self.ctx.turn_flip_count = 0
            self.ctx.last_turn_direction = best_flank
            self.ctx.last_successful_turn = best_flank
            self.ctx.last_progress_ts = now
            self.ctx.consecutive_recovery_attempts = 0
            return self._transition(
                RoamingState.TURNING, now,
                f"eval: turn {best_flank} ({best_flank_dist:.0f}cm clear)",
                LinearAngular(0.0, turn_dir),
                reassess_after_s=self.rc.turn_duration_s,
            )

        # No clear flank. Check rear for reverse (must be valid and clear).
        if rear_is_clear:
            self.ctx.consecutive_recovery_attempts += 1
            if self.ctx.consecutive_recovery_attempts > self.rc.max_consecutive_recoveries:
                return self._transition(
                    RoamingState.STOPPED, now,
                    f"eval: max recovery attempts ({self.rc.max_consecutive_recoveries}) exceeded",
                    LinearAngular(0.0, 0.0),
                    reassess_after_s=self.rc.blocked_recheck_interval_s,
                )
            return self._transition(
                RoamingState.RECOVERING, now,
                f"eval: reversing ({rr_dist:.0f}cm rear clear)",
                LinearAngular(-self.rc.reverse_speed_mps, 0.0),
                reassess_after_s=self.rc.reverse_duration_s,
            )

        # Warning clearance flank check (>= warning_clearance_cm) if rear blocked
        warn_flank = None
        warn_flank_dist = -1.0
        for label, dist in (("left", fl_dist), ("right", fr_dist)):
            if dist is not None and dist >= self.rc.warning_clearance_cm:
                if self.ctx.is_direction_cooled_down(label, now):
                    if dist > warn_flank_dist:
                        warn_flank = label
                        warn_flank_dist = dist

        if warn_flank is not None:
            turn_dir = self.rc.turn_speed_rps if warn_flank == "left" else -self.rc.turn_speed_rps
            self.ctx.last_turn_direction = warn_flank
            return self._transition(
                RoamingState.TURNING, now,
                f"eval: tight flank turn {warn_flank} ({warn_flank_dist:.0f}cm clearance)",
                LinearAngular(0.0, turn_dir),
                reassess_after_s=self.rc.turn_duration_s,
            )

        # Rear is UNKNOWN -> never reverse on unknown rear (safety rule)
        if rear_state in (SensorState.UNKNOWN, SensorState.STALE):
            self.ctx.record_blocked("reverse", now)
            self.ctx.set_direction_cooldown("reverse", now, self.rc.blocked_recheck_interval_s)

        # All directions blocked or unknown -> mark them blocked
        if not self._is_clear(fl):
            self.ctx.record_blocked("left", now)
        if not self._is_clear(fr):
            self.ctx.record_blocked("right", now)

        # Check oscillation: too many left-right flips -> STOPPED
        if self.ctx.turn_flip_count >= self.rc.oscillation_max_flips:
            return self._transition(
                RoamingState.STOPPED, now,
                f"eval: oscillation detected ({self.ctx.turn_flip_count} flips)",
                LinearAngular(0.0, 0.0),
                reassess_after_s=self.rc.blocked_recheck_interval_s,
            )

        # Truly boxed in -> STOPPED state
        self.ctx.consecutive_blocked_cycles += 1
        return self._transition(
            RoamingState.STOPPED, now,
            "eval: all directions blocked or unknown",
            LinearAngular(0.0, 0.0),
            reassess_after_s=self.rc.blocked_recheck_interval_s,
        )

    def _state_turning(
        self, fl, fc, fr, rr, now
    ) -> RoamingDecision:
        """Execute turn; as soon as front clears seamlessly cruise forward without braking."""
        elapsed = now - self.ctx.maneuver_started_at
        fl_dist = fl.distance_cm if fl and fl.distance_cm is not None else None
        fr_dist = fr.distance_cm if fr and fr.distance_cm is not None else None
        rr_dist = rr.distance_cm if rr and rr.distance_cm is not None else None

        rear_state = rr.state if rr else SensorState.UNKNOWN
        rear_is_clear = (
            rear_state == SensorState.CLEAR
            and rr_dist is not None
            and rr_dist > self.rc.critical_clearance_cm
        )

        all_front_clear = (
            self._is_clear(fc)
            and (fl is None or fl_dist is None or fl_dist >= self.rc.warning_clearance_cm)
            and (fr is None or fr_dist is None or fr_dist >= self.rc.warning_clearance_cm)
        )
        # As soon as front clears early after heading change (elapsed >= 0.4s) -> seamless forward
        if elapsed >= 0.4 and all_front_clear:
            self.ctx.consecutive_blocked_cycles = 0
            self.ctx.last_progress_ts = now
            return self._transition(
                RoamingState.MOVING_FORWARD, now,
                "turn: front cleared early, seamless cruise forward",
                LinearAngular(self.rc.cruise_speed_mps, 0.0),
                reassess_after_s=self.rc.reassess_interval_s,
            )

        if elapsed >= self.rc.turn_duration_s or self._maneuver_expired(now):
            if all_front_clear:
                return self._transition(
                    RoamingState.MOVING_FORWARD, now,
                    "turn: completed, front clear -> forward",
                    LinearAngular(self.rc.cruise_speed_mps, 0.0),
                    reassess_after_s=self.rc.reassess_interval_s,
                )
            if rear_is_clear:
                return self._transition(
                    RoamingState.RECOVERING, now,
                    "turn: completed but front tight, instant reverse",
                    LinearAngular(-self.rc.reverse_speed_mps, 0.0),
                    reassess_after_s=self.rc.reassess_interval_s,
                )
            uturn_dir = (
                self.rc.turn_speed_rps if (fl_dist or 0) >= (fr_dist or 0)
                else -self.rc.turn_speed_rps
            )
            self.ctx.uturn_direction_rps = uturn_dir
            return self._transition(
                RoamingState.UTURN, now,
                "turn: completed but blocked, U-turn",
                LinearAngular(0.0, uturn_dir),
                reassess_after_s=self.rc.uturn_duration_s,
            )

        turn_dir = (
            self.rc.turn_speed_rps if self.ctx.last_turn_direction == "left"
            else -self.rc.turn_speed_rps
        )
        return self._transition(
            RoamingState.TURNING, now,
            "turning",
            LinearAngular(0.0, turn_dir),
            reassess_after_s=self.rc.reassess_interval_s,
        )

    def _state_recovering(
        self, fl, fc, fr, rr, now
    ) -> RoamingDecision:
        """Reverse continuously until front clears, then take left or right without braking."""
        elapsed = now - self.ctx.maneuver_started_at
        fc_dist = fc.distance_cm if fc and fc.distance_cm is not None else None
        fl_dist = fl.distance_cm if fl and fl.distance_cm is not None else None
        fr_dist = fr.distance_cm if fr and fr.distance_cm is not None else None
        rr_dist = rr.distance_cm if rr and rr.distance_cm is not None else None

        rear_state = rr.state if rr else SensorState.UNKNOWN
        rear_is_clear = (
            rear_state == SensorState.CLEAR
            and rr_dist is not None
            and rr_dist > self.rc.critical_clearance_cm
        )

        # 1. Rear obstacle appeared or rear clearance lost -> seamless turn
        if not rear_is_clear:
            left_d = fl_dist or 0.0
            right_d = fr_dist or 0.0
            turn_left = left_d >= right_d
            turn_dir = self.rc.turn_speed_rps if turn_left else -self.rc.turn_speed_rps
            turn_lbl = "left" if turn_left else "right"
            self.ctx.last_turn_direction = turn_lbl
            return self._transition(
                RoamingState.TURNING, now,
                f"recovering: rear limit reached ({rr_dist}cm), seamless turn {turn_lbl}",
                LinearAngular(0.0, turn_dir),
                reassess_after_s=self.rc.turn_duration_s,
            )

        # 2. Front cleared check
        fc_clear = self._is_clear(fc)
        fl_clear = fl is None or fl_dist is None or fl_dist >= self.rc.warning_clearance_cm
        fr_clear = fr is None or fr_dist is None or fr_dist >= self.rc.warning_clearance_cm

        # As soon as front clears (with at least 0.2s of reverse motion) -> instant seamless turn!
        if elapsed >= 0.2 and fc_clear and fl_clear and fr_clear:
            self.ctx.consecutive_blocked_cycles = 0
            self.ctx.consecutive_recovery_attempts = 0
            self.ctx.last_progress_ts = now

            left_d = fl_dist or 0.0
            right_d = fr_dist or 0.0
            turn_left = left_d >= right_d
            turn_dir = self.rc.turn_speed_rps if turn_left else -self.rc.turn_speed_rps
            turn_lbl = "left" if turn_left else "right"
            self.ctx.last_turn_direction = turn_lbl

            return self._transition(
                RoamingState.TURNING, now,
                f"recovering: front cleared ({fc_dist}cm), turn {turn_lbl} without braking",
                LinearAngular(0.0, turn_dir),
                reassess_after_s=self.rc.turn_duration_s,
            )

        # 3. Reverse timeout reached
        if elapsed >= self.rc.reverse_duration_s or self._maneuver_expired(now):
            left_d = fl_dist or 0.0
            right_d = fr_dist or 0.0
            turn_left = left_d >= right_d
            turn_dir = self.rc.turn_speed_rps if turn_left else -self.rc.turn_speed_rps
            turn_lbl = "left" if turn_left else "right"
            self.ctx.last_turn_direction = turn_lbl
            # If both flanks tight (< warning_clearance_cm) or dead end recovery: U-turn!
            if left_d < self.rc.warning_clearance_cm and right_d < self.rc.warning_clearance_cm:
                self.ctx.uturn_direction_rps = turn_dir
                self.ctx.consecutive_recovery_attempts = 0
                return self._transition(
                    RoamingState.UTURN, now,
                    f"recovering: dead end flanks tight, seamless U-turn ({turn_lbl})",
                    LinearAngular(0.0, turn_dir),
                    reassess_after_s=self.rc.uturn_duration_s,
                )
            return self._transition(
                RoamingState.TURNING, now,
                f"recovering: reverse duration completed, seamless turn {turn_lbl}",
                LinearAngular(0.0, turn_dir),
                reassess_after_s=self.rc.turn_duration_s,
            )

        # 4. Continue reversing until front clears
        self.ctx.last_progress_ts = now
        return self._transition(
            RoamingState.RECOVERING, now,
            "reversing until front clear",
            LinearAngular(-self.rc.reverse_speed_mps, 0.0),
            reassess_after_s=self.rc.reassess_interval_s,
        )

    def _state_uturn(
        self, fl, fc, fr, rr, now
    ) -> RoamingDecision:
        """Execute 180° U-turn away from a dead end, then re-assess."""
        expired = (now - self.ctx.maneuver_started_at) >= self.rc.uturn_duration_s
        if expired or self._maneuver_expired(now):
            self.ctx.consecutive_recovery_attempts = 0
            return self._transition(
                RoamingState.EVALUATING_PATH, now,
                "uturn: maneuver completed, re-evaluate",
                LinearAngular(0.0, 0.0),
                reassess_after_s=self.rc.reassess_interval_s,
            )
        # If front cleared early after at least 1.0 s of turning, resume forward
        if self._is_clear(fc) and (now - self.ctx.maneuver_started_at) >= 1.0:
            self.ctx.consecutive_recovery_attempts = 0
            self.ctx.consecutive_blocked_cycles = 0
            self.ctx.last_progress_ts = now
            return self._transition(
                RoamingState.MOVING_FORWARD, now,
                "uturn: front cleared, moving forward",
                LinearAngular(self.rc.cruise_speed_mps, 0.0),
                reassess_after_s=self.rc.reassess_interval_s,
            )
        turn_dir = self.ctx.uturn_direction_rps or self.rc.turn_speed_rps
        return self._transition(
            RoamingState.UTURN, now,
            "executing U-turn",
            LinearAngular(0.0, turn_dir),
            reassess_after_s=self.rc.reassess_interval_s,
        )

    def _state_stopped(self, now) -> RoamingDecision:
        """Safe STOPPED state. Re-check periodically for escape."""
        self.ctx.consecutive_blocked_cycles += 1
        # Periodically re-evaluate: if anything cleared, try again
        if self.ctx.last_scan is not None:
            fc = self._reading("front_center")
            if self._is_clear(fc):
                self.ctx.consecutive_blocked_cycles = 0
                self.ctx.consecutive_recovery_attempts = 0
                self.ctx.turn_flip_count = 0
                return self._transition(
                    RoamingState.SCANNING, now,
                    "stopped: front clear, re-scanning",
                    LinearAngular(0.0, 0.0),
                    reassess_after_s=self.rc.reassess_interval_s,
                )
        return RoamingDecision(
            state=RoamingState.STOPPED,
            target=LinearAngular(0.0, 0.0),
            reason="stopped: no safe path",
            reassess_after_s=self.rc.blocked_recheck_interval_s,
        )

    # -- helpers --------------------------------------------------------------

    def _reading(self, label: str) -> SensorReading | None:
        """Get a SensorReading for one sonar channel from the cached scan."""
        if self.ctx.last_scan is None:
            return None
        dist = self.ctx.last_scan.distance(label)
        sample = self.ctx.last_scan.samples.get(label)
        if dist is None:
            # UNKNOWN or STALE: no valid reading
            return SensorReading(
                label=label,
                angle_deg=sample.angle_deg if sample else 0.0,
                distance_cm=None,
                state=SensorState.UNKNOWN,
                timeout=not (sample and sample.no_target),
                note=(sample.note if sample else "no scan data"),
            )
        # Determine CLEAR vs BLOCKED
        if sample and sample.no_target:
            state = SensorState.CLEAR  # empty beam from proven sensor
        elif dist >= self.rc.clear_clearance_cm:
            state = SensorState.CLEAR
        else:
            state = SensorState.BLOCKED
        return SensorReading(
            label=label,
            angle_deg=sample.angle_deg if sample else 0.0,
            distance_cm=dist,
            state=state,
            note=sample.note if sample else "",
        )

    def _dist(self, label: str) -> float | None:
        """Read one sonar channel distance from the cached scan."""
        r = self._reading(label)
        return None if r is None else r.distance_cm

    def _maneuver_expired(self, now) -> bool:
        """True if the current maneuver has run its duration."""
        return (now - self.ctx.maneuver_started_at) >= self.rc.maneuver_timeout_s

    def _is_clear(self, reading: SensorReading | None) -> bool:
        """A reading is CLEAR when it has a valid distance >= clear threshold."""
        if reading is None:
            return False
        return (reading.state == SensorState.CLEAR
                and reading.distance_cm is not None
                and reading.distance_cm >= self.rc.clear_clearance_cm)

    def _is_blocked(self, reading: SensorReading | None) -> bool:
        """A reading is BLOCKED when it has a valid distance < clear threshold."""
        if reading is None:
            return False
        return reading.state == SensorState.BLOCKED or (
            reading.distance_cm is not None
            and reading.distance_cm < self.rc.clear_clearance_cm
        )

    def _transition(
        self, new_state: RoamingState, now: float, reason: str,
        target: LinearAngular, reassess_after_s: float,
    ) -> RoamingDecision:
        """Record a state transition and return a decision."""
        changed = new_state != self.ctx.state
        if changed:
            logger.info(
                "roaming: %s -> %s (%s)",
                self.ctx.state.value, new_state.value, reason,
            )
            self.ctx.state = new_state
            self.ctx.state_entered_at = now
            if new_state in (RoamingState.TURNING, RoamingState.RECOVERING, RoamingState.UTURN):
                self.ctx.maneuver_started_at = now
        self.ctx.last_decision_ts = now
        return RoamingDecision(
            state=new_state,
            target=target,
            reason=reason,
            reassess_after_s=reassess_after_s,
        )


# --------------------------------------------------------------------------- #
# High-level wrapper that owns the MotorService boundary
# --------------------------------------------------------------------------- #


class RoamingController:
    """Owns the roaming mode lifecycle and bridges to MotorService.

    This is the object the main runtime creates and ticks. It:
      - holds the RoamingEngine (pure decisions)
      - owns the MotorService boundary
      - enforces that no motor command leaves without passing SafetyGate
      - handles NACK recovery: cancels pending movement, obtains fresh
        sensor readings, and recalculates navigation decisions
      - reports roaming status through the status socket
    """

    def __init__(
        self,
        config: RobotConfig,
        roaming_cfg: RoamingConfig,
        motor_service,
        ultrasonic_array,
    ) -> None:
        self.config = config
        self.rc = roaming_cfg
        self.motor = motor_service
        self.ultrasonic = ultrasonic_array
        self.engine = RoamingEngine(config, roaming_cfg)
        self.logger = logging.getLogger("robot.navigation.roaming.controller")
        self._last_decision: RoamingDecision | None = None

    # -- lifecycle ----------------------------------------------------------

    def start(self) -> None:
        """Activate roaming mode (called when user requests it)."""
        if not self.engine.ctx.is_active:
            self.engine.activate()
            self.logger.info("roaming controller started")

    def stop(self) -> None:
        """Deactivate roaming and command a controlled halt."""
        self.engine.deactivate()
        # Send one final brake through MotorService (gate + ESP32)
        self.motor.stop()
        self.logger.info("roaming controller stopped")

    def pause(self, reason: str) -> None:
        """Step aside without touching the wheels.

        Used when an operator takes the wheel: the operator's own command is
        the next frame, and another brake from here would fight it. The lease
        is released so nothing but the operator can re-acquire the motors, and
        roaming stays off until it is started again explicitly.
        """
        self.engine.deactivate()
        self.motor.complete_active_command("roaming")
        self.logger.info("roaming paused: %s", reason)

    def is_active(self) -> bool:
        return self.engine.ctx.is_active

    # -- tick ---------------------------------------------------------------

    def tick(self, dt: float) -> RoamingDecision | None:
        """One roaming tick: read sensors, decide, command motors.

        Returns the RoamingDecision for status reporting.
        Call from the main loop at reassess_interval_s cadence.

        NACK handling: if the previous command was NACKed, this method:
          1. Does not resend the same command
          2. Obtains fresh sensor readings
          3. Recalculates the navigation decision from scratch
          4. Respects the gate's bounded recovery window
        """
        if not self.engine.ctx.is_active:
            return None

        now = time.monotonic()

        # Read sensors through the UltrasonicArray backend
        scan = None
        try:
            scan = self.ultrasonic.scan()
        except Exception:  # noqa: BLE001 - sensor loss is a fault
            self.logger.exception("ultrasonic scan failed")
            return self._idle_decision(now, "sensor scan failed")

        decision = self.engine.decide(scan, now)

        # If NACK recovery is active and still in its window, only suppress
        # if the engine is attempting to move in the SAME blocked direction.
        # Escaping in an unblocked direction (e.g. reverse or turn away from a
        # blocked front) is permitted immediately without waiting out the freeze.
        nack_recovery = self.motor.service.gate.nack
        if nack_recovery.cancelled_command and now < nack_recovery.recovery_until:
            from app.safety.gate import SafetyGate
            dec_dir = SafetyGate.direction_of(decision.target)
            if dec_dir == nack_recovery.blocked_direction:
                return self._idle_decision(now, f"nack recovery active for {dec_dir}")

        # Route the velocity intent through MotorService -> SafetyGate -> ESP32
        ctx = SafetyContext(
            heartbeat_ok=True,   # heartbeat is maintained by the main link loop
            battery_ok=True,     # battery is advisory (protect_motion=false)
            motion_required=abs(decision.target.linear_mps) > 0.01
                         or abs(decision.target.angular_rps) > 0.01,
            front_clearance_cm=scan.front_clearance_cm(),
            rear_clearance_cm=scan.rear_clearance_cm(),
        )

        # Attach per-sensor readings to the context for the safety gate
        front_thresh = self.config.ultrasonic.front_clearance_cm
        rear_thresh = self.config.ultrasonic.rear_clearance_cm
        ctx.front_readings = {
            label: self._sensor_reading(scan, label, front_thresh)
            for label in ("front_left", "front_center", "front_right")
        }
        ctx.rear_reading = self._sensor_reading(scan, "rear", rear_thresh)
        # Propagate NACK state
        ctx.last_nack_reason = nack_recovery.last_nack_reason
        ctx.nack_count = nack_recovery.consecutive_nacks
        ctx.nack_cancelled = nack_recovery.cancelled_command

        try:
            gate_decision = self.motor.request(
                decision.target, ctx, dt,
                source="roaming", priority=CommandPriority.ROAMING,
            )
            self._last_decision = decision

            if not gate_decision.approved:
                key = ("refused", gate_decision.reason)
                if key != getattr(self, "_last_log_key", None):
                    self._last_log_key = key
                    self.logger.warning(
                        "roaming intent refused by gate: %s",
                        gate_decision.reason,
                    )
                # The gate already commanded a brake and recorded the NACK.
                # If forward was refused, immediately trigger reverse if rear is clear, or turn!
                if decision.state == RoamingState.MOVING_FORWARD:
                    self.engine.ctx.set_direction_cooldown("forward", now, 1.5)
                    self.engine.ctx.record_blocked("forward", now)
                    rr_sample = self.engine._reading("rear")
                    rr_dist = (
                        rr_sample.distance_cm
                        if rr_sample and rr_sample.distance_cm is not None
                        else None
                    )
                    if (
                        rr_sample
                        and rr_sample.state == SensorState.CLEAR
                        and rr_dist is not None
                        and rr_dist > self.rc.critical_clearance_cm
                    ):
                        self.engine.ctx.state = RoamingState.RECOVERING
                        self.engine.ctx.maneuver_started_at = now
                    else:
                        self.engine.ctx.state = RoamingState.EVALUATING_PATH
            else:
                # One line per decision, not per tick. This runs at the sensor
                # cadence; with a dead sonar set every tick said the same thing
                # 5 times a second and buried the rest of the journal.
                key = ("drive", decision.state,
                       round(decision.target.linear_mps, 2),
                       round(decision.target.angular_rps, 2),
                       decision.reason)
                if key != getattr(self, "_last_log_key", None):
                    self._last_log_key = key
                    self.logger.info(
                        "roaming drive: linear=%.2f angular=%.2f reason=%s",
                        decision.target.linear_mps,
                        decision.target.angular_rps,
                        decision.reason,
                    )
        except Exception:  # noqa: BLE001 - link loss is a fault
            self.logger.exception("motor command failed")
            # Link loss -> ESP32 watchdog will stop motors; stop requesting
            return self._idle_decision(now, "motor command failed")

        return decision

    def _idle_decision(self, now: float, reason: str) -> RoamingDecision:
        """Return a no-motion decision during recovery or fault."""
        return RoamingDecision(
            state=self.engine.ctx.state,
            target=LinearAngular(0.0, 0.0),
            reason=reason,
            reassess_after_s=self.rc.reassess_interval_s,
        )

    @staticmethod
    def _sensor_reading(scan: UltrasonicScan, label: str, threshold_cm: float = 25.0):
        """Extract a SensorReading-like object from an UltrasonicScan sample."""
        samples = scan.samples if scan and scan.samples else {}
        sample = samples.get(label)
        if sample is None:
            return None
        state = SensorState.UNKNOWN
        if sample.distance_cm is not None:
            if sample.no_target:
                state = SensorState.CLEAR
            elif sample.distance_cm >= threshold_cm:
                state = SensorState.CLEAR
            else:
                state = SensorState.BLOCKED
        return SensorReading(
            label=label,
            angle_deg=sample.angle_deg,
            distance_cm=sample.distance_cm,
            state=state,
            raw_echo_us=None,
            timeout=sample.distance_cm is None and not sample.no_target,
            last_success_ts=None,
            note=sample.note,
        )

    # -- status -------------------------------------------------------------

    def status(self) -> dict:
        """Return a serializable status summary for the status socket."""
        e = self.engine
        return {
            "mode": "autonomous_roaming",
            "active": e.ctx.is_active,
            "state": e.ctx.state.value,
            "reason": self._last_decision.reason if self._last_decision else "",
            "simulated": e.ctx.last_scan.simulated if e.ctx.last_scan else None,
            "sonar": {
                "front_left": e.ctx.last_scan.distance("front_left")
                    if e.ctx.last_scan else None,
                "front_center": e.ctx.last_scan.distance("front_center")
                    if e.ctx.last_scan else None,
                "front_right": e.ctx.last_scan.distance("front_right")
                    if e.ctx.last_scan else None,
                "rear": e.ctx.last_scan.distance("rear")
                    if e.ctx.last_scan else None,
            },
            "nack": {
                "count": e.ctx.consecutive_blocked_cycles,
                "last_reason": getattr(self.motor.service.gate.nack, 'last_nack_reason', None),
                "recovery_active": self.motor.service.gate.nack.cancelled_command,
            },
        }



