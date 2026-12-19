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
    FORWARD_SIDE = "forward-side"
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
    def forward_side(
        cls, side: str, enabled: bool = True, speed_mps: float | None = None, **kwargs
    ) -> RobotCommand:
        payload: dict[str, Any] = {"side": side, "enabled": enabled}
        if speed_mps is not None:
            payload["speed_mps"] = speed_mps
        return cls(CommandKind.FORWARD_SIDE, payload, **kwargs)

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
        self.calibration = config.calibration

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

    def resolve_move_target(self, payload: dict) -> LinearAngular:
        """The velocity a MOVE asks for, from a number or from a spoken word.

        Numeric requests keep their exact values and are refused over limits.
        Named forward uses the configured speed, backward is bounded by the
        reverse ceiling, and left/right are yaw-limited forward arcs. Every
        resolved target still passes through `validate_velocity`.
        """
        if "linear_mps" in payload or "angular_rps" in payload:
            return self.validate_velocity(
                float(payload.get("linear_mps", 0.0)),
                float(payload.get("angular_rps", 0.0)),
            )
        direction = str(payload.get("direction", "")).strip().lower()
        if direction == "forward":
            return self.validate_velocity(self.commands.move_speed_mps, 0.0)
        if direction == "backward":
            speed = min(self.commands.move_speed_mps, self.motion.max_reverse_speed_mps)
            return self.validate_velocity(-speed, 0.0)
        if direction in ("left", "right"):
            speed = min(
                self.commands.move_speed_mps,
                self.motion.max_forward_speed_mps,
                self.max_angular_rps() * self.calibration.track_width_m,
            )
            # Left uses the RIGHT pair; right uses the LEFT pair (forward arcs).
            angular = speed / self.calibration.track_width_m
            if direction == "right":
                angular = -angular
            return self.validate_velocity(speed / 2.0, angular)
        raise CommandValidationError(
            "move requires 'linear_mps'/'angular_rps' or a 'direction' of "
            "forward|backward|left|right"
        )

    def resolve_forward_side(self, payload: dict) -> tuple[str, float]:
        side = str(payload.get("side", "")).strip().lower()
        if side not in ("left", "right"):
            raise CommandValidationError("forward-side requires side left|right")
        enabled = payload.get("enabled", True)
        if not isinstance(enabled, bool):
            raise CommandValidationError("forward-side enabled must be a boolean")
        # A single moving side must fit the yaw limit as well as the forward limit.
        default_speed = min(
            self.commands.move_speed_mps,
            self.motion.max_forward_speed_mps,
            self.max_angular_rps() * self.calibration.track_width_m,
        )
        speed = payload.get("speed_mps", default_speed)
        if isinstance(speed, bool):
            raise CommandValidationError("forward-side speed must be a finite number")
        try:
            speed = float(speed)
        except (TypeError, ValueError) as exc:
            raise CommandValidationError("forward-side speed must be a finite number") from exc
        if not math.isfinite(speed) or speed < 0:
            raise CommandValidationError("forward-side speed must be finite and non-negative")
        if speed > self.motion.max_forward_speed_mps:
            raise CommandValidationError("forward-side speed exceeds forward limit")
        return side, speed if enabled else 0.0

    # -- generic ---------------------------------------------------------- #

    def resolve_timeout(self, command: RobotCommand) -> float:
        """`timeout_s=0` gets the kind-appropriate default from config."""
        if command.timeout_s > 0:
            return command.timeout_s
        if command.kind in (CommandKind.MOVE, CommandKind.FORWARD_SIDE):
            return self.commands.move_timeout_s
        if command.kind is CommandKind.ESTOP:
            return self.commands.estop_ack_timeout_s
        return self.commands.default_timeout_s

    def validate(self, command: RobotCommand) -> RobotCommand:
        """Validate the command, filling in its resolved timeout."""
        if command.kind not in CommandKind:
            raise CommandValidationError(f"unknown command kind: {command.kind!r}")
        if command.kind is CommandKind.MOVE:
            self.resolve_move_target(command.payload)
        elif command.kind is CommandKind.FORWARD_SIDE:
            self.resolve_forward_side(command.payload)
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
