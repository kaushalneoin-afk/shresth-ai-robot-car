"""Structured perception data types for the vision subsystem.

The output contract for downstream layers (navigation / missions / the kiosk):
```python
{
    "objects": [...],            # every detection this frame
    "obstacles": [...],          # detections the scene/blocker layer flags as obstacles
    "people": [...],             # detections whose class is "person"
    "tracked_objects": [...],    # detections with stable instance ids
    "scene_description": "...",  # human-readable scene text
    "confidence": 0.0,           # 0..1
}
```

Every record carries an explicit `simulated` flag (AGENTS.md truthfulness).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class Detection:
    """One detected object in frame coordinates (normalized 0..1)."""

    class_id: str  # e.g. "person", "obstacle", "unknown"
    confidence: float  # 0..1
    x_min: float
    y_min: float
    x_max: float
    y_max: float
    track_id: int | None = None  # stable id once assigned by the tracker
    simulated: bool = True

    def box(self) -> tuple[float, float, float, float]:
        return (self.x_min, self.y_min, self.x_max, self.y_max)

    def center(self) -> tuple[float, float]:
        return ((self.x_min + self.x_max) / 2.0, (self.y_min + self.y_max) / 2.0)

    def area(self) -> float:
        return max(0.0, (self.x_max - self.x_min) * (self.y_max - self.y_min))


@dataclass
class FrameHealth:
    """Health of the camera/frame pipeline for one sampling window."""

    ok: bool
    frames_captured: int
    frames_failed: int
    fps: float
    simulated: bool = True
    detail: str = ""


@dataclass
class PerceptionReport:
    """Structured output for the navigation, mission and kiosk layers."""

    objects: list[Detection] = field(default_factory=list)
    obstacles: list[Detection] = field(default_factory=list)
    people: list[Detection] = field(default_factory=list)
    tracked_objects: list[Detection] = field(default_factory=list)
    scene_description: str = ""
    confidence: float = 0.0
    simulated: bool = True
    health: FrameHealth | None = None

    def to_dict(self) -> dict[str, Any]:
        """Exactly the documented perception contract."""

        def _det(d: Detection) -> dict[str, Any]:
            return {
                "class": d.class_id,
                "confidence": d.confidence,
                "bbox": [d.x_min, d.y_min, d.x_max, d.y_max],
                "track_id": d.track_id,
                "simulated": d.simulated,
            }

        return {
            "objects": [_det(d) for d in self.objects],
            "obstacles": [_det(d) for d in self.obstacles],
            "people": [_det(d) for d in self.people],
            "tracked_objects": [_det(d) for d in self.tracked_objects],
            "scene_description": self.scene_description,
            "confidence": self.confidence,
            "simulated": self.simulated,
        }


__all__ = ["Detection", "FrameHealth", "PerceptionReport"]
