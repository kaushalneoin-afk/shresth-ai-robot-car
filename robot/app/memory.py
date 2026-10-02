"""Robot memory and navigation knowledge.

Persistent storage for:
- Named locations (with verification status)
- Mission history (via MissionMemory)
- Successful routes
- Robot preferences
- Known objects
- Inspection results
- Errors
- Docking location

Security: NO passwords stored in AI memory. NO Wi-Fi passwords exposed to Ollama.
"""
from __future__ import annotations

import json
import os
import tempfile
import time
from dataclasses import asdict, dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any


class LocationStatus(Enum):
    VERIFIED = "verified"
    ESTIMATED = "estimated"
    UNKNOWN = "unknown"


@dataclass
class NamedLocation:
    name: str
    x_m: float = 0.0
    y_m: float = 0.0
    theta_rad: float = 0.0
    status: LocationStatus = LocationStatus.UNKNOWN
    description: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    last_verified_at: float | None = None

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["status"] = self.status.value
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> NamedLocation:
        status = LocationStatus(data.get("status", "unknown"))
        return cls(
            name=data["name"],
            x_m=data.get("x_m", 0.0),
            y_m=data.get("y_m", 0.0),
            theta_rad=data.get("theta_rad", 0.0),
            status=status,
            description=data.get("description", ""),
            metadata=data.get("metadata", {}) or {},
            last_verified_at=data.get("last_verified_at"),
        )


@dataclass
class Route:
    name: str
    waypoints: list[str] = field(default_factory=list)
    success_count: int = 0
    failure_count: int = 0
    last_used_at: float | None = None
    last_success_at: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Route:
        return cls(**data)


@dataclass
class KnownObject:
    name: str
    class_id: str | None = None
    confidence: float = 0.0
    first_seen_at: float = field(default_factory=time.time)
    last_seen_at: float = field(default_factory=time.time)
    seen_count: int = 1
    location: str | None = None  # location name

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> KnownObject:
        return cls(**data)


@dataclass
class InspectionResult:
    inspection_id: str
    name: str
    result: str
    passed: bool = False
    timestamp: float = field(default_factory=time.time)
    location: str | None = None
    data: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> InspectionResult:
        return cls(**data)


@dataclass
class ErrorRecord:
    error_id: str
    message: str
    timestamp: float = field(default_factory=time.time)
    location: str | None = None
    context: dict[str, Any] = field(default_factory=dict)
    resolved: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ErrorRecord:
        return cls(**data)


@dataclass
class RobotPreferences:
    speed_max: float = 0.5
    avoidance_aggressive: bool = False
    voice_enabled: bool = False
    auto_dock: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RobotPreferences:
        return cls(**data)


class RobotMemory:
    """Persistent memory for locations, routes, objects, inspections, errors, prefs."""

    def __init__(self, path: str | os.PathLike) -> None:
        self.path = Path(path)
        self._locations: dict[str, NamedLocation] = {}
        self._routes: dict[str, Route] = {}
        self._known_objects: dict[str, KnownObject] = {}
        self._inspections: list[InspectionResult] = []
        self._errors: list[ErrorRecord] = []
        self._preferences = RobotPreferences()
        self._docking_location: str | None = None
        self._load()

    def _load(self) -> None:
        if not self.path.is_file():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            for lname, ldata in data.get("locations", {}).items():
                self._locations[lname] = NamedLocation.from_dict(ldata)
            for rname, rdata in data.get("routes", {}).items():
                self._routes[rname] = Route.from_dict(rdata)
            for oname, odata in data.get("known_objects", {}).items():
                self._known_objects[oname] = KnownObject.from_dict(odata)
            for idata in data.get("inspections", []):
                self._inspections.append(InspectionResult.from_dict(idata))
            for edata in data.get("errors", []):
                self._errors.append(ErrorRecord.from_dict(edata))
            if "preferences" in data:
                self._preferences = RobotPreferences.from_dict(data["preferences"])
            self._docking_location = data.get("docking_location")
        except (json.JSONDecodeError, KeyError, TypeError) as exc:
            raise ValueError(f"corrupt robot memory {self.path}: {exc}") from exc

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 1,
            "updated_at": time.time(),
            "locations": {k: v.to_dict() for k, v in self._locations.items()},
            "routes": {k: v.to_dict() for k, v in self._routes.items()},
            "known_objects": {k: v.to_dict() for k, v in self._known_objects.items()},
            "inspections": [i.to_dict() for i in self._inspections],
            "errors": [e.to_dict() for e in self._errors],
            "preferences": self._preferences.to_dict(),
            "docking_location": self._docking_location,
        }
        fd, tmp = tempfile.mkstemp(dir=str(self.path.parent), suffix=".json.tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, indent=2)
            os.replace(tmp, self.path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    def add_location(self, location: NamedLocation) -> None:
        self._locations[location.name] = location
        self.save()

    def get_location(self, name: str) -> NamedLocation | None:
        return self._locations.get(name)

    def get_locations(self) -> dict[str, NamedLocation]:
        return dict(self._locations)

    def update_location_status(self, name: str, status: LocationStatus) -> None:
        loc = self._locations.get(name)
        if loc:
            loc.status = status
            if status == LocationStatus.VERIFIED:
                loc.last_verified_at = time.time()
            self.save()

    def set_docking_location(self, name: str) -> None:
        self._docking_location = name
        self.save()

    def get_docking_location(self) -> str | None:
        return self._docking_location

    def record_route_success(self, name: str, waypoints: list[str] | None = None) -> None:
        if name not in self._routes:
            self._routes[name] = Route(name=name, waypoints=waypoints or [])
        r = self._routes[name]
        if waypoints:
            r.waypoints = waypoints
        r.success_count += 1
        r.last_used_at = time.time()
        r.last_success_at = time.time()
        self.save()

    def record_route_failure(self, name: str) -> None:
        if name not in self._routes:
            self._routes[name] = Route(name=name)
        r = self._routes[name]
        r.failure_count += 1
        r.last_used_at = time.time()
        self.save()

    def get_routes(self) -> dict[str, Route]:
        return dict(self._routes)

    def add_known_object(self, obj: KnownObject) -> None:
        key = obj.name
        if key in self._known_objects:
            existing = self._known_objects[key]
            existing.seen_count += 1
            existing.last_seen_at = time.time()
            if obj.confidence > existing.confidence:
                existing.confidence = obj.confidence
        else:
            self._known_objects[key] = obj
        self.save()

    def get_known_objects(self) -> dict[str, KnownObject]:
        return dict(self._known_objects)

    def add_inspection(self, inspection: InspectionResult) -> None:
        self._inspections.append(inspection)
        if len(self._inspections) > 1000:
            self._inspections = self._inspections[-1000:]
        self.save()

    def get_inspections(self) -> list[InspectionResult]:
        return list(self._inspections)

    def add_error(self, error: ErrorRecord) -> None:
        self._errors.append(error)
        if len(self._errors) > 1000:
            self._errors = self._errors[-1000:]
        self.save()

    def get_errors(self) -> list[ErrorRecord]:
        return list(self._errors)

    def resolve_error(self, error_id: str) -> bool:
        for e in self._errors:
            if e.error_id == error_id:
                e.resolved = True
                self.save()
                return True
        return False

    def get_preferences(self) -> RobotPreferences:
        return self._preferences

    def update_preferences(self, **kwargs: Any) -> None:
        for k, v in kwargs.items():
            if hasattr(self._preferences, k):
                setattr(self._preferences, k, v)
        self.save()


__all__ = [
    "ErrorRecord",
    "InspectionResult",
    "KnownObject",
    "LocationStatus",
    "NamedLocation",
    "RobotMemory",
    "RobotPreferences",
    "Route",
]
