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
        # start_kick_duty is capped to max_duty so the kick can never be the
        # thing that violates the clamp.
        c = _controller(limits=MotionLimits(max_duty=50, start_kick_duty=50))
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


def _kick_controller(**overrides: object) -> DeterministicMotionController:
    limits = MotionLimits(
        start_kick_duty=60,
        start_kick_duration_s=0.2,
        start_kick_threshold_duty=60,
        **overrides,  # type: ignore[arg-type]
    )
    return DeterministicMotionController(limits, CalibrationConfig())


class TestStartKick:
    """Bounded stiction compensation: kick on a start edge, then settle."""

    def test_kicks_on_stopped_to_low_forward(self) -> None:
        # 0.1 m/s -> 10 duty, well under the 60 duty stiction floor.
        c = _kick_controller()
        cmd = c.compute(LinearAngular(linear_mps=0.1), dt=0.1)
        assert (cmd.left_duty, cmd.right_duty) == (60, 60)
        assert c.kick_active

    def test_kicks_on_stopped_to_low_reverse(self) -> None:
        c = _kick_controller()
        cmd = c.compute(LinearAngular(linear_mps=-0.1), dt=0.1)
        assert (cmd.left_duty, cmd.right_duty) == (-60, -60)

    def test_kicks_each_side_of_a_low_differential(self) -> None:
        # w=+1.0 rad/s -> left -9.5 duty, right +9.5 duty; both below the floor.
        c = _kick_controller()
        cmd = c.compute(LinearAngular(angular_rps=1.0), dt=0.1)
        assert (cmd.left_duty, cmd.right_duty) == (-60, 60)

    def test_settles_to_requested_duty_after_kick_expires(self) -> None:
        c = _kick_controller()
        c.compute(LinearAngular(linear_mps=0.1), dt=0.1)  # kicks for 0.1 of 0.2 s
        c.compute(LinearAngular(linear_mps=0.1), dt=0.1)  # kick expires here
        # Now ramp back down at 60 duty/s * 0.1 s = 6 per cycle: 60 -> 54.
        settled = c.compute(LinearAngular(linear_mps=0.1), dt=0.1)
        assert (settled.left_duty, settled.right_duty) == (54, 54)
        assert not c.kick_active
        # And it keeps converging on the real request (10), never stuck at 60.
        for _ in range(20):
            cmd = c.compute(LinearAngular(linear_mps=0.1), dt=0.1)
        assert cmd.left_duty == cmd.right_duty == 10

    def test_kick_duration_is_bounded(self) -> None:
        c = _kick_controller()
        target = LinearAngular(linear_mps=0.1)
        c.compute(target, dt=0.1)
        assert c.kick_active
        c.compute(target, dt=0.1)
        assert not c.kick_active
        # Long after the kick, the duty is the requested duty, not the kick duty.
        for _ in range(50):
            cmd = c.compute(target, dt=0.1)
        assert cmd.left_duty == 10

    def test_does_not_repeat_kick_while_already_running(self) -> None:
        c = _kick_controller()
        target = LinearAngular(linear_mps=0.1)
        c.compute(target, dt=0.1)
        c.compute(target, dt=0.1)
        assert not c.kick_active
        before = c.last_duties
        for _ in range(10):
            cmd = c.compute(target, dt=0.1)
        assert cmd.left_duty < before[0]  # still ramping down, never re-kicked
        assert cmd.left_duty == 10

    def test_no_kick_while_stopping(self) -> None:
        c = _kick_controller()
        c.compute(LinearAngular(linear_mps=0.1), dt=0.1)
        cmd = c.compute(LinearAngular(linear_mps=0.0), dt=0.1)
        assert cmd.brake is True
        assert (cmd.left_duty, cmd.right_duty) == (0, 0)
        assert not c.kick_active

    def test_stop_clears_kick_state(self) -> None:
        c = _kick_controller()
        c.compute(LinearAngular(linear_mps=0.1), dt=0.1)
        assert c.kick_active
        c.compute(LinearAngular(linear_mps=0.0), dt=0.1)  # brake
        assert not c.kick_active

    def test_reset_clears_kick_state(self) -> None:
        c = _kick_controller()
        c.compute(LinearAngular(linear_mps=0.1), dt=0.1)
        c.reset()
        assert not c.kick_active
        assert c.last_duties == (0, 0)

    def test_direction_change_restarts_kick(self) -> None:
        c = _kick_controller()
        c.compute(LinearAngular(linear_mps=0.1), dt=0.1)
        c.compute(LinearAngular(linear_mps=0.1), dt=0.1)  # kick expired, duty 54
        assert not c.kick_active
        # Reversing direction must break stiction again.
        cmd = c.compute(LinearAngular(linear_mps=-0.1), dt=0.1)
        assert (cmd.left_duty, cmd.right_duty) == (-60, -60)
        assert c.kick_active

    def test_no_kick_when_request_already_clears_the_floor(self) -> None:
        # 0.6 m/s -> 60 duty == threshold, already spins on its own.
        c = _kick_controller()
        cmd = c.compute(LinearAngular(linear_mps=0.6), dt=0.1)
        assert (cmd.left_duty, cmd.right_duty) == (6, 6)  # plain ramp step
        assert not c.kick_active

    def test_kick_never_exceeds_max_duty(self) -> None:
        c = DeterministicMotionController(
            MotionLimits(max_duty=70, start_kick_duty=60), CalibrationConfig()
        )
        cmd = c.compute(LinearAngular(linear_mps=0.1), dt=0.1)
        assert abs(cmd.left_duty) <= 70

    def test_disabling_the_kick_restores_plain_ramp(self) -> None:
        c = _kick_controller(start_kick_enabled=False)
        cmd = c.compute(LinearAngular(linear_mps=0.1), dt=0.1)
        assert (cmd.left_duty, cmd.right_duty) == (6, 6)
        assert not c.kick_active
