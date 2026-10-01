"""Deterministic motion controller.

Converts a `LinearAngular` velocity target into a `MotorCommand` (duties) with
absolutely no device I/O. The rules are pure and fully deterministic:

  - channel duty <- (wheel-speed / calibr.slope) clamped to +/-max_duty
  - wheel-speed <- linear_wheel_speed +- angular*wheelbase/2 (differential drive)
  - per-cycle acceleration ramp limits duty deltas (limits.acceleration_duty_per_s)
  - deadzone zeroes tiny targets (limits.deadzone_duty)
  - a bounded start kick breaks motor stiction on a stopped -> moving edge
    (limits.start_kick_*), then settles back to the requested duty

Everything below inherits calibration constants from config; nothing is
hardcoded. The controller does not know about ESP32, GPIO, or serial.
"""

from __future__ import annotations

import math

from app.config.models import CalibrationConfig, MotionLimits
from app.safety.models import LinearAngular, MotorCommand


class DeterministicMotionController:
    def __init__(self, limits: MotionLimits, calibration: CalibrationConfig) -> None:
        self.limits = limits
        self.calibration = calibration
        self._left = 0
        self._right = 0
        # Remaining start-kick time per channel (seconds). Counted down by dt so
        # the behaviour is deterministic and independent of the wall clock.
        self._kick_left = 0.0
        self._kick_right = 0.0

    # -- pure helpers ------------------------------------------------------ #

    def _target_duties(self, target: LinearAngular) -> tuple[float, float]:
        v = target.linear_mps
        w = target.angular_rps
        track_half = self.calibration.track_width_m / 2.0
        # Differential drive: left faster when turning counter-clockwise (+w).
        left_mps = v - w * track_half
        right_mps = v + w * track_half
        slope = self.calibration.duty_to_speed_slope_mps
        if slope <= 0:
            raise ValueError("duty_to_speed_slope_mps must be > 0")
        left = left_mps / slope + self.calibration.duty_to_speed_offset_mps
        right = right_mps / slope + self.calibration.duty_to_speed_offset_mps
        return left, right

    @staticmethod
    def _apply_deadzone_margin(value: float, deadzone: int) -> int:
        if abs(value) < deadzone:
            return 0
        return int(round(value))

    # -- start kick --------------------------------------------------------- #

    def _kick_should_engage(self, current: int, desired: int) -> bool:
        """Should a start kick engage for one channel right now?

        Engages only on a stopped -> moving transition, or on a direction
        reversal (which must break stiction again), and only when the requested
        duty is below the measured stiction floor. Never while stopping, never
        while the wheel is already being driven, and never when the request
        already clears the floor on its own.
        """
        limits = self.limits
        if not limits.start_kick_enabled or limits.start_kick_duty <= 0:
            return False
        if desired == 0:
            return False
        if abs(desired) >= limits.start_kick_threshold_duty:
            return False
        if current == 0:
            return True
        return current * desired < 0

    def _resolve_channel(
        self, current: int, desired: int, remaining: float, dt: float
    ) -> tuple[int, float]:
        """Resolve one channel's emitted duty and its remaining kick time.

        While kicking, the emitted duty is the KICK duty (never the requested
        duty) so the wheel physically breaks free. When the kick expires the
        channel is ramped back toward `desired` by the normal acceleration
        limit, so a kick can never become a permanent duty override.
        """
        limits = self.limits
        if desired == 0:
            # Stopping (or staying stopped): never kick, and clear any kick.
            return 0, 0.0
        if remaining <= 0 and self._kick_should_engage(current, desired):
            remaining = limits.start_kick_duration_s
        if remaining > 0:
            # Defensive clamp: a kick must never exceed max_duty even if the
            # config was constructed before that invariant existed.
            kick = min(limits.start_kick_duty, limits.max_duty)
            emitted = kick if desired > 0 else -kick
            return emitted, max(0.0, remaining - dt)
        # No kick: settle toward the requested duty at the normal ramp rate.
        if dt > 0:
            step = limits.acceleration_duty_per_s * dt
            return _step_towards(current, desired, step), 0.0
        return desired, 0.0

    # -- public ----------------------------------------------------------- #

    def compute(self, target: LinearAngular, dt: float = 0.1) -> MotorCommand:
        max_duty = self.limits.max_duty
        left_t, right_t = self._target_duties(target)
        left_d = self._apply_deadzone_margin(left_t, self.limits.deadzone_duty)
        right_d = self._apply_deadzone_margin(right_t, self.limits.deadzone_duty)
        left_d = int(max(-max_duty, min(max_duty, left_d)))
        right_d = int(max(-max_duty, min(max_duty, right_d)))

        left_r, self._kick_left = self._resolve_channel(
            self._left, left_d, self._kick_left, dt
        )
        right_r, self._kick_right = self._resolve_channel(
            self._right, right_d, self._kick_right, dt
        )
        self._left, self._right = left_r, right_r
        brake = left_r == 0 and right_r == 0
        return MotorCommand(
            left_duty=left_r, right_duty=right_r, brake=brake, source="controller"
        )

    def reset(self) -> None:
        self._left = 0
        self._right = 0
        self._kick_left = 0.0
        self._kick_right = 0.0

    @property
    def last_duties(self) -> tuple[int, int]:
        return self._left, self._right

    @property
    def kick_active(self) -> bool:
        """True while either channel is mid-kick (diagnostics + tests)."""
        return self._kick_left > 0 or self._kick_right > 0


def _step_towards(current: int, desired: int, max_step: float) -> int:
    delta = desired - current
    if abs(delta) <= max_step or max_step <= 0:
        return desired
    return current + int(math.copysign(max_step, delta))
