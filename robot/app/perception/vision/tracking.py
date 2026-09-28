"""Object tracking abstraction (lightweight IoU matcher + stable ids).

Assigns persistent track_id to detections across frames using a greedy IoU
match to the previous frame's tracks. Tracks that are unobserved for
`max_unmatched` frames are dropped (their id may be reused later — ids are
guaranteed unique within one continuous tracking session).
"""

from __future__ import annotations

from app.perception.vision.models import Detection


def iou(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    """Intersection-over-union of two normalized boxes."""
    ax0, ay0, ax1, ay1 = a
    bx0, by0, bx1, by1 = b
    x0, y0 = max(ax0, bx0), max(ay0, by0)
    x1, y1 = min(ax1, bx1), min(ay1, by1)
    inter = max(0.0, x1 - x0) * max(0.0, y1 - y0)
    a_area = max(0.0, (ax1 - ax0) * (ay1 - ay0))
    b_area = max(0.0, (bx1 - bx0) * (by1 - by0))
    union = a_area + b_area - inter
    return inter / union if union > 0 else 0.0


class Tracker:
    """IoU-based multi-object tracker with stable integer ids."""

    def __init__(self, iou_threshold: float = 0.2, max_unmatched: int = 5) -> None:
        self.iou_threshold = iou_threshold
        self.max_unmatched = max_unmatched
        self._tracks: dict[int, tuple[tuple[float, float, float, float], int]] = {}
        self._next_id = 1

    def update(self, detections: list[Detection]) -> list[Detection]:
        """Match detections to existing tracks, assign/refresh ids, prune."""
        matched: set[int] = set()
        updated: list[Detection] = []
        unmatched = list(detections)

        # Greedy: iterate tracks in stable order; pick the best IoU candidate.
        for track_id, (box, _) in list(self._tracks.items()):
            best = None
            best_iou = -1.0
            for idx, det in enumerate(unmatched):
                value = iou(box, det.box())
                if value > best_iou:
                    best, best_iou = idx, value
            if best is not None and best_iou >= self.iou_threshold:
                det = unmatched.pop(best)
                det.track_id = track_id
                self._tracks[track_id] = (det.box(), 0)
                updated.append(det)
                matched.add(track_id)

        # New detections become fresh tracks.
        for det in unmatched:
            track_id = self._next_id
            self._next_id += 1
            det.track_id = track_id
            self._tracks[track_id] = (det.box(), 0)
            updated.append(det)

        # Age unseen tracks; drop the stale ones.
        for track_id in list(self._tracks.keys()):
            if track_id in matched:
                continue
            box, age = self._tracks[track_id]
            age += 1
            if age > self.max_unmatched:
                del self._tracks[track_id]
            else:
                self._tracks[track_id] = (box, age)

        return updated

    def active_count(self) -> int:
        return len(self._tracks)

    def reset(self) -> None:
        self._tracks.clear()
        self._next_id = 1


__all__ = ["Tracker", "iou"]
