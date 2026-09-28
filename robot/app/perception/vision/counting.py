"""Object counting abstraction: per-class counters over tracked detections.

Counts the unique objects the tracker has ever seen per class (`seen`) and the
currently active tracks per class (`active`). A "seen" instance is counted
once: the first time a new track_id for a class appears in that class's seen
set. This is lightweight, deterministic, and unit-testable — an alternative
counting strategy (e.g. line-crossing) can replace it behind this interface.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.perception.vision.models import Detection


@dataclass
class Counts:
    active: dict[str, int]
    seen: dict[str, int]

    def to_dict(self) -> dict[str, int]:
        return {"active": dict(self.active), "seen": dict(self.seen)}


class ObjectCounter:
    """Counts objects per class using the tracker's stable ids."""

    def __init__(self) -> None:
        self._active: dict[str, int] = {}
        self._seen_ids: dict[str, set[int]] = {}
        self._seen_total: dict[str, int] = {}

    def update(self, detections: list[Detection]) -> Counts:
        self._active = {}
        for det in detections:
            cls = det.class_id
            self._active[cls] = self._active.get(cls, 0) + 1
            if det.track_id is not None:
                seen = self._seen_ids.setdefault(cls, set())
                if det.track_id not in seen:
                    seen.add(det.track_id)
                    self._seen_total[cls] = self._seen_total.get(cls, 0) + 1
        return self.counts()

    def counts(self) -> Counts:
        return Counts(
            active=dict(self._active),
            seen=dict(self._seen_total),
        )

    def reset(self) -> None:
        self._active.clear()
        self._seen_ids.clear()
        self._seen_total.clear()


__all__ = ["Counts", "ObjectCounter"]
