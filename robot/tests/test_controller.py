"""Tests for the deterministic motion controller (duties, ramps, clamps)."""

from __future__ import annotations

import pytest

from app.config.models import CalibrationConfig, MotionLimits
from app.safety.controller import DeterministicMotionController
from app.safety.models import LinearAngular


def _controller(
    limits: MotionLimits | None = None,
    calibration: CalibrationConfig | None = None,
) -> DeterministicMotionController:
    return DeterministicMotionController(
        limits or MotionLimits(),
        calibration or CalibrationConfig(),
    )


class TestTargetDuties:
    def test_forward_symmetric(self) -> None:
        # v=0.5, w=0 -> both wheels eq: 0.5 / 0.01 + 0 = 50 duty.
        c = _controller()
        left, right = c._target_duties(LinearAngular(linear_mps=0.5))
        assert left == pytest.approx(50.0)
        assert right == pytest.approx(50.0)

    def test_turn_pure_rotation(self) -> None:
        # w=+1 (CCW): left slower, right faster.
        c = _controller()
        left, right = c._target_duties(LinearAngular(angular_rps=1.0))
        assert left == pytest.approx(-0.095 / 0.01)
        assert right == pytest.approx(0.095 / 0.01)

    def test_zero_slope_rejected(self) -> None:
        c = _controller(calibration=CalibrationConfig(duty_to_speed_slope_mps=0.0))
        with pytest.raises(ValueError, match="slope"):
            c._target_duties(LinearAngular(linear_mps=0.5))


class TestCompute:
    def test_deadzone_zeroes_tiny_target(self) -> None:
        c = _controller()
        cmd = c.compute(LinearAngular(linear_mps=0.01), dt=1.0)
        assert cmd.left_duty == 0
        assert cmd.right_duty == 0
        assert cmd.brake is True

    def test_clamps_to_max_duty(self) -> None:
        c = _controller(limits=MotionLimits(max_duty=50))
        cmd = c.compute(LinearAngular(linear_mps=5.0), dt=1.0)
        assert abs(cmd.left_duty) <= 50
        assert abs(cmd.right_duty) <= 50
        assert cmd.left_duty == cmd.right_duty == 50

    def test_ramp_limits_delta_per_cycle(self) -> None:
        # max duty step per 0.1s cycle = 60*0.1 = 6 duty.
        c = _controller()
        first = c.compute(LinearAngular(linear_mps=1.0), dt=0.1)
        assert first.left_duty == 6
        second = c.compute(LinearAngular(linear_mps=1.0), dt=0.1)
        assert second.left_duty == 12

    def test_source_is_controller(self) -> None:
        cmd = _controller().compute(LinearAngular(linear_mps=0.4), dt=1.0)
        assert cmd.source == "controller"

    def test_reset_returns_to_zero(self) -> None:
        c = _controller()
        c.compute(LinearAngular(linear_mps=0.6), dt=1.0)
        c.reset()
        assert c.last_duties == (0, 0)
