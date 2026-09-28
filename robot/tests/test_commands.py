"""Tests for command model, validation, and timeout."""

from __future__ import annotations

import time

import pytest

from app.config.loader import load_robot_config
from app.core.commands import (
    CommandKind,
    CommandValidationError,
    CommandValidator,
    RobotCommand,
)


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
