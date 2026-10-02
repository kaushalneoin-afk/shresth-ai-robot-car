"""Navigation knowledge and mapping.

Distinguishes: verified location, estimated location, unknown location.
Architecture supports future encoders/IMU/LiDAR without major rewrites.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from app.memory import LocationStatus, NamedLocation, RobotMemory


@dataclass
class Pose:
    x_m: float = 0.0
    y_m: float = 0.0
    theta_rad: float = 0.0


@dataclass
class LocationEstimate:
    name: str | None = None
    pose: Pose = field(default_factory=Pose)
    status: LocationStatus = LocationStatus.UNKNOWN
    confidence: float = 0.0  # 0.0-1.0
    source: str = "unknown"  # "odometry"/"imu"/"marker"/"gps"/"slam"/"manual"


class NavigationKnowledge:
    """Maps named locations to poses with status tracking.

    Status meanings:
    - VERIFIED: position confirmed by external reference (marker/landmark)
    - ESTIMATED: computed from sensors (odometry/IMU) - accumulates drift
    - UNKNOWN: no position information
    """

    def __init__(self, memory: RobotMemory | None = None):
        self.memory = memory
        self._current_pose = Pose()
        self._current_status = LocationStatus.UNKNOWN
        self._current_confidence = 0.0

    def get_current_pose(self) -> Pose:
        return self._current_pose

    def get_current_status(self) -> LocationStatus:
        return self._current_status

    def update_pose(
        self,
        x_m: float,
        y_m: float,
        theta_rad: float,
        status: LocationStatus = LocationStatus.ESTIMATED,
        confidence: float = 0.5,
        source: str = "odometry",
    ) -> None:
        self._current_pose = Pose(x_m, y_m, theta_rad)
        self._current_status = status
        self._current_confidence = confidence

    def add_named_location(
        self,
        name: str,
        x_m: float,
        y_m: float,
        theta_rad: float = 0.0,
        status: LocationStatus = LocationStatus.UNKNOWN,
        description: str = "",
    ) -> NamedLocation:
        loc = NamedLocation(
            name=name,
            x_m=x_m,
            y_m=y_m,
            theta_rad=theta_rad,
            status=status,
            description=description,
        )
        if self.memory:
            self.memory.add_location(loc)
        return loc

    def get_named_location(self, name: str) -> NamedLocation | None:
        if self.memory:
            return self.memory.get_location(name)
        return None

    def list_locations(self) -> dict[str, NamedLocation]:
        if self.memory:
            return self.memory.get_locations()
        return {}

    def verify_location(self, name: str) -> bool:
        if self.memory:
            self.memory.update_location_status(name, LocationStatus.VERIFIED)
        return True

    def mark_estimated(self, name: str) -> None:
        if self.memory:
            self.memory.update_location_status(name, LocationStatus.ESTIMATED)

    def set_docking_location(self, name: str) -> None:
        if self.memory:
            self.memory.set_docking_location(name)
            loc = self.memory.get_location(name)
            if loc:
                loc.status = LocationStatus.VERIFIED

    def get_docking_location(self) -> NamedLocation | None:
        if not self.memory:
            return None
        dock = self.memory.get_docking_location()
        if dock:
            return self.memory.get_location(dock)
        return None

    def resolve_location(self, query: str) -> LocationEstimate:
        # Handle common aliases
        q = query.lower().strip()
        # Check for home/dock/charge
        if "home" in q or "return" in q and ("home" in q or "dock" in q or "base" in q or "charge" in q):
            dock = self.get_docking_location()
            if dock:
                return LocationEstimate(
                    name=dock.name,
                    pose=Pose(dock.x_m, dock.y_m, dock.theta_rad),
                    status=dock.status,
                    confidence=0.9 if dock.status == LocationStatus.VERIFIED else 0.5,
                    source="memory",
                )

        # Check for charging/dock
        if "charge" in q or "dock" in q or "base" in q:
            dock = self.get_docking_location()
            if dock:
                return LocationEstimate(
                    name=dock.name,
                    pose=Pose(dock.x_m, dock.y_m, dock.theta_rad),
                    status=dock.status,
                    confidence=0.9 if dock.status == LocationStatus.VERIFIED else 0.5,
                    source="memory",
                )

        # Try to find any location mentioned
        for name, loc in self.list_locations().items():
            if name.lower() in q:
                return LocationEstimate(
                    name=loc.name,
                    pose=Pose(loc.x_m, loc.y_m, loc.theta_rad),
                    status=loc.status,
                    confidence=0.9 if loc.status == LocationStatus.VERIFIED else 0.5,
                    source="memory",
                )
            # Check parts
            for part in name.lower().split('_'):
                if part and part in q:
                    return LocationEstimate(
                        name=loc.name,
                        pose=Pose(loc.x_m, loc.y_m, loc.theta_rad),
                        status=loc.status,
                        confidence=0.7 if loc.status == LocationStatus.VERIFIED else 0.4,
                        source="memory",
                    )

        # Look up by name
        loc = self.get_named_location(query)
        if loc:
            return LocationEstimate(
                name=loc.name,
                pose=Pose(loc.x_m, loc.y_m, loc.theta_rad),
                status=loc.status,
                confidence=0.9 if loc.status == LocationStatus.VERIFIED else 0.5,
                source="memory",
            )
        # Also try with common names
        for loc_name, loc in self.list_locations().items():
            if query.lower() == loc_name.lower():
                return LocationEstimate(
                    name=loc.name,
                    pose=Pose(loc.x_m, loc.y_m, loc.theta_rad),
                    status=loc.status,
                    confidence=0.9 if loc.status == LocationStatus.VERIFIED else 0.5,
                    source="memory",
                )

        # Try partial match
        for name, loc in self.list_locations().items():
            if q in name.lower():
                return LocationEstimate(
                    name=loc.name,
                    pose=Pose(loc.x_m, loc.y_m, loc.theta_rad),
                    status=loc.status,
                    confidence=0.7 if loc.status == LocationStatus.VERIFIED else 0.4,
                    source="memory",
                )

        return LocationEstimate(
            name=None,
            pose=Pose(0.0, 0.0, 0.0),
            status=LocationStatus.UNKNOWN,
            confidence=0.0,
            source="not_found",
        )


__all__ = [
    "LocationEstimate",
    "LocationStatus",
    "NavigationKnowledge",
    "Pose",
]
