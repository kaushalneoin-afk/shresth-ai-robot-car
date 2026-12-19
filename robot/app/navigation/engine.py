"""Autonomous navigation engine: orchestration + safety-chain boundary.

Responsibilities:
- accept a waypoint route (from MISSION layer)
- each tick: read sonar + vision -> SectorMap -> state machine -> velocity intent
- route the resulting LinearAngular ONLY through the injected MotorController,
  which is the application's single gate/ESP32 boundary. This module never
  touches a link, a GPIO, or a duty value directly (AGENTS.md rule 1).

Emergency stop and the ESP32 comm-loss veto are enforced *here* as well as at
the gate: if the safety context reports no heartbeat (ESP32 lost), or the robot
is estop'd, the engine refuses to command any motion and demands a stop. This
is a navigation-level backstop — the gate remains the last word.
"""

from __future__ import annotations

import math
import time
from typing import TYPE_CHECKING, Any

from app.config.models import NavigationConfig
from app.core.command_arbiter import CommandPriority
from app.hardware.base import UltrasonicScan
from app.navigation.decider import choose_safe_intent, rear_blocked
from app.navigation.map import build_sector_map
from app.navigation.models import Direction, NavResult, NavState, Waypoint
from app.navigation.state import NavigationStateMachine
from app.safety.models import GateDecision, LinearAngular, SafetyContext

if TYPE_CHECKING:
    from app.controllers.interfaces import MotorController


def _steer_toward_waypoint(
    sm, now: float, cfg: NavigationConfig, bearing_rad: float
) -> float:
    """Angular intent toward the waypoint bearing only if that sector is open.

    Never blind-steer: if the waypoint lies through a blocked or stale sector,
    return 0 (hold heading) rather than steer into the hazard. Positive = CCW.
    """
    sector = _bearing_sector(bearing_rad)
    dist = sm.distance(sector)
    if dist is not None and sm.fresh(sector, now, cfg.sensor_max_age_s) \
            and dist >= cfg.nav_clearance_cm:
        return max(-cfg.turn_speed_rps, min(cfg.turn_speed_rps, bearing_rad))
    return 0.0


def _bearing_sector(bearing_rad: float) -> Direction:
    """Map a global bearing (rad) to a robot-frame sector."""
    if bearing_rad > math.radians(15.0):
        return Direction.FRONT_LEFT
    if bearing_rad < math.radians(-15.0):
        return Direction.FRONT_RIGHT
    return Direction.FRONT


class NavigationEngine:
    def __init__(
        self,
        config: NavigationConfig,
        motor: MotorController,
        clock=time.monotonic,
    ) -> None:
        self.config = config
        self.motor = motor
        self.clock = clock
        self.fsm = NavigationStateMachine(config, clock=clock)
        self.last_result: NavResult | None = None
        self._heartbeat_ok = True
        self._battery_ok = True
        self._sensor_simulated = True

    # -- external inputs --------------------------------------------------- #

    def load_route(self, waypoints: list[Waypoint]) -> None:
        self.fsm.load_route(waypoints)
        self._log_route_start(waypoints)

    def set_safety_state(self, *, heartbeat_ok: bool, battery_ok: bool) -> None:
        self._heartbeat_ok = heartbeat_ok
        self._battery_ok = battery_ok

    @staticmethod
    def _log_route_start(waypoints: list[Waypoint]) -> None:
        labels = ", ".join(w.label for w in waypoints)
        from app.diagnostics import get_logger

        get_logger("nav").info(
            "route loaded (%d waypoints): %s", len(waypoints), labels or "(empty)"
        )

    # -- the decision cycle ------------------------------------------------- #

    def tick(
        self,
        scan: UltrasonicScan | None = None,
        perception: dict[str, Any] | None = None,
        dt: float = 0.15,
    ) -> NavResult:
        """One navigation cycle. Produces intent via the state machine and
        hands velocity to the MotorController (the only motor boundary)."""
        now = self.clock()
        sim = scan.simulated if scan is not None else self._sensor_simulated
        sm = build_sector_map(scan, perception, now, self.config, simulated=sim)
        self._sensor_simulated = sim

        # -- hazard backstops ----------------------------------------------- #
        fwd_blocked_local = not self._heartbeat_ok or not self._battery_ok
        result = self._decide(sm, now, fwd_blocked_local, sim)
        self.last_result = result

        # Route intent ONLY through the motor controller boundary.
        if result.state is NavState.IDLE:
            return result
        ctx = SafetyContext(
            battery_ok=self._battery_ok,
            heartbeat_ok=self._heartbeat_ok,
            front_clearance_cm=sm.distance(Direction.FRONT),
            rear_clearance_cm=sm.distance(Direction.REAR),
            motion_required=result.target.linear_mps != 0.0
            or result.target.angular_rps != 0.0,
        )
        if not self._heartbeat_ok or not self._battery_ok:
            decision = self.motor.set_velocity(
                LinearAngular(0.0, 0.0), ctx,
                source="navigation", priority=CommandPriority.NAVIGATION,
            )
            result.details["gate"] = decision.reason
            return result
        decision: GateDecision = self.motor.set_velocity(
            result.target, ctx,
            source="navigation", priority=CommandPriority.NAVIGATION,
        )
        result.details["gate"] = decision.reason
        if not decision.approved:
            # Gate refused: never keep pushing the same blocked intent
            # blindly. Mark the cycle as a stop so callers see the refusal.
            result.target = LinearAngular(0.0, 0.0)
            result.reason = f"gate refused: {decision.reason}"
            result.state = NavState.STOPPED
        # Advance the dead-reckoned pose by the commanded (post-gate) intent.
        self.fsm.update_pose(result.target, dt)
        return result

    def _decide(
        self, sm, now: float, fwd_blocked_local: bool, simulated: bool
    ) -> NavResult:
        """Pure decision layer: state machine + decider -> NavResult."""
        current = self.fsm.current
        if current is None:
            if not self.fsm.waypoints:
                return self._idle(simulated, "no route loaded")
            # Route finished.
            return NavResult(
                state=NavState.ROUTE_DONE, target=LinearAngular(),
                reason="all waypoints reached", waypoint=None,
                progress=1.0, simulated=simulated,
                obstacles=sm.as_dict(now, self.config.sensor_max_age_s),
            )

        if fwd_blocked_local:
            return self._estop(sm, now, simulated, self._heartbeat_ok, self._battery_ok)

        # -- per-waypoint timeout ------------------------------------------- #
        self.fsm.start_waypoint_timer()
        if self.fsm.waypoint_timeout():
            if self.fsm.recovery_attempts_left > 0:
                self.fsm.new_recovery()
                return NavResult(
                    state=NavState.RECOVERING, target=LinearAngular(0.0, 0.0),
                    reason=f"waypoint {current.label} timed out; recovering",
                    waypoint=current, progress=self._progress(current, simulated),
                    simulated=simulated,
                )
            result = NavResult(
                state=NavState.LOST, target=LinearAngular(),
                reason=f"waypoint {current.label} unreachable (timeout, no recovery left)",
                waypoint=current, progress=self._progress(current, simulated),
                simulated=simulated,
            )
            self.fsm.reset()
            return result

        # -- arrival -------------------------------------------------------- #
        if self.fsm.distance_to_target() <= current.tolerance_m:
            self.fsm.on_waypoint_arrived()
            if self.fsm.done:
                return NavResult(
                    state=NavState.ROUTE_DONE, target=LinearAngular(),
                    reason=f"all waypoints reached (last: {current.label})",
                    waypoint=None, progress=1.0, simulated=simulated,
                )
            return NavResult(
                state=NavState.WAYPOINT_ARRIVED, target=LinearAngular(),
                reason=f"arrived at {current.label}",
                waypoint=self.fsm.current,
                progress=self._progress(current, simulated),
                simulated=simulated,
            )

        # -- stuck detection ------------------------------------------------ #
        if self.fsm.stuck():
            if self.fsm.recovery_attempts_left > 0:
                self.fsm.new_recovery()
                return NavResult(
                    state=NavState.RECOVERING, target=LinearAngular(0.0, 0.0),
                    reason=("stuck (no progress in "
                            f"{self.config.stuck_window_s:.0f}s); recovering"),
                    waypoint=current, progress=self._progress(current, simulated),
                    simulated=simulated,
                )
            result = NavResult(
                state=NavState.STUCK, target=LinearAngular(),
                reason="stuck with no recovery attempts left",
                waypoint=current, progress=self._progress(current, simulated),
                simulated=simulated,
            )
            self.fsm.reset()
            return result

        # -- safe intent ---------------------------------------------------- #
        rear_blocked_sensor = rear_blocked(sm, now, self.config)
        state, linear, angular, reason = choose_safe_intent(
            sm, now, self.config, False, rear_blocked_sensor
        )

        obstacles = sm.as_dict(now, self.config.sensor_max_age_s)
        if state is NavState.DRIVING:
            # Forward is clear: steer toward the waypoint bearing, but only if
            # the target sector is usable (never blind-steer into one that is
            # blocked or stale). Otherwise keep to the safest straight drive.
            bearing = self.fsm.bearing_to_target()
            angular = _steer_toward_waypoint(sm, now, self.config, bearing)
            return NavResult(
                state=NavState.DRIVING, target=LinearAngular(linear, angular),
                reason=reason, waypoint=current,
                progress=self._progress(current, simulated),
                simulated=simulated, obstacles=obstacles,
            )
        if state is NavState.AVOIDING or state is NavState.REVERSING:
            return NavResult(
                state=state, target=LinearAngular(linear, angular),
                reason=reason, waypoint=current,
                progress=self._progress(current, simulated),
                simulated=simulated, obstacles=obstacles,
            )
        # STUCK fallthrough: no safe move.
        return NavResult(
            state=NavState.STUCK, target=LinearAngular(),
            reason="no safe direction (all sectors blocked)",
            waypoint=current, progress=self._progress(current, simulated),
            simulated=simulated, obstacles=obstacles,
        )

    # -- helpers ----------------------------------------------------------- #

    def _progress(self, current: Waypoint, simulated: bool) -> float:
        if self.fsm.waypoints:
            return float(self.fsm.waypoints.index(current)) / len(self.fsm.waypoints)
        return 0.0

    @staticmethod
    def _idle(simulated: bool, reason: str) -> NavResult:
        return NavResult(
            state=NavState.IDLE, target=LinearAngular(), reason=reason,
            waypoint=None, progress=0.0, simulated=simulated,
        )

    def _estop(
        self, sm, now, simulated: bool, heartbeat_ok: bool, battery_ok: bool
    ) -> NavResult:
        reason = "heartbeat lost (ESP32 comms)" if not heartbeat_ok else "battery low"
        ctx = SafetyContext(
            battery_ok=battery_ok, heartbeat_ok=heartbeat_ok,
            front_clearance_cm=sm.distance(Direction.FRONT),
            rear_clearance_cm=sm.distance(Direction.REAR),
            motion_required=False,
        )
        self.motor.set_velocity(
            LinearAngular(0.0, 0.0), ctx,
            source="navigation", priority=CommandPriority.NAVIGATION,
        )
        return NavResult(
            state=NavState.ESTOP, target=LinearAngular(),
            reason=f"navigation estop: {reason}", waypoint=self.fsm.current,
            progress=self._progress(self.fsm.current, simulated) if self.fsm.current else 0.0,
            simulated=simulated,
            obstacles=sm.as_dict(now, self.config.sensor_max_age_s),
        )

    @property
    def route_done(self) -> bool:
        return self.fsm.done

    def stop(self) -> None:
        self.motor.stop()

    def emergency_stop(self, source: str, reason: str) -> None:
        self.motor.emergency_stop(source, reason)


__all__ = ["NavigationEngine"]
