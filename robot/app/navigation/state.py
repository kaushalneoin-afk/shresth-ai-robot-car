"""Navigation state machine: waypoints, progress, stuck, timeout, recovery.

Owns the route (waypoint list, current target, progress history), the current
NavState, and the diagnostic counters: stuck windows, per-waypoint timeouts,
and recovery attempts. The engine drives it once per cycle and feeds back the
chosen velocity intent; this module stays hypothetical-free and testable.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from app.config.models import NavigationConfig
from app.navigation.models import NavState, Pose, Waypoint


@dataclass
class RouteHistory:
    """Metrics for one route, updated by the state machine."""

    started_at: float = field(default_factory=time.monotonic)
    waypoint_arrivals: int = 0
    recovery_events: int = 0
    stuck_events: int = 0
    timeouts: int = 0
    etas_applied: int = 0

    def as_dict(self) -> dict:
        return {
            "waypoint_arrivals": self.waypoint_arrivals,
            "recovery_events": self.recovery_events,
            "stuck_events": self.stuck_events,
            "timeouts": self.timeouts,
        }


class NavigationStateMachine:
    """Tracks route + pose progress and emits nav sub-states."""

    def __init__(
        self,
        config: NavigationConfig,
        clock=time.monotonic,
    ) -> None:
        self.config = config
        self.clock = clock
        self.waypoints: list[Waypoint] = []
        self.index = 0
        self.history = RouteHistory()
        self.pose = Pose(simulated=True)
        self.last_state = NavState.IDLE
        self._waypoint_deadline: float | None = None
        self._last_progress_x = 0.0
        self._last_progress_y = 0.0
        self._stuck_since: float | None = None
        self.recovery_attempts_left = config.recover_attempts

    # -- route management -------------------------------------------------- #

    def load_route(self, waypoints: list[Waypoint]) -> None:
        self.waypoints = [w for w in waypoints]
        self.index = 0
        self.history = RouteHistory(started_at=self.clock())
        self.recovery_attempts_left = self.config.recover_attempts
        self._waypoint_deadline = None
        self._stuck_since = None
        self.last_state = NavState.AWAITING_START

    @property
    def current(self) -> Waypoint | None:
        if not self.waypoints or self.index >= len(self.waypoints):
            return None
        return self.waypoints[self.index]

    @property
    def remaining(self) -> int:
        if not self.waypoints:
            return 0
        return max(0, len(self.waypoints) - self.index)

    @property
    def done(self) -> bool:
        return bool(self.waypoints) and self.index >= len(self.waypoints)

    def reset(self) -> None:
        self.waypoints = []
        self.index = 0
        self.last_state = NavState.IDLE
        self._waypoint_deadline = None
        self._stuck_since = None

    # -- per-cycle update --------------------------------------------------- #

    def target_waypoint(self) -> Waypoint:
        """The waypoint we are headed to (raises if route empty)."""
        wp = self.current
        if wp is None:
            raise LookupError("navigation route empty")
        return wp

    def bearing_to_target(self) -> float:
        return self.target_waypoint().bearing_from(self.pose)

    def distance_to_target(self) -> float:
        return self.target_waypoint().distance_to(self.pose)

    def update_pose(self, target, dt: float) -> None:
        self.pose.integrate(target, dt)

    def on_waypoint_arrived(self) -> None:
        """Advance to the next waypoint, restarting per-waypoint timers."""
        self.index += 1
        self.history.waypoint_arrivals += 1
        self._waypoint_deadline = None
        self._stuck_since = None
        self.recovery_attempts_left = self.config.recover_attempts
        self._last_progress_x = self.pose.x_m
        self._last_progress_y = self.pose.y_m

    # -- hazard checks ------------------------------------------------------ #

    def waypoint_timeout(self) -> bool:
        """True when we have tracked the current waypoint beyond its ETA."""
        wp = self.current
        if wp is None:
            return False
        if self._waypoint_deadline is None:
            return False
        if self.clock() > self._waypoint_deadline:
            self.history.timeouts += 1
            return True
        return False

    def start_waypoint_timer(self) -> None:
        if self._waypoint_deadline is None:
            self._waypoint_deadline = self.clock() + self.config.waypoint_timeout_s

    def step_progress(self) -> float:
        """Distance moved since the last progress mark (for stuck detection)."""
        return max(
            0.0,
            abs(self.pose.x_m - self._last_progress_x)
            + abs(self.pose.y_m - self._last_progress_y),
        )

    def stuck(self) -> bool:
        """Moved nothing meaningful inside the stuck window -> stuck."""
        if self._stuck_since is None:
            self._stuck_since = self.clock()
            self._last_progress_x = self.pose.x_m
            self._last_progress_y = self.pose.y_m
            self.history.stuck_events += 1
            return False
        elapsed = self.clock() - self._stuck_since
        if elapsed < self.config.stuck_window_s:
            return False
        if self.step_progress() < self.config.stuck_progress_m:
            return True
        # Progress resumed: reset the window.
        self._stuck_since = None
        self._last_progress_x = self.pose.x_m
        self._last_progress_y = self.pose.y_m
        return False

    def new_recovery(self) -> None:
        self.history.recovery_events += 1
        if self.recovery_attempts_left > 0:
            self.recovery_attempts_left -= 1
        self._stuck_since = None
        self._waypoint_deadline = None


__all__ = ["NavigationStateMachine", "RouteHistory"]
