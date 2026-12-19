"""Tests for command model, validation, and timeout."""

from __future__ import annotations

import time

import pytest
from pydantic import ValidationError

from app.config.loader import load_robot_config
from app.config.models import CalibrationConfig, CommandConfig, MotionLimits, RobotConfig
from app.core.commands import (
    CommandKind,
    CommandValidationError,
    CommandValidator,
    RobotCommand,
)
from app.safety.controller import DeterministicMotionController
from app.safety.models import LinearAngular


@pytest.fixture
def validator() -> CommandValidator:
    return CommandValidator(load_robot_config())


class TestVelocityValidation:
    def test_valid_forward(self, validator: CommandValidator) -> None:
        target = validator.validate_velocity(0.4, 0.0)
        assert target.linear_mps == 0.4

    def test_forward_exceeds_limit(self, validator: CommandValidator) -> None:
        too_fast = validator.motion.max_forward_speed_mps + 1.0
        with pytest.raises(CommandValidationError, match="forward limit"):
            validator.validate_velocity(too_fast, 0.0)

    def test_reverse_exceeds_limit(self, validator: CommandValidator) -> None:
        too_fast = validator.motion.max_reverse_speed_mps + 1.0
        with pytest.raises(CommandValidationError, match="reverse limit"):
            validator.validate_velocity(-too_fast, 0.0)

    def test_yaw_exceeds_limit(self, validator: CommandValidator) -> None:
        too_fast = validator.max_angular_rps() + 0.5
        with pytest.raises(CommandValidationError, match="yaw limit"):
            validator.validate_velocity(0.0, too_fast)

    def test_non_finite_rejected(self, validator: CommandValidator) -> None:
        with pytest.raises(CommandValidationError, match="non-finite"):
            validator.validate_velocity(float("nan"), 0.0)


class TestMoveDirectionResolution:
    """Named moves use configuration and numeric moves retain strict limits.

    These tests validate intent only; physical reverse and turns are UNVERIFIED.
    """

    def test_forward_uses_the_configured_speed(self, validator: CommandValidator) -> None:
        target = validator.resolve_move_target({"direction": "forward"})
        assert target.linear_mps == pytest.approx(validator.commands.move_speed_mps)
        assert target.angular_rps == 0.0

    def test_a_numeric_request_is_untouched(self, validator: CommandValidator) -> None:
        target = validator.resolve_move_target({"linear_mps": 0.25, "angular_rps": 0.1})
        assert (target.linear_mps, target.angular_rps) == (0.25, 0.1)

    def test_zero_is_still_validated_as_a_number(self, validator: CommandValidator) -> None:
        assert validator.resolve_move_target({"linear_mps": 0.0}).linear_mps == 0.0

    def test_backward_is_bounded_by_the_reverse_ceiling(
        self, validator: CommandValidator
    ) -> None:
        target = validator.resolve_move_target({"direction": "backward"})
        assert target.linear_mps == pytest.approx(-min(
            validator.commands.move_speed_mps, validator.motion.max_reverse_speed_mps,
        ))
        assert target.angular_rps == 0.0

    @pytest.mark.parametrize("speed", [0.25, 0.5, 1.0])
    def test_backward_bounds_named_speed_without_raising_the_reverse_ceiling(
        self, speed: float
    ) -> None:
        validator = CommandValidator(RobotConfig(commands=CommandConfig(move_speed_mps=speed)))
        target = validator.resolve_move_target({"direction": "backward"})
        assert target.linear_mps == pytest.approx(-min(speed, 0.5))
        assert target.angular_rps == 0.0
        assert validator.motion.max_reverse_speed_mps == 0.5

    def test_numeric_reverse_abuse_is_refused_even_with_a_named_direction(
        self, validator: CommandValidator
    ) -> None:
        with pytest.raises(CommandValidationError, match="reverse limit"):
            validator.resolve_move_target({
                "direction": "backward",
                "linear_mps": -validator.motion.max_reverse_speed_mps - 0.1,
            })

    @pytest.mark.parametrize("direction", ["left", "right"])
    def test_named_turn_uses_only_the_opposite_pair_in_a_forward_arc(
        self, validator: CommandValidator, direction: str
    ) -> None:
        target = validator.resolve_move_target({"direction": direction})
        track = validator.calibration.track_width_m
        speed = min(
            validator.commands.move_speed_mps,
            validator.motion.max_forward_speed_mps,
            validator.max_angular_rps() * track,
        )
        sign = 1 if direction == "left" else -1
        assert target.linear_mps == pytest.approx(speed / 2.0)
        assert target.angular_rps == pytest.approx(sign * speed / track)
        left = target.linear_mps - target.angular_rps * track / 2.0
        right = target.linear_mps + target.angular_rps * track / 2.0
        assert left == pytest.approx(0.0 if direction == "left" else speed)
        assert right == pytest.approx(speed if direction == "left" else 0.0)

    @pytest.mark.parametrize("direction", ["left", "right"])
    @pytest.mark.parametrize(
        ("move_speed", "forward_limit", "yaw_limit", "expected_speed"),
        [(0.2, 1.0, 180.0, 0.2), (1.0, 0.3, 180.0, 0.3), (1.0, 1.0, 90.0, None)],
    )
    def test_named_arcs_respect_each_speed_and_yaw_ceiling(
        self, direction: str, move_speed: float, forward_limit: float,
        yaw_limit: float, expected_speed: float | None,
    ) -> None:
        validator = CommandValidator(RobotConfig(
            commands=CommandConfig(move_speed_mps=move_speed),
            motion=MotionLimits(max_forward_speed_mps=forward_limit, max_yaw_deg_s=yaw_limit),
        ))
        target = validator.resolve_move_target({"direction": direction})
        if expected_speed is None:
            expected_speed = validator.max_angular_rps() * validator.calibration.track_width_m
        assert target.linear_mps == pytest.approx(expected_speed / 2.0)
        sign = 1 if direction == "left" else -1
        assert target.angular_rps == pytest.approx(
            sign * expected_speed / validator.calibration.track_width_m,
        )
        assert abs(target.angular_rps) <= validator.max_angular_rps() + 1e-9

    def test_named_forward_above_its_limit_is_still_refused(self) -> None:
        validator = CommandValidator(RobotConfig(commands=CommandConfig(move_speed_mps=1.1)))
        with pytest.raises(CommandValidationError, match="forward limit"):
            validator.resolve_move_target({"direction": "forward"})

    def test_an_unknown_direction_is_refused(self, validator: CommandValidator) -> None:
        with pytest.raises(CommandValidationError, match="move requires"):
            validator.resolve_move_target({"direction": "sideways"})

    def test_a_move_with_nothing_in_it_is_refused(self, validator: CommandValidator) -> None:
        with pytest.raises(CommandValidationError):
            validator.validate(RobotCommand(kind=CommandKind.MOVE, payload={}))

    def test_validate_accepts_a_direction_payload(self, validator: CommandValidator) -> None:
        cmd = validator.validate(RobotCommand(
            CommandKind.MOVE, {"direction": "forward"}))
        assert cmd.timeout_s == validator.commands.move_timeout_s


class TestForwardStartConfiguration:
    def test_model_defaults_are_opt_in(self) -> None:
        motion = MotionLimits()
        assert motion.forward_start_enabled is False
        assert motion.forward_start_right_duty == 60
        assert motion.forward_start_delay_s == 1.0
        assert CommandConfig().move_speed_mps == 1.0

    def test_local_yaml_enables_profile_without_changing_ceilings(self) -> None:
        config = load_robot_config()
        assert config.motion.forward_start_enabled is True
        assert config.motion.forward_start_right_duty == 100
        assert config.motion.forward_start_delay_s == 0.4
        assert config.motion.acceleration_duty_per_s == 200.0
        assert config.motion.start_kick_enabled is False
        assert config.motion.staggered_start_enabled is False
        assert config.motion.staggered_start_delay_s == 0.8
        assert config.motion.max_duty == 100
        assert config.motion.max_forward_speed_mps == 1.0
        assert config.motion.max_reverse_speed_mps == 0.5
        assert config.motion.max_yaw_deg_s == 180.0
        assert config.ultrasonic.front_clearance_cm == 30.0
        assert config.ultrasonic.rear_clearance_cm == 15.0
        assert config.esp32.heartbeat_timeout_s == 2.0
        assert config.commands.move_speed_mps == 1.0
        assert config.commands.move_duration_s == 3.0
        assert config.commands.move_timeout_s == 10.0
        # A straight-ahead drive is bounded by this, not by `move_duration_s`, and
        # it has to be shorter than the watchdog deadline it can never re-arm.
        assert config.commands.cruise_max_s == 8.0
        assert config.commands.cruise_max_s > config.commands.move_duration_s
        assert config.commands.cruise_max_s < config.commands.move_timeout_s

    def test_a_cruise_window_must_fit_inside_the_command_watchdog(self) -> None:
        """A cruise that outlives its own deadline ends in a latched E-stop."""
        with pytest.raises(ValidationError):
            CommandConfig(move_timeout_s=5.0, cruise_max_s=6.0)

    def test_configured_profile_saturates_with_the_hold_barely_started(self) -> None:
        """The hold must spend most of its time at full duty, not climbing to it.

        The operator's floor test (2026-11-03) was "it just beeps, cannot move":
        the car is heavy enough that the profile tuned for raised wheels never
        reached breaking torque inside the hold. So the requirement is not a
        duty number, it is a *time* number -- full duty has to arrive while most
        of the hold is still available to push with.
        """
        config = load_robot_config()
        controller = DeterministicMotionController(config.motion, CalibrationConfig())
        target = LinearAngular(linear_mps=config.commands.move_speed_mps)
        dt = 0.1
        frames = int(config.commands.move_duration_s / dt)

        saturated_at = None
        for i in range(1, frames + 1):
            cmd = controller.compute(target, dt)
            if saturated_at is None and cmd.left_duty == config.motion.max_duty \
                    and cmd.right_duty == config.motion.max_duty:
                saturated_at = i
        assert saturated_at is not None, "hold never reached full duty at all"
        assert saturated_at <= frames // 2, (
            f"full duty only arrived at frame {saturated_at} of {frames}; a loaded "
            "chassis spends the rest of the hold stalled"
        )

    def test_configured_profile_does_not_starve_the_left_pair(self) -> None:
        """LEFT must not sit at zero while RIGHT crawls up.

        The RIGHT-first lead was confirmed with the wheels in the air. Under
        load that lead is the reason one side turns late and the car pulls
        sideways instead of going straight.
        """
        config = load_robot_config()
        controller = DeterministicMotionController(config.motion, CalibrationConfig())
        target = LinearAngular(linear_mps=config.commands.move_speed_mps)
        cmd = controller.compute(target, dt=0.1)
        assert cmd.right_duty > 0
        # The lead holds LEFT at coast for forward_start_delay_s; that delay is
        # the bench-proven stiction-break pulse, not a second of starvation.
        assert config.motion.forward_start_delay_s <= 0.5
        assert cmd.left_duty == 0

    @pytest.mark.parametrize("duty", [0, -1, 101, 60.5, float("nan"), float("inf")])
    def test_invalid_right_duty_is_rejected(self, duty: float) -> None:
        with pytest.raises(ValidationError, match="forward_start_right_duty"):
            MotionLimits(forward_start_right_duty=duty)

    @pytest.mark.parametrize(
        "delay", [0.0, -0.1, float("nan"), float("inf"), float("-inf")],
    )
    def test_invalid_delay_is_rejected(self, delay: float) -> None:
        with pytest.raises(ValidationError, match="forward_start_delay_s"):
            MotionLimits(forward_start_delay_s=delay)

    @pytest.mark.parametrize("enabled", [False, True])
    def test_right_duty_cannot_exceed_max_duty_even_when_disabled(self, enabled: bool) -> None:
        with pytest.raises(ValidationError, match="forward_start_right_duty.*max_duty"):
            MotionLimits(
                max_duty=60, start_kick_duty=60,
                forward_start_enabled=enabled, forward_start_right_duty=61,
            )

    def test_right_duty_may_equal_max_duty(self) -> None:
        motion = MotionLimits(max_duty=60, forward_start_right_duty=60)
        assert motion.forward_start_right_duty == motion.max_duty


class TestForwardSideValidation:
    def test_defaults_fit_a_single_side_within_the_yaw_limit(
        self, validator: CommandValidator
    ) -> None:
        side, speed = validator.resolve_forward_side({"side": " LEFT "})
        assert side == "left"
        assert speed == pytest.approx(min(
            validator.commands.move_speed_mps,
            validator.motion.max_forward_speed_mps,
            validator.max_angular_rps() * validator.calibration.track_width_m,
        ))

    def test_disabling_one_side_resolves_to_zero(self, validator: CommandValidator) -> None:
        assert validator.resolve_forward_side({"side": "right", "enabled": False}) == (
            "right", 0.0)

    @pytest.mark.parametrize("side", ["", "both", "forward", None])
    def test_unknown_side_is_refused(self, validator: CommandValidator, side) -> None:
        with pytest.raises(CommandValidationError, match="side left\\|right"):
            validator.resolve_forward_side({"side": side})

    @pytest.mark.parametrize("enabled", ["true", "false", 1, None])
    def test_enabled_must_be_boolean(self, validator: CommandValidator, enabled) -> None:
        with pytest.raises(CommandValidationError, match="boolean"):
            validator.resolve_forward_side({"side": "left", "enabled": enabled})

    @pytest.mark.parametrize("speed", [float("nan"), float("inf"), -0.1, True, None, {}])
    def test_invalid_speed_is_refused(self, validator: CommandValidator, speed) -> None:
        with pytest.raises(CommandValidationError):
            validator.resolve_forward_side({"side": "left", "speed_mps": speed})

    def test_forward_speed_limit_is_not_bypassed(self, validator: CommandValidator) -> None:
        with pytest.raises(CommandValidationError, match="forward limit"):
            validator.resolve_forward_side({
                "side": "left", "speed_mps": validator.motion.max_forward_speed_mps + 1.0,
            })

    def test_constructor_and_timeout(self, validator: CommandValidator) -> None:
        cmd = validator.validate(RobotCommand.forward_side("right", speed_mps=0.3))
        assert cmd.kind is CommandKind.FORWARD_SIDE
        assert cmd.payload == {"side": "right", "enabled": True, "speed_mps": 0.3}
        assert cmd.timeout_s == validator.commands.move_timeout_s


class TestTimeoutResolution:

    def test_move_uses_move_timeout(self, validator: CommandValidator) -> None:
        cmd = validator.validate(RobotCommand.move(0.2))
        assert cmd.timeout_s == validator.commands.move_timeout_s

    def test_estop_uses_estop_timeout(self, validator: CommandValidator) -> None:
        cmd = validator.validate(RobotCommand.estop())
        assert cmd.timeout_s == validator.commands.estop_ack_timeout_s

    def test_explicit_timeout_wins(self, validator: CommandValidator) -> None:
        cmd = validator.validate(RobotCommand.move(0.2, timeout_s=3.0))
        assert cmd.timeout_s == 3.0

    def test_default_timeout_fallback(self, validator: CommandValidator) -> None:
        cmd = validator.validate(RobotCommand.query())
        assert cmd.timeout_s == validator.commands.default_timeout_s


class TestCommandExpiry:
    def test_is_expired_past_deadline(self) -> None:
        cmd = RobotCommand.move(timeout_s=1.0, issued_at=time.time() - 5.0)
        assert cmd.is_expired()

    def test_not_expired_with_active_window(self) -> None:
        cmd = RobotCommand.move(timeout_s=30.0)
        assert not cmd.is_expired()

    def test_zero_timeout_never_expires(self) -> None:
        cmd = RobotCommand.query()  # timeout_s=0 before validation
        assert not cmd.is_expired()


class TestConvenienceConstructors:
    def test_move_payload(self) -> None:
        cmd = RobotCommand.move(linear_mps=0.3)
        assert cmd.kind is CommandKind.MOVE
        assert cmd.payload["linear_mps"] == 0.3

    def test_estop_payload(self) -> None:
        cmd = RobotCommand.estop(reason="wall")
        assert cmd.kind is CommandKind.ESTOP
        assert cmd.payload["reason"] == "wall"
