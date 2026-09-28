"""Scene analysis: distils detections + tracks + counts into a perception report.

`analyze_frame` is the single function the pipeline calls per frame. It is
pure and deterministic: given the model output plus tracker/counter state it
produces the documented perception contract (objects / obstacles / people /
tracked_objects / scene_description / confidence).

The vision subsystem NEVER emits motor commands — the report is data for
navigation/mission layers only.
"""

from __future__ import annotations

from app.perception.vision.counting import Counts
from app.perception.vision.models import Detection, FrameHealth, PerceptionReport


def _kclass(det: Detection) -> str:
    return (det.class_id or "unknown").lower()


def _build_scene_description(
    counts: Counts, active_tracked: int, simulated: bool
) -> str:
    parts: list[str] = []
    if not counts.active:
        parts.append("empty scene")
    else:
        for cls, count in sorted(counts.active.items()):
            parts.append(f"{count} {cls}")
    parts.append(f"{active_tracked} tracked")
    tag = " (simulated)" if simulated else ""
    return ", ".join(parts) + tag


def analyze_frame(
    detections: list[Detection],
    counts: Counts,
    confidence_threshold: float = 0.4,
    health: FrameHealth | None = None,
    simulated: bool | None = None,
) -> PerceptionReport:
    """Turn one frame's detections + running counts into the perception report.

    `simulated` may be passed explicitly (the pipeline knows the camera
    backend); when omitted it is derived from the detections themselves —
    True when every detection is simulated, False when any is real, and
    False for an empty frame (ambiguous, callers pass an explicit flag).
    """

    if simulated is None:
        simulated = bool(detections) and all(d.simulated for d in detections)
    qualified = [d for d in detections if d.confidence >= confidence_threshold]

    tracked = []
    seen_ids: set[int] = set()
    for det in qualified:
        if det.track_id is not None:
            if det.track_id not in seen_ids:
                tracked.append(det)
                seen_ids.add(det.track_id)

    people = [d for d in qualified if _kclass(d) == "person"]
    obstacles = [d for d in qualified if _kclass(d) in {"obstacle", "motion", "sim_blob"}]

    confidence = (
        round(sum(max(0.0, d.confidence) for d in qualified) / len(qualified), 3)
        if qualified
        else 0.0
    )
    description = _build_scene_description(counts, len(tracked), simulated=simulated)

    return PerceptionReport(
        objects=sorted(qualified, key=lambda d: -d.confidence),
        obstacles=sorted(obstacles, key=lambda d: -d.confidence),
        people=sorted(people, key=lambda d: -d.confidence),
        tracked_objects=tracked,
        scene_description=description,
        confidence=confidence,
        simulated=simulated,
        health=health,
    )


__all__ = ["analyze_frame"]
