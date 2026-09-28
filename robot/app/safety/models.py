"""Safety data model: commands, contexts, and gate state."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


@dataclass
class MotorCommand:
    """The only motor value object in the system.

    Produced by the deterministic controller, approved-by-or-rejected-by the
    safety gate, and finally encoded by the protocol. No other representation
    of motor intent exists.
    """

    left_duty: int = 0
    right_duty: int = 0
    brake: bool = False
    source: str = "unknown"

    @classmethod
    def stop(cls, source: str = "safety") -> MotorCommand:
        return cls(0, 0, brake=True, source=source)


@dataclass
class LinearAngular:
    """Velocity target: metres/second and radians/second (positive = counter-clockwise)."""

    linear_mps: float = 0.0
    angular_rps: float = 0.0


class GateState(str, Enum):
    DISARMED = "disarmed"
    ARMED = "armed"
    ESTOP = "estop"
    FATAL = "fatal"


@dataclass
class SafetyContext:
    """Runtime facts the gate consults before clearing a command.

    Values are None when unknown; the gate treats unknown hazard sensors as a
    *refusal* source conservatively where required by config.
    """

    battery_ok: bool = True
    heartbeat_ok: bool = True
    front_clearance_cm: float | None = None
    rear_clearance_cm: float | None = None
    motion_required: bool = True
    note: str = ""

    def with_command_note(self, note: str) -> SafetyContext:
        self.note = note
        return self


@dataclass
class GateDecision:
    approved: bool
    command: MotorCommand  # original on approve, all-zero+brake on reject
    reason: str
    state: GateState

    @property
    def rejected(self) -> bool:
        return not self.approved
