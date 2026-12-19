"""Goal seeking: what one awareness pass says about a thing someone asked for.

Why this exists: `awareness.py` turns a frame into names, boxes, positions and
counts, and the voice tiers answer questions about that snapshot. A driving
question is the mirror image - it starts from a wanted thing ("find the bottle",
"go to the chair") and needs three answers the snapshot does not hand over
directly: is that thing in view at all, how far off the middle of my view does it
sit, and is this picture still worth acting on. This module is that read.

It is a *reading*, not a controller. `align` is a label ("turn left", "centred",
"not visible") for a deterministic caller to turn into a `UserIntent`; there is no
motor value, no velocity, and no frame here, and there never will be (AGENTS.md:
`AI agent -> MISSION PLANNER -> DETERMINISTIC CONTROLLER -> SAFETY GATE -> ESP32`).
Nothing in this module grabs a camera or runs inference: a `SceneSnapshot` is
pushed in, so a mission loop can call it as often as it likes and pay nothing when
the scene has not changed - which is the whole reason the awareness cache exists.

The honesty rules, stated where they can be enforced rather than remembered:

- A frame offset is not an angle. Boxes are normalised to the picture, the camera
  has no calibrated field of view on this board, so `offset_x` is a fraction of the
  frame width and `angle_claim` is False. A caller that turns this into a heading
  is making an assumption this module cannot verify, and says so.
- No distance is ever reported. One monocular box gives an apparent size, not
  metres; `apparent_size` is the fraction of the frame the box covers and nothing
  more.
- A sighting the model is not sure about is not a sighting. Only an item at or
  above the caller's speaking gate is `seen`; a below-gate box is reported as
  `low-confidence` so the caller hedges instead of steering toward a guess.
- A stale, simulated or failed look is never actionable. `actionable` is False for
  all three, and `reason` carries which one it was, so "I did not get a look at
  all" can never be spoken as "there is nothing here".

Perception only: no motor path.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.perception.vision.awareness import SceneSnapshot

# How far off the middle of the view a thing has to sit before getting it centred
# means turning. Boxes are normalised, so the frame spans -0.5 to 0.5 about the
# centre; a little under a quarter of the way to the edge is the point past which
# "roughly ahead of me" stops being a true thing to say.
CENTRE_DEADBAND = 0.12

# The alignment labels this layer may emit. They are names of intents, not commands.
ALIGN_CENTRED = "centred"
ALIGN_LEFT = "turn left"
ALIGN_RIGHT = "turn right"
ALIGN_NOTHING = "not visible"
ALIGN_BLIND = "cannot act"

# Every reason a read can carry, in the order the checks are made. `not-a-class`
# and `no-snapshot` are about this layer's inputs; the rest are the snapshot's own
# reasons, passed through rather than renamed, so a caller that already explained
# `detector-failed` to the operator does not have to re-derive it here.


@dataclass(frozen=True)
class GoalRead:
    """One asked-for thing, and what the newest honest look says about it."""

    word: str
    class_name: str
    seen: bool
    align: str
    reason: str
    offset_x: float = 0.0
    offset_y: float = 0.0
    side: str = ""
    height: str = ""
    confidence: float = 0.0
    apparent_size: float = 0.0
    track_id: int | None = None
    stale: bool = False
    # Whether this read came out of the awareness cache instead of a fresh
    # inference. A cache hit inside the speaking window is still a current answer,
    # so it is reported here rather than being folded into `stale`.
    from_cache: bool = False
    simulated: bool = False
    camera: str = ""
    frame_age_ms: int = 0

    @property
    def actionable(self) -> bool:
        """Whether a caller may plan a movement around this reading.

        A thing seen in a stale, simulated or refused look is not a thing worth
        driving toward, and the refusal has to be the one that says which of those
        it was - "I could not see" is not the same sentence as "there is nothing
        there", and only the second one justifies sweeping the room.
        """
        return self.seen and not self.stale and not self.simulated

    @property
    def can_sweep(self) -> bool:
        """Whether not seeing this thing is evidence that it is not in view.

        Two reasons qualify: `not-in-view` (the look worked, the class was not in
        it) and `empty` (the look worked and nothing at all was recognised). False
        whenever the look itself failed or cannot be trusted - a dead detector, a
        low-confidence sighting, a stale or simulated picture - because an empty
        frame from a broken tool would otherwise become a reason to keep turning,
        and then to keep turning forever.
        """
        return (not self.seen and self.reason in ("not-in-view", "empty")
                and not self.stale and not self.simulated)

    def as_dict(self) -> dict[str, Any]:
        return {
            "word": self.word,
            "class": self.class_name,
            "seen": self.seen,
            "align": self.align,
            "reason": self.reason,
            "offset_x": round(self.offset_x, 4),
            "offset_y": round(self.offset_y, 4),
            "side": self.side,
            "height": self.height,
            "confidence": round(self.confidence, 3),
            "apparent_size": round(self.apparent_size, 4),
            "track_id": self.track_id,
            "stale": self.stale,
            "from_cache": self.from_cache,
            "simulated": self.simulated,
            "camera": self.camera,
            "frame_age_ms": self.frame_age_ms,
            "actionable": self.actionable,
            # Stated so no caller can mistake a frame fraction for a bearing.
            "angle_claim": False,
            "distance_claim": False,
        }


def _box_area(box: tuple[float, float, float, float]) -> float:
    x0, y0, x1, y1 = box
    return max(0.0, x1 - x0) * max(0.0, y1 - y0)


def _align_for(offset_x: float, deadband: float) -> str:
    if abs(offset_x) <= abs(deadband):
        return ALIGN_CENTRED
    return ALIGN_LEFT if offset_x < 0 else ALIGN_RIGHT


def read_goal(
    snapshot: SceneSnapshot | None,
    word: str,
    class_name: str | None,
    *,
    centre_deadband: float = CENTRE_DEADBAND,
    min_confidence: float = 0.0,
    max_age_ms: int | None = None,
) -> GoalRead:
    """Reduce one snapshot to "is the thing I was asked for in view, and where".

    `class_name` is what the caller's vocabulary says this detector would actually
    emit for `word` - None means the model can never produce that label, which is
    a fact about the deployed classes and not a failed sighting. Passing it in
    rather than resolving it here keeps the synonym table in one place (`tiers.py`)
    and keeps this module free of any model knowledge.

    `min_confidence` has to be supplied by the caller. A snapshot carries every box
    the detector measured, gate and below-gate alike - its `counts`, `names` and
    summary are the gated view, its `items` are not - so a goal read that took
    `find()` at face value would drive toward a 0.3 guess. Pass the speaking gate
    the voice tiers use and a weak box becomes `low-confidence`, not a sighting.

    `max_age_ms` separates two things the snapshot labels with one flag. Awareness
    answers a second question in the same breath from its cache and marks that read
    `stale`, because no new frame was run - a cache hit inside the window is still a
    current answer, and treating it as out of date would make every repeated ask
    unactionable. Give it the cache window and a read is only stale when the picture
    is genuinely older than that, measured in wall-clock milliseconds; the cache hit
    itself is still reported, as `from_cache`.
    """
    word = str(word or "").strip().lower()
    if snapshot is None:
        return GoalRead(word, "", False, ALIGN_BLIND, "no-snapshot")
    too_old = (snapshot.stale and max_age_ms is not None
               and snapshot.frame_age_ms > max_age_ms)
    facts = {
        "stale": bool(too_old), "from_cache": bool(snapshot.stale),
        "simulated": snapshot.simulated, "camera": snapshot.camera,
        "frame_age_ms": snapshot.frame_age_ms,
    }
    if not class_name:
        # Never `not-in-view`: the robot has not looked for an impossible label,
        # and a caller that sweeps the room after this is turning for nothing.
        return GoalRead(word, "", False, ALIGN_BLIND, "not-a-class", **facts)

    name = str(class_name).strip().lower()
    item = snapshot.find(name)
    if item is None:
        try:
            from app.perception.vision.basic_objects import get_object_proxies

            for proxy in get_object_proxies(name):
                item = snapshot.find(proxy)
                if item is not None:
                    break
        except Exception:
            pass
    if item is None:
        reason = snapshot.reason or "empty"
        if reason in ("ok", "low-confidence"):
            # A look that succeeded and did not contain this class is an absence.
            # `low-confidence` is that same absence wearing another word: it is the
            # snapshot's verdict on the classes it *did* see weakly, and inheriting
            # it made "find the bottle" hedge over a sighting scoring 0.00.
            reason = "not-in-view"
        return GoalRead(word, name, False, ALIGN_NOTHING, reason, **facts)
    if item.confidence < float(min_confidence):
        # Seen, but not sure enough to be called a sighting: this is the snapshot's
        # `low-confidence` answer to the same question, not an absence.
        return GoalRead(word, name, False, ALIGN_NOTHING, "low-confidence",
                        confidence=item.confidence, **facts)

    offset_x, offset_y = item.center[0] - 0.5, item.center[1] - 0.5
    return GoalRead(
        word, name, True, _align_for(offset_x, centre_deadband),
        # The reason stays the snapshot's own: a confident sighting of a stale
        # picture has to say it is stale even though the box is real.
        snapshot.reason or "ok",
        offset_x=offset_x, offset_y=offset_y, side=item.side, height=item.height,
        confidence=item.confidence, apparent_size=_box_area(item.box),
        track_id=item.track_id, **facts,
    )


__all__ = [
    "ALIGN_BLIND",
    "ALIGN_CENTRED",
    "ALIGN_LEFT",
    "ALIGN_NOTHING",
    "ALIGN_RIGHT",
    "CENTRE_DEADBAND",
    "GoalRead",
    "read_goal",
]
