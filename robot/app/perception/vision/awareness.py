"""Object awareness: one detector pass, an honest structured snapshot of the scene.

Why this exists: the detector answers "where is every box", the tiers answer one
bounded question, and a scene sentence answers "what do you see" - but nothing
yet turned a single pass into a stable, speakable, cache-friendly description a
voice or mission layer can ask about ("what is on my left?", "count the bottles",
"is that still the same person?"). This module is that snapshot: names, per-class
instance counts (a moving object counted once by track id), thirds-of-frame
positions, a speakable summary, and an honest `reason` explaining any emptiness.

It is deliberately a pure, push-fed perception layer: frames are handed in by the
caller, it never grabs a camera or opens a device, and it reuses one inference for
the cache window - by frame timestamp when the caller knows it, by its own clock
when it does not - so repeated asks do not pay for a second inference.

The items a snapshot carries are EVERY box the detector returned, in surest-first
order, because an identification tier has to be able to say "that might be a cup"
about a detection below the speak bar. `counts` and `summary` are the gated subset:
what may be said out loud. That distinction is the whole reason both exist.

Truthfulness rules kept here, not at the call site: a simulated frame is never
spoken as a real sighting, an empty or failed look says so rather than inventing
a name, and only labels the detector itself produced are ever named (synonym
mapping belongs in `tiers.py`).

Perception only: no motor path (AGENTS.md).
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, replace
from typing import Any

from app.perception.vision.models import Detection
from app.perception.vision.tracking import Tracker

# One frame width / height, split into thirds for position wording. Named bands so
# the frame is described the way a person reads it: left/centre/right across,
# top/middle/bottom down.
_LEFT_EDGE = 1.0 / 3.0
_RIGHT_EDGE = 2.0 / 3.0

# What a composed sentence may name, and how many before it collapses to "more".
_MAX_SPOKEN_NAMES = 3

_EMPTY_SUMMARY = "I cannot make out anything I recognise in that."
_NO_FRAME_SUMMARY = "There is no frame to look at."
_SIMULATED_SUMMARY = "That view is simulated, so I cannot report a real sighting."
# A crashed tool is not an empty room, and the sentence has to carry that
# difference: `reason="detector-failed"` lets a caller fall back, and this summary
# is what a caller that speaks the snapshot anyway says out loud.
_FAILED_SUMMARY = "My object detector could not run, so I did not get a look at all."


def _side(x: float) -> str:
    if x < _LEFT_EDGE:
        return "left"
    if x < _RIGHT_EDGE:
        return "centre"
    return "right"


def _height(y: float) -> str:
    if y < _LEFT_EDGE:
        return "top"
    if y < _RIGHT_EDGE:
        return "middle"
    return "bottom"


_SIDE_PHRASE = {"left": "on the left", "centre": "in the centre", "right": "on the right"}
_HEIGHT_PHRASE = {"top": "near the top", "bottom": "near the bottom"}


def _indefinite(name: str) -> str:
    """`a` or `an`, by the first letter of the detector's own label.

    Several COCO classes start with a vowel sound (orange, umbrella, ice cream),
    and "a oven" makes a correct sighting sound broken.
    """
    return f"an {name}" if name[:1].lower() in "aeiou" else f"a {name}"


def _joined(parts: list[str]) -> str:
    if len(parts) <= 1:
        return "".join(parts)
    if len(parts) == 2:
        return f"{parts[0]} and {parts[1]}"
    return ", ".join(parts[:-1]) + f" and {parts[-1]}"


@dataclass(frozen=True)
class AwarenessItem:
    """One recognised thing, where it is, and how sure we are about it."""

    name: str
    confidence: float
    box: tuple[float, float, float, float]
    center: tuple[float, float]
    side: str
    height: str
    track_id: int | None

    @property
    def phrase(self) -> str:
        """A speakable location, e.g. "on the right, near the top"."""
        if self.side == "centre" and self.height == "middle":
            return "in the middle"
        parts = [_SIDE_PHRASE[self.side]]
        if self.height in _HEIGHT_PHRASE:
            parts.append(_HEIGHT_PHRASE[self.height])
        return ", ".join(parts)


@dataclass(frozen=True)
class SceneSnapshot:
    """The structured, speakable result of one awareness pass."""

    items: tuple[AwarenessItem, ...]
    counts: dict[str, int]
    summary: str
    camera: str
    simulated: bool
    captured_ms: int
    frame_age_ms: int
    confidence: float
    # "ok" | "empty" | "low-confidence" | "no-frame" | "simulated" |
    # "detector-failed". Never rewritten by the cache: a re-served snapshot keeps
    # the reason the look actually had and sets `stale` alongside it.
    reason: str
    stale: bool

    def names(self) -> list[str]:
        """The gated class names, surest sighting first - what may be spoken.

        Derived from `counts` rather than `items`, because `items` deliberately
        keeps the sub-threshold boxes for the tiers that are allowed to hedge.
        """
        ordered: list[str] = []
        for item in self.items:
            if item.name in self.counts and item.name not in ordered:
                ordered.append(item.name)
        return ordered

    def find(self, word: str) -> AwarenessItem | None:
        """The most confident item the detector actually labelled `word`.

        Matched against the detector's own class label only; a word it does not
        produce returns None rather than a nearest neighbour (synonyms are the
        caller's problem, in `tiers.py`).
        """
        wanted = str(word or "").strip().lower()
        best: AwarenessItem | None = None
        for item in self.items:
            if item.name.lower() == wanted:
                if best is None or item.confidence > best.confidence:
                    best = item
        return best

    def as_dict(self) -> dict[str, Any]:
        return {
            "items": [
                {
                    "name": item.name,
                    "confidence": item.confidence,
                    "box": list(item.box),
                    "center": list(item.center),
                    "side": item.side,
                    "height": item.height,
                    "track_id": item.track_id,
                    "phrase": item.phrase,
                }
                for item in self.items
            ],
            "counts": dict(self.counts),
            "summary": self.summary,
            "camera": self.camera,
            "simulated": self.simulated,
            "captured_ms": self.captured_ms,
            "frame_age_ms": self.frame_age_ms,
            "confidence": self.confidence,
            "reason": self.reason,
            "stale": self.stale,
        }


def _is_no_frame(array: Any) -> bool:
    """Whether there is nothing at all to look at (None or an empty frame)."""
    if array is None:
        return True
    size = getattr(array, "size", None)
    if isinstance(size, int):
        return size == 0
    try:
        return len(array) == 0
    except TypeError:
        return False


def _summary_for(names: list[str]) -> str:
    """A concise, speakable sentence naming at most three of what was seen."""
    if not names:
        return _EMPTY_SUMMARY
    parts = [_indefinite(name) for name in names[:_MAX_SPOKEN_NAMES]]
    text = "I can see " + _joined(parts)
    if len(names) > _MAX_SPOKEN_NAMES:
        text += f", and {len(names) - _MAX_SPOKEN_NAMES} more I can name"
    return text + "."


class ObjectAwareness:
    """Turn a pushed-in frame into a cached, honest `SceneSnapshot`.

    The `detector` only needs `detect(array) -> list[Detection]`; `tracker` is
    injected so a test can hand back a pre-labelled pass (the real `Tracker`
    assigns a stable id per moving object). Nothing here grabs a camera or opens
    a device - frames arrive through `observe`.
    """

    def __init__(
        self,
        detector: Any,
        *,
        speak_confidence: float = 0.55,
        max_items: int = 12,
        cache_max_age_ms: int = 1000,
        tracker: Any = None,
    ) -> None:
        self._detector = detector
        self._speak_confidence = float(speak_confidence)
        self._max_items = max(0, int(max_items))
        self._cache_max_age_ms = max(0, int(cache_max_age_ms))
        self._tracker = tracker if tracker is not None else Tracker()
        self._lock = threading.Lock()
        self._latest: SceneSnapshot | None = None
        # The last snapshot built from real inference, plus the frame timestamps
        # it and the newest frame were taken at, so a repeat ask is free.
        self._cached: SceneSnapshot | None = None
        self._cached_ts: int | None = None
        self._newest_ts: int | None = None
        # The wall clock the cache falls back to when the caller has no frame time,
        # and the last thing the detector raised.
        self._cached_at = time.monotonic()
        self._last_error = ""

    # -- public --------------------------------------------------------------

    def observe(
        self,
        array: Any,
        *,
        role: str = "human",
        simulated: bool = False,
        timestamp_ms: int = 0,
    ) -> SceneSnapshot:
        with self._lock:
            return self._observe_locked(
                array, role=str(role), simulated=bool(simulated),
                timestamp_ms=int(timestamp_ms or 0),
            )

    def latest(self) -> SceneSnapshot | None:
        with self._lock:
            return self._latest

    def status(self) -> dict[str, Any]:
        with self._lock:
            snapshot = self._latest
        base: dict[str, Any] = {
            "has_snapshot": snapshot is not None,
            "speak_confidence": self._speak_confidence,
            "max_items": self._max_items,
            "cache_max_age_ms": self._cache_max_age_ms,
            "error": self._last_error,
        }
        if snapshot is None:
            base.update({
                "reason": "no-frame", "camera": "", "simulated": False, "stale": False,
                "confidence": 0.0, "counts": {}, "summary": _NO_FRAME_SUMMARY,
                "item_count": 0, "captured_ms": 0, "frame_age_ms": 0,
            })
            return base
        base.update({
            "reason": snapshot.reason, "camera": snapshot.camera,
            "simulated": snapshot.simulated, "stale": snapshot.stale,
            "confidence": snapshot.confidence, "counts": dict(snapshot.counts),
            "summary": snapshot.summary, "item_count": len(snapshot.items),
            "captured_ms": snapshot.captured_ms, "frame_age_ms": snapshot.frame_age_ms,
        })
        return base

    # -- internals (all called under the lock) -------------------------------

    def _observe_locked(
        self, array: Any, *, role: str, simulated: bool, timestamp_ms: int
    ) -> SceneSnapshot:
        if _is_no_frame(array):
            snapshot = SceneSnapshot(
                items=(), counts={}, summary=_NO_FRAME_SUMMARY, camera=role,
                simulated=simulated, captured_ms=timestamp_ms, frame_age_ms=0,
                confidence=0.0, reason="no-frame", stale=False,
            )
            self._latest = snapshot
            return snapshot

        if self._cached is not None and self._should_reuse(timestamp_ms):
            # The reason stays what the look actually was. Overwriting it with
            # "stale" would hide "low-confidence" behind the cache, and a caller
            # that branches on why a scene is empty would read a hedge as a refusal.
            snapshot = replace(
                self._cached,
                stale=True,
                frame_age_ms=self._observed_age_ms(),
            )
            self._latest = snapshot
            return snapshot

        detections, error = self._detect(array)
        snapshot = self._build(detections, role=role, simulated=simulated,
                               captured_ms=timestamp_ms, error=error)
        self._last_error = error
        self._cache(snapshot, timestamp_ms)
        self._latest = snapshot
        return snapshot

    def _cache(self, snapshot: SceneSnapshot, timestamp_ms: int) -> None:
        self._cached = snapshot
        self._cached_ts = timestamp_ms
        self._cached_at = time.monotonic()
        if timestamp_ms and (self._newest_ts is None or timestamp_ms > self._newest_ts):
            self._newest_ts = timestamp_ms
        if timestamp_ms:
            aged = replace(snapshot, frame_age_ms=self._age_of(timestamp_ms))
            self._cached = aged
            self._latest = aged

    def _should_reuse(self, timestamp_ms: int) -> bool:
        """Whether the last inference still answers this frame.

        A caller that knows when the frame was captured is answered exactly: the
        same timestamp is the same picture. A caller that does not (`tiers.py`
        hands over whatever the shared stream last grabbed, with no clock of its
        own) is answered by the wall clock, which is the only honest measure of how
        late that picture is - and it is the reason a second question in the same
        breath costs no inference.
        """
        if not timestamp_ms:
            age_ms = (time.monotonic() - self._cached_at) * 1000.0
            # A window of zero means "never reuse", and must not be satisfied by an
            # ask that lands inside the same clock tick as the inference.
            return self._cache_max_age_ms > 0 and age_ms <= self._cache_max_age_ms
        if timestamp_ms == self._cached_ts:
            return True
        if self._newest_ts and (self._newest_ts - timestamp_ms) > self._cache_max_age_ms:
            return True  # a late frame older than the window is not worth re-running
        return False

    def _age_of(self, captured_ms: int) -> int:
        if not self._newest_ts or not captured_ms:
            return 0
        return max(0, self._newest_ts - captured_ms)

    def _observed_age_ms(self) -> int:
        """How old the cached inference is, in the only clock we always have."""
        if self._cached is not None and self._cached.captured_ms and self._newest_ts:
            return self._age_of(self._cached.captured_ms)
        return max(0, int((time.monotonic() - self._cached_at) * 1000))

    def _detect(self, array: Any) -> tuple[list[Detection], str]:
        """One inference. A throwing detector is reported as a failed tool.

        Swallowing the exception and returning an empty list would make "the model
        crashed" speak as "the bench is empty", and an empty bench is a fact about
        the room that nobody measured.
        """
        try:
            detections = list(self._detector.detect(array))
        except Exception as exc:  # noqa: BLE001 - a failing detector is a fact to report
            return [], f"{type(exc).__name__}: {exc}"
        try:
            from app.perception.vision.basic_objects import detect_simple_objects

            sim = getattr(detections[0], "simulated", False) if detections else False
            simple_dets = detect_simple_objects(array, simulated=sim)
            for sd in simple_dets:
                existing = next((d for d in detections if d.class_id == sd.class_id), None)
                if existing is not None:
                    if sd.confidence > existing.confidence:
                        existing.confidence = sd.confidence
                        existing.x_min, existing.y_min = sd.x_min, sd.y_min
                        existing.x_max, existing.y_max = sd.x_max, sd.y_max
                else:
                    detections.append(sd)
        except Exception:
            pass
        return self._tracker.update(detections), ""

    def _build(
        self, detections: list[Detection], *, role: str, simulated: bool,
        captured_ms: int, error: str = ""
    ) -> SceneSnapshot:
        # Surest first, then a distinct id per moving object so two sightings of
        # the same thing never become two counts; a detection with no id is its own
        # one sighting.
        items = self._dedup(detections)
        sure = [item for item in items
                if item.confidence >= self._speak_confidence]

        if error:
            reason = "detector-failed"
        elif not detections:
            reason = "simulated" if simulated else "empty"
        elif not sure:
            reason = "simulated" if simulated else "low-confidence"
        else:
            reason = "simulated" if simulated else "ok"

        if reason == "simulated":
            summary = _SIMULATED_SUMMARY
        elif reason == "detector-failed":
            summary = _FAILED_SUMMARY
        elif reason == "ok":
            summary = _summary_for(self._ordered_names(sure))
        else:
            summary = _EMPTY_SUMMARY

        confidence = max((item.confidence for item in items), default=0.0)
        return SceneSnapshot(
            items=tuple(items), counts=self._counts(sure), summary=summary,
            camera=role, simulated=simulated, captured_ms=captured_ms,
            frame_age_ms=0, confidence=confidence, reason=reason, stale=False,
        )

    def _dedup(self, gated: list[Detection]) -> list[AwarenessItem]:
        ranked = sorted(gated, key=lambda d: -d.confidence)
        seen_ids: set[int] = set()
        items: list[AwarenessItem] = []
        for det in ranked:
            if det.track_id is not None:
                if det.track_id in seen_ids:
                    continue
                seen_ids.add(det.track_id)
            items.append(self._to_item(det))
            if len(items) >= self._max_items:
                break
        return items

    @staticmethod
    def _to_item(det: Detection) -> AwarenessItem:
        cx, cy = det.center()
        return AwarenessItem(
            name=det.class_id, confidence=det.confidence, box=det.box(),
            center=(cx, cy), side=_side(cx), height=_height(cy),
            track_id=det.track_id,
        )

    @staticmethod
    def _counts(items: list[AwarenessItem]) -> dict[str, int]:
        counts: dict[str, int] = {}
        for item in items:
            counts[item.name] = counts.get(item.name, 0) + 1
        return counts

    @staticmethod
    def _ordered_names(items: list[AwarenessItem]) -> list[str]:
        names: list[str] = []
        for item in items:  # already surest first from `_dedup`
            if item.name not in names:
                names.append(item.name)
        return names


__all__ = ["AwarenessItem", "ObjectAwareness", "SceneSnapshot"]
