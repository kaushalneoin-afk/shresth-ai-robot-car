"""Navigation domain models: waypoints, pose, local obstacle map, intents.

All of this is pure data/logic — no I/O, no hardware. It must be unit-testable
without a robot. The only motion output is `LinearAngular` velocity intent
which still passes through MISSION -> NAVIGATION -> SAFETY -> ESP32.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from app.hardware.base import UltrasonicScan
from app.safety.models import LinearAngular

# --------------------------------------------------------------------------- #
# Waypoints / pose
# --------------------------------------------------------------------------- #


class SimulationFlag(str, Enum):
    """Explicit truthfulness label for every navigation value."""

    REAL = "real"
    SIMULATED = "simulated"


@dataclass
class Waypoint:
    """One destination in robot-local Cartesian metres.

    `source` says where the numbers came from, and it is load-bearing: the
    runtime will not step a route whose waypoints are not `"configured"`,
    because the planner's built-in coordinates are placeholders that nobody
    measured on any floor.
    """

    label: str
    x_m: float
    y_m: float
    tolerance_m: float = 0.2
    source: str = "simulated"

    def distance_to(self, pose: Pose) -> float:
        return math.hypot(self.x_m - pose.x_m, self.y_m - pose.y_m)

    def bearing_from(self, pose: Pose) -> float:
        """Angle (rad) from the robot's current heading to this waypoint."""
        target = math.atan2(self.y_m - pose.y_m, self.x_m - pose.x_m)
        return _wrap(target - pose.yaw_rad)


@dataclass
class Pose:
    """Robot local pose estimate (dead reckoning by default).

    In simulation mode this is integrated from commanded velocity; on real
    hardware it would come from odometry/IMU. The `simulated` flag makes the
    origin of the number explicit either way.
    """

    x_m: float = 0.0
    y_m: float = 0.0
    yaw_rad: float = 0.0
    simulated: bool = True

    def integrate(self, target: LinearAngular, dt: float) -> None:
        """Advance dead-reckoned pose by one dt at a velocity target."""
        self.yaw_rad = _wrap(self.yaw_rad + target.angular_rps * dt)
        self.x_m += math.cos(self.yaw_rad) * target.linear_mps * dt
        self.y_m += math.sin(self.yaw_rad) * target.linear_mps * dt


def _wrap(angle: float) -> float:
    return (angle + math.pi) % (2 * math.pi) - math.pi


# --------------------------------------------------------------------------- #
# Local obstacle map
# --------------------------------------------------------------------------- #


class Direction(str, Enum):
    """Sectors of the local obstacle map (robot frame)."""

    FRONT_LEFT = "front_left"
    FRONT = "front"
    FRONT_RIGHT = "front_right"
    REAR = "rear"


# Sonar hardware labels per map sector (front_center, not "front").
SONAR_LABEL: dict[Direction, str] = {
    Direction.FRONT_LEFT: "front_left",
    Direction.FRONT: "front_center",
    Direction.FRONT_RIGHT: "front_right",
    Direction.REAR: "rear",
}


@dataclass
class ObstacleEvidence:
    """One obstacle reading: real or simulated, freshly measured."""

    source: str  # "ultrasonic" | "vision"
    distance_cm: float | None = None  # None = out of range / unknown
    confidence: float = 1.0
    simulated: bool = True


@dataclass
class SectorMap:
    """Fused local obstacle map around the robot.

    Every sector maps to a distance (cm, None = no return) plus a timestamp so
    stale readings can be identified. This is the decision input for safe
    direction selection; it never emits motor intent itself.
    """

    readings: dict[str, ObstacleEvidence] = field(default_factory=dict)
    timestamps: dict[str, float] = field(default_factory=dict)
    simulated: bool = True

    def record(self, direction: Direction, evidence: ObstacleEvidence, now: float) -> None:
        """Overwrite one sector with a fresh reading."""
        key = direction.value
        self.readings[key] = evidence
        self.timestamps[key] = now
        if not evidence.simulated:
            self.simulated = False

    def distance(self, direction: Direction) -> float | None:
        ev = self.readings.get(direction.value)
        return None if ev is None else ev.distance_cm

    def fresh(self, direction: Direction, now: float, max_age_s: float) -> bool:
        """True if the sector has a reading not older than max_age_s."""
        ts = self.timestamps.get(direction.value)
        return ts is not None and (now - ts) <= max_age_s

    def valid(self, direction: Direction, now: float, max_age_s: float) -> bool:
        """Sector is usable: fresh AND has a distance (None = out-of-range)."""
        if not self.fresh(direction, now, max_age_s):
            return False
        return self.distance(direction) is not None

    def as_dict(self, now: float, max_age_s: float) -> dict[str, Any]:
        return {
            d.value: {
                "distance_cm": self.distance(d),
                "stale": not self.fresh(d, now, max_age_s),
                "valid": self.valid(d, now, max_age_s),
            }
            for d in Direction
        }

    @classmethod
    def from_scan(
        cls, scan: UltrasonicScan, now: float, simulated: bool = True
    ) -> SectorMap:
        """Build the map from a sonar scan (the primary obstacle input)."""
        mp = cls(simulated=simulated)
        for key in (Direction.FRONT_LEFT, Direction.FRONT, Direction.FRONT_RIGHT,
                    Direction.REAR):
            mp.record(
                key,
                ObstacleEvidence(
                    source="ultrasonic",
                    distance_cm=scan.distance(SONAR_LABEL[key]),
                    confidence=1.0, simulated=simulated,
                ),
                now,
            )
        return mp


# --------------------------------------------------------------------------- #
# Navigation result
# --------------------------------------------------------------------------- #


class NavState(str, Enum):
    IDLE = "idle"
    AWAITING_START = "awaiting_start"
    DRIVING = "driving"
    TURNING = "turning"
    AVOIDING = "avoiding"
    REVERSING = "reversing"
    RECOVERING = "recovering"
    STUCK = "stuck"
    WAYPOINT_ARRIVED = "waypoint_arrived"
    ROUTE_DONE = "route_done"
    ESTOP = "estop"
    LOST = "lost"  # sensors unusable / stale
    STOPPED = "stopped"  # gate refused the commanded intent this cycle


@dataclass
class NavResult:
    """One navigation decision cycle's output (never motor duty values)."""

    state: NavState
    target: LinearAngular
    reason: str
    waypoint: Waypoint | None
    progress: float
    simulated: bool = True
    obstacles: dict[str, Any] = field(default_factory=dict)
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "state": self.state.value,
            "reason": self.reason,
            "linear_mps": self.target.linear_mps,
            "angular_rps": self.target.angular_rps,
            "waypoint": None if self.waypoint is None else {
                "label": self.waypoint.label,
                "x_m": self.waypoint.x_m,
                "y_m": self.waypoint.y_m,
            },
            "progress": self.progress,
            "simulated": self.simulated,
            "obstacles": self.obstacles,
            "details": self.details,
        }


__all__ = [
    "Direction",
    "NavResult",
    "NavState",
    "ObstacleEvidence",
    "Pose",
    "SONAR_LABEL",
    "SectorMap",
    "SimulationFlag",
    "Waypoint",
]
