"""Command model, validation, and timeout.

Every high-level instruction the robot accepts is a `RobotCommand`. Validation
clamps/refuses motion that exceeds the configured motion limits (never trusts
an AI or UI number), and a timeout bounds how long a command may be live
before the watchdog must E-stop. See app/core/watchdog.py.
"""

from __future__ import annotations

import math
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from app.config.models import RobotConfig
from app.safety.models import GateDecision, LinearAngular


class CommandKind(str, Enum):
    MOVE = "move"
    STOP = "stop"
    ESTOP = "estop"
    MISSION = "mission"
    QUERY = "query"


@dataclass(frozen=True)
class RobotCommand:
    """An immutable, validated command issued by any caller."""

    kind: CommandKind
    payload: dict[str, Any] = field(default_factory=dict)
    command_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    issued_at: float = field(default_factory=time.time)
    timeout_s: float = 0.0  # 0 -> resolved from config at validation time

    def deadline(self) -> float:
        return self.issued_at + self.timeout_s

    def is_expired(self, now: float | None = None) -> bool:
        if self.timeout_s <= 0:
            return False
        return (now if now is not None else time.time()) >= self.deadline()

    # -- convenience constructors ----------------------------------------- #

    @classmethod
    def move(cls, linear_mps: float = 0.0, angular_rps: float = 0.0, **kwargs) -> RobotCommand:
        return cls(
            CommandKind.MOVE,
            {"linear_mps": linear_mps, "angular_rps": angular_rps},
            **kwargs,
        )

    @classmethod
    def stop(cls, **kwargs) -> RobotCommand:
        return cls(CommandKind.STOP, {}, **kwargs)

    @classmethod
    def estop(cls, reason: str = "user request", **kwargs) -> RobotCommand:
        return cls(CommandKind.ESTOP, {"reason": reason}, **kwargs)

    @classmethod
    def mission(cls, text: str, **kwargs) -> RobotCommand:
        return cls(CommandKind.MISSION, {"text": text}, **kwargs)

    @classmethod
    def query(cls, **kwargs) -> RobotCommand:
        return cls(CommandKind.QUERY, {}, **kwargs)


class CommandValidationError(ValueError):
    """A command was refused before it reached the safety stack."""


@dataclass
class CommandResult:
    """Outcome of dispatching a command through the runtime."""

    command: RobotCommand
    ok: bool
    detail: str = ""
    decision: GateDecision | None = None
    plan: dict | None = None
    # True when the refusal was "this robot has no drive system", not "that
    # request was invalid". The voice path speaks the motion refusal out loud for
    # this outcome instead of handing the turn to the language model, which is
    # the one path that could otherwise promise movement it cannot perform.
    motion_refused: bool = False


class CommandValidator:
    """Pure validation of commands against robot limits. No I/O."""

    def __init__(self, config: RobotConfig) -> None:
        self.motion = config.motion
        self.commands = config.commands

    # -- motion ----------------------------------------------------------- #

    def max_angular_rps(self) -> float:
        """max_yaw_deg_s -> rad/s."""
        return math.radians(self.motion.max_yaw_deg_s)

    def validate_velocity(self, linear_mps: float, angular_rps: float) -> LinearAngular:
        """Return the (safe) velocity, raising CommandValidationError on abuse."""
        if not math.isfinite(linear_mps) or not math.isfinite(angular_rps):
            raise CommandValidationError(f"non-finite velocity: {linear_mps}, {angular_rps}")
        if linear_mps > self.motion.max_forward_speed_mps + 1e-9:
            raise CommandValidationError(
                f"linear {linear_mps:.3f} m/s exceeds forward limit "
                f"{self.motion.max_forward_speed_mps} m/s"
            )
        if linear_mps < -self.motion.max_reverse_speed_mps - 1e-9:
            raise CommandValidationError(
                f"linear {linear_mps:.3f} m/s exceeds reverse limit "
                f"{self.motion.max_reverse_speed_mps} m/s"
            )
        if abs(angular_rps) > self.max_angular_rps() + 1e-9:
            raise CommandValidationError(
                f"angular {angular_rps:.3f} rad/s exceeds yaw limit "
                f"{self.max_angular_rps():.3f} rad/s"
            )
        return LinearAngular(linear_mps=linear_mps, angular_rps=angular_rps)

    # -- generic ---------------------------------------------------------- #

    def resolve_timeout(self, command: RobotCommand) -> float:
        """`timeout_s=0` gets the kind-appropriate default from config."""
        if command.timeout_s > 0:
            return command.timeout_s
        if command.kind is CommandKind.MOVE:
            return self.commands.move_timeout_s
        if command.kind is CommandKind.ESTOP:
            return self.commands.estop_ack_timeout_s
        return self.commands.default_timeout_s

    def validate(self, command: RobotCommand) -> RobotCommand:
        """Validate the command, filling in its resolved timeout."""
        if command.kind not in CommandKind:
            raise CommandValidationError(f"unknown command kind: {command.kind!r}")
        if command.kind is CommandKind.MOVE:
            linear = command.payload.get("linear_mps", 0.0)
            angular = command.payload.get("angular_rps", 0.0)
            self.validate_velocity(float(linear), float(angular))
        return RobotCommand(
            kind=command.kind,
            payload=dict(command.payload),
            command_id=command.command_id,
            issued_at=command.issued_at,
            timeout_s=self.resolve_timeout(command),
        )


__all__ = [
    "CommandKind",
    "CommandResult",
    "CommandValidationError",
    "CommandValidator",
    "RobotCommand",
]
