"""Obstacle detection: fuse ultrasonic + vision into the SectorMap.

The navigation layer treats every sensed obstacle as *plausible blockage* in a
sector. There is deliberately no tungsten behind "if the model says it's safe,
drive at it" — an object in a forward sector causes the planner to avoid that
sector regardless of source, and any source below the safety clearances has
already been vetoed by the gate. Vision obstacle boxes are mapped to sectors by
their horizontal position in the frame.
"""

from __future__ import annotations

import math
from typing import Any

from app.config.models import NavigationConfig
from app.hardware.base import UltrasonicScan
from app.navigation.models import SONAR_LABEL, Direction, ObstacleEvidence, SectorMap


def _vision_to_direction(x_min: float, x_max: float) -> Direction:
    """Map a normalized bbox horizontal center to a sector.

    center < 1/3 -> front-left, > 2/3 -> front-right, else front.
    """
    cx = (x_min + x_max) / 2.0
    if cx < 1 / 3:
        return Direction.FRONT_LEFT
    if cx > 2 / 3:
        return Direction.FRONT_RIGHT
    return Direction.FRONT


def vision_obstacle_evidence(
    bbox: list[float], conf: float, simulated: bool
) -> ObstacleEvidence:
    """Turn one vision detection into sector evidence.

    Vision has no depth; any detection is treated as a near obstacle (8cm) so a
    model can never request blind advance toward or through something in
    frame. The bbox horizontal center selects the sector.
    """
    return ObstacleEvidence(
        source="vision",
        distance_cm=8.0,  # conservative near-range placeholder until depth arrives
        confidence=max(0.0, min(1.0, conf)),
        simulated=simulated,
    )


def _fuse_sector(
    current: ObstacleEvidence | None,
    incoming: ObstacleEvidence,
) -> ObstacleEvidence:
    """Conservative fusion: the closer (more dangerous) reading wins."""
    cur = current
    if cur is None:
        return incoming
    cur_d = math.inf if cur.distance_cm is None else cur.distance_cm
    inc_d = math.inf if incoming.distance_cm is None else incoming.distance_cm
    if inc_d < cur_d:
        return incoming
    return cur


def build_sector_map(
    scan: UltrasonicScan | None,
    perception: dict[str, Any] | None,
    now: float,
    cfg: NavigationConfig,
    simulated: bool = True,
) -> SectorMap:
    """Build the fused SectorMap for one decision cycle.

    Args:
        scan: ultrasonic scan (primary input). None = usable only via vision.
        perception: PerceptionReport dict (`obstacles` with x_min/x_max/conf)
            or None.
        now: monotonic clock used for staleness stamps.
    """
    sm = SectorMap(simulated=simulated)
    if scan is not None:
        for key in (Direction.FRONT_LEFT, Direction.FRONT, Direction.FRONT_RIGHT,
                    Direction.REAR):
            sm.record(
                key,
                ObstacleEvidence(
                    source="ultrasonic",
                    distance_cm=scan.distance(SONAR_LABEL[key]),
                    confidence=1.0, simulated=scan.simulated,
                ),
                now,
            )

    if perception is not None:
        for det in perception.get("obstacles", ()):  # type: ignore[union-attr]
            if isinstance(det, dict):
                bbox = det.get("bbox") or [0.0, 0.0, 0.0, 0.0]
                if len(bbox) < 4:
                    continue
                dir_ = _vision_to_direction(float(bbox[0]), float(bbox[2]))
                ev = vision_obstacle_evidence(
                    bbox, float(det.get("confidence", 1.0)),
                    bool(det.get("simulated", True)),
                )
                cur = sm.readings.get(dir_.value)
                fused = _fuse_sector(cur, ev)
                sm.record(dir_, fused, now)
    return sm


__all__ = ["build_sector_map", "vision_obstacle_evidence"]
