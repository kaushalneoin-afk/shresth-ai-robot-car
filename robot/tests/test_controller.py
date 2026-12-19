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
        c = _controller(limits=MotionLimits(
            max_duty=50, start_kick_duty=50, forward_start_right_duty=50,
        ))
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


def _stagger_controller(delay_s: float = 0.8) -> DeterministicMotionController:
    limits = MotionLimits(staggered_start_enabled=True, staggered_start_delay_s=delay_s)
    return DeterministicMotionController(limits, CalibrationConfig())


class TestStaggeredStart:
    """One pair breaks stiction, then the other joins it (see MotionLimits)."""

    def test_off_by_default_so_plain_ramps_are_unchanged(self) -> None:
        c = _controller()
        cmd = c.compute(LinearAngular(linear_mps=0.6), dt=0.1)
        assert (cmd.left_duty, cmd.right_duty) == (6, 6)
        assert not c.stagger_active

    def test_first_frame_drives_one_channel_and_coasts_the_other(self) -> None:
        c = _stagger_controller()
        cmd = c.compute(LinearAngular(linear_mps=0.6), dt=0.1)
        assert (cmd.left_duty, cmd.right_duty) == (6, 0)
        assert not cmd.brake  # a held-off channel coasts, it is never braked
        assert c.stagger_active

    def test_both_channels_end_at_the_same_duty(self) -> None:
        c = _stagger_controller()
        cmd = None
        for _ in range(30):
            cmd = c.compute(LinearAngular(linear_mps=0.6), dt=0.1)
        assert cmd is not None
        assert (cmd.left_duty, cmd.right_duty) == (60, 60)
        assert not c.stagger_active

    def test_reverse_starts_stagger_the_same_way(self) -> None:
        c = _stagger_controller()
        cmd = c.compute(LinearAngular(linear_mps=-0.6), dt=0.1)
        assert (cmd.left_duty, cmd.right_duty) == (-6, 0)

    def test_lead_channel_is_the_one_asking_for_more_duty(self) -> None:
        # v=0.8, w=-2.1053 -> left 100, right 60: the 60 waits.
        c = _stagger_controller()
        cmd = c.compute(LinearAngular(linear_mps=0.8, angular_rps=-2.1052631578947367), dt=0.1)
        assert (cmd.left_duty, cmd.right_duty) == (6, 0)
        # Mirror it and the other side leads.
        c = _stagger_controller()
        cmd = c.compute(LinearAngular(linear_mps=0.8, angular_rps=2.1052631578947367), dt=0.1)
        assert (cmd.left_duty, cmd.right_duty) == (0, 6)

    def test_a_single_channel_command_is_not_staggered(self) -> None:
        # v=0.3 with w=3.1579 puts the left wheel at exactly 0: only one bridge
        # is ever asked to move, so there is no simultaneous start to stage.
        c = _stagger_controller()
        cmd = c.compute(LinearAngular(linear_mps=0.3, angular_rps=3.1578947368421053), dt=0.1)
        assert cmd.left_duty == 0
        assert cmd.right_duty == 6
        assert not c.stagger_active

    def test_stagger_does_not_rearm_while_a_pair_is_already_turning(self) -> None:
        c = _stagger_controller(delay_s=0.2)
        cmd = None
        for _ in range(30):
            cmd = c.compute(LinearAngular(linear_mps=0.6), dt=0.1)
        assert (cmd.left_duty, cmd.right_duty) == (60, 60)
        # Both up to speed; a new equal-duty command must not freeze one again,
        # it just takes the ordinary ramp step.
        cmd = c.compute(LinearAngular(linear_mps=0.7), dt=0.1)
        assert (cmd.left_duty, cmd.right_duty) == (66, 66)
        assert not c.stagger_active

    def test_released_pair_kicks_even_at_or_above_the_floor(self) -> None:
        """A staged start is a stiction event whatever the requested duty asks.

        Bench 2026-10-29: three forward holds at duty 60 on both channels were
        accepted on every frame with zero vetoes and no chip reset, and only the
        LEADING pair turned. 60 is exactly `start_kick_threshold_duty`, so the
        pair released from the hold-off got a bare 6-per-frame ramp against a
        rail the leader was already loading and never broke free -- while the
        older 100/20 run, whose 20-requested pair was below the floor and so
        kicked, had both pairs turning.
        """
        limits = MotionLimits(
            staggered_start_enabled=True,
            staggered_start_delay_s=0.2,
            start_kick_duty=100,
            start_kick_duration_s=0.3,
        )
        c = DeterministicMotionController(limits, CalibrationConfig())
        # Frames 1-2: only the leader ramps; the held channel coasts at 0.
        for _ in range(2):
            cmd = c.compute(LinearAngular(linear_mps=0.6), dt=0.1)
        assert (cmd.left_duty, cmd.right_duty) == (12, 0)
        # Frame 3: the hold-off expires and the released pair takes the kick.
        cmd = c.compute(LinearAngular(linear_mps=0.6), dt=0.1)
        assert cmd.right_duty == 100
        assert c.kick_active
        # The kick is bounded in time and settles back to the requested duty.
        for _ in range(30):
            cmd = c.compute(LinearAngular(linear_mps=0.6), dt=0.1)
        assert (cmd.left_duty, cmd.right_duty) == (60, 60)
        assert not c.kick_active

    def test_released_pair_does_not_kick_when_kicks_are_disabled(self) -> None:
        c = DeterministicMotionController(
            MotionLimits(
                staggered_start_enabled=True,
                staggered_start_delay_s=0.2,
                start_kick_enabled=False,
            ),
            CalibrationConfig(),
        )
        duties = []
        for _ in range(4):
            cmd = c.compute(LinearAngular(linear_mps=0.6), dt=0.1)
            duties.append((cmd.left_duty, cmd.right_duty))
        assert duties[-1] == (24, 12)
        assert all(abs(d) <= 60 for pair in duties for d in pair)
        assert not c.kick_active

    def test_reset_clears_the_pending_release_kick(self) -> None:
        c = DeterministicMotionController(
            MotionLimits(
                staggered_start_enabled=True,
                staggered_start_delay_s=0.1,
                start_kick_duty=100,
            ),
            CalibrationConfig(),
        )
        c.compute(LinearAngular(linear_mps=0.6), dt=0.1)
        c.reset()
        assert c.last_duties == (0, 0)
        assert not c.kick_active

    def test_stop_and_restart_staggers_again(self) -> None:
        c = _stagger_controller(delay_s=0.2)
        for _ in range(30):
            c.compute(LinearAngular(linear_mps=0.6), dt=0.1)
        c.compute(LinearAngular(), dt=0.1)  # commanded stop -> both at 0
        cmd = c.compute(LinearAngular(linear_mps=0.6), dt=0.1)
        assert (cmd.left_duty, cmd.right_duty) == (6, 0)

    def test_reset_clears_the_holdoff(self) -> None:
        c = _stagger_controller()
        c.compute(LinearAngular(linear_mps=0.6), dt=0.1)
        assert c.stagger_active
        c.reset()
        assert not c.stagger_active
        assert c.last_duties == (0, 0)

    def test_a_zero_target_clears_an_in_flight_holdoff(self) -> None:
        c = _stagger_controller(delay_s=5.0)
        c.compute(LinearAngular(linear_mps=0.6), dt=0.1)
        assert c.stagger_active
        cmd = c.compute(LinearAngular(linear_mps=0.3, angular_rps=3.1578947368421053), dt=0.1)
        assert not c.stagger_active
        assert cmd.left_duty == 0


class TestConfirmedForwardStart:
    @staticmethod
    def _controller(delay_s: float = 0.3) -> DeterministicMotionController:
        limits = MotionLimits(
            forward_start_enabled=True,
            forward_start_right_duty=60,
            forward_start_delay_s=delay_s,
            start_kick_enabled=False,
            staggered_start_enabled=False,
        )
        return DeterministicMotionController(limits, CalibrationConfig())

    def test_right_leads_and_left_coasts(self) -> None:
        controller = self._controller()
        command = controller.compute(LinearAngular(linear_mps=1.0), dt=0.1)
        assert (command.left_duty, command.right_duty) == (0, 6)
        assert controller.forward_start_active
        assert not controller.stagger_active

    def test_both_channels_reach_requested_duty_after_delay(self) -> None:
        controller = self._controller()
        command = None
        for _ in range(30):
            command = controller.compute(LinearAngular(linear_mps=1.0), dt=0.1)
        assert command is not None
        assert (command.left_duty, command.right_duty) == (100, 100)
        assert not controller.forward_start_active

    def test_lower_forward_target_is_not_promoted_to_profile_duty(self) -> None:
        controller = self._controller()
        command = controller.compute(LinearAngular(linear_mps=0.5), dt=0.1)
        assert (command.left_duty, command.right_duty) == (6, 6)
        assert not controller.forward_start_active
        assert not controller.stagger_active

    def test_turn_does_not_use_straight_forward_profile(self) -> None:
        controller = self._controller()
        command = controller.compute(
            LinearAngular(linear_mps=0.5, angular_rps=1.0), dt=0.1,
        )
        assert not controller.forward_start_active
        assert (command.left_duty, command.right_duty) == (6, 6)

    def test_stop_and_reset_clear_profile(self) -> None:
        controller = self._controller(delay_s=5.0)
        controller.compute(LinearAngular(linear_mps=1.0), dt=0.1)
        assert controller.forward_start_active
        assert controller.compute(LinearAngular(), dt=0.1).brake
        assert not controller.forward_start_active
        controller.compute(LinearAngular(linear_mps=1.0), dt=0.1)
        controller.reset()
        assert not controller.forward_start_active
        assert controller.last_duties == (0, 0)
