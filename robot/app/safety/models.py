"""Safety data model: commands, contexts, and gate state."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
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


# --------------------------------------------------------------------------- #
# Per-sensor state: CLEAR / BLOCKED / UNKNOWN / STALE
# --------------------------------------------------------------------------- #


class SensorState(str, Enum):
    """Explicit per-sensor state. UNKNOWN is never silently promoted to CLEAR."""

    CLEAR = "clear"          # Valid reading, distance >= clearance threshold
    BLOCKED = "blocked"      # Valid reading, distance < clearance threshold
    UNKNOWN = "unknown"      # No valid reading ever received (disconnected, timeout)
    STALE = "stale"          # Last reading is older than max_age_s


@dataclass
class SensorReading:
    """One channel's reading with explicit state metadata.

    `state` tells the caller whether to trust `distance_cm`.
    UNKNOWN/STALE sensors never become CLEAR without a fresh valid reading.
    """

    label: str                 # front_left | front_center | front_right | rear
    angle_deg: float
    distance_cm: float | None  # None when state is UNKNOWN or STALE
    state: SensorState = SensorState.UNKNOWN
    raw_echo_us: int | None = None   # raw echo pulse width (diagnostics)
    timeout: bool = False               # echo timeout occurred
    last_success_ts: float | None = None  # last time this channel echoed
    note: str = ""                      # human-readable diagnostic note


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

    # Per-sensor states (replaces the old None-ambiguous clearance floats)
    front_readings: dict[str, SensorReading] = field(default_factory=dict)
    rear_reading: SensorReading | None = None

    # NACK tracking
    last_nack_reason: str | None = None
    nack_count: int = 0
    nack_cancelled: bool = False  # set when a NACK cancelled a pending movement

    def with_command_note(self, note: str) -> SafetyContext:
        self.note = note
        return self

    def front_state(self, label: str) -> SensorState:
        """Return the state of one front sensor, UNKNOWN when absent."""
        r = self.front_readings.get(label)
        return r.state if r is not None else SensorState.UNKNOWN

    def rear_state(self) -> SensorState:
        """Return the state of the rear sensor, UNKNOWN when absent."""
        return self.rear_reading.state if self.rear_reading is not None else SensorState.UNKNOWN


@dataclass
class GateDecision:
    approved: bool
    command: MotorCommand  # original on approve, all-zero+brake on reject
    reason: str
    state: GateState

    @property
    def rejected(self) -> bool:
        return not self.approved


# --------------------------------------------------------------------------- #
# NACK recovery tracking
# --------------------------------------------------------------------------- #


@dataclass
class NackRecord:
    """One NACK event, used to bound retries and force fresh decisions."""

    reason: str
    left_duty: int
    right_duty: int
    brake: bool
    timestamp: float = field(default_factory=time.time)

    def __post_init__(self) -> None:
        import time  # noqa: F401  (field default factory already imported)
