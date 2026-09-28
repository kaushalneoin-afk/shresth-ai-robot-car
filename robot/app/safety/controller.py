"""Deterministic motion controller.

Converts a `LinearAngular` velocity target into a `MotorCommand` (duties) with
absolutely no device I/O. The rules are pure and fully deterministic:

  - channel duty <- (wheel-speed / calibr.slope) clamped to +/-max_duty
  - wheel-speed <- linear_wheel_speed +- angular*wheelbase/2 (differential drive)
  - per-cycle acceleration ramp limits duty deltas (limits.acceleration_duty_per_s)
  - deadzone zeroes tiny targets (limits.deadzone_duty)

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

    def _ramp(self, desired_left: int, desired_right: int, dt: float) -> tuple[int, int]:
        if dt <= 0:
            return desired_left, desired_right
        step = self.limits.acceleration_duty_per_s * dt
        left = _step_towards(self._left, desired_left, step)
        right = _step_towards(self._right, desired_right, step)
        return left, right

    # -- public ----------------------------------------------------------- #

    def compute(self, target: LinearAngular, dt: float = 0.1) -> MotorCommand:
        max_duty = self.limits.max_duty
        left_t, right_t = self._target_duties(target)
        left_d = self._apply_deadzone_margin(left_t, self.limits.deadzone_duty)
        right_d = self._apply_deadzone_margin(right_t, self.limits.deadzone_duty)
        left_d = int(max(-max_duty, min(max_duty, left_d)))
        right_d = int(max(-max_duty, min(max_duty, right_d)))
        left_r, right_r = self._ramp(left_d, right_d, dt)
        self._left, self._right = left_r, right_r
        brake = left_r == 0 and right_r == 0
        return MotorCommand(left_duty=left_r, right_duty=right_r, brake=brake, source="controller")

    def reset(self) -> None:
        self._left = 0
        self._right = 0

    @property
    def last_duties(self) -> tuple[int, int]:
        return self._left, self._right


def _step_towards(current: int, desired: int, max_step: float) -> int:
    delta = desired - current
    if abs(delta) <= max_step or max_step <= 0:
        return desired
    return current + int(math.copysign(max_step, delta))
