"""Count raised fingers from hand landmarks, once something provides them.

Why this is separate from `hands.py`: the deployed fast path is a skin silhouette
and can only count protrusions above a palm line, so it cannot tell one hand from
two, and it says "I see N fingers" whether or not a second hand is in frame. A
landmark model answers the same question from 21 points per hand, which is the
difference between a guess about a blob and a measurement of a joint.

This module deliberately contains no model and no import of MediaPipe. It is pure
geometry over points, so it can be unit-tested on any host, and so the decision
about which landmark backend to install is made where it belongs - in a config
file and a bench measurement - not in an import statement buried in the tier.

Nothing in the robot asks it for a count yet. Measured 2026-10-16: no MediaPipe
build runs on this Pi 4B (its CPU has no `aes`, see `hands.py`), so the only
consumer today is `scripts/vision_hands_probe.py`, and on this board that probe
reports the landmark column as NOT RUN. The rule is written and tested now so that
the day a backend exists - an ONNX landmark model, or a board whose CPU has AES -
the counting arithmetic is not the thing being invented under time pressure.

The landmark order is the MediaPipe Hands convention (21 points, index 0 = wrist,
tips at 4/8/12/16/20). Points may be (x, y) or (x, y, z) in any consistent unit;
normalised image coordinates are what the models emit.

Honest limits of this rule, in order of how often they bite:
- A finger aimed at the camera foreshortens, so its tip is not farther from the
  wrist than its knuckle, and it is counted down. Landmark models hit this too.
- The threshold is a ratio, not a learned cutoff, and has never been tuned on this
  board's cameras. Until the bench corpus says otherwise it is a hypothesis.
- A partially out-of-frame hand still yields landmarks, sometimes confidently
  wrong; this module reports what it is given and cannot detect that itself.
- Nothing here claims a hand exists. That is the backend's job, and an empty list
  is reported as no hand, never as zero fingers.

Perception only; no motor path (AGENTS.md).
"""

from __future__ import annotations

from dataclasses import dataclass

WRIST = 0
# Fingers in natural counting order: thumb, index, middle, ring, pinky.
_FINGERS = (
    ("thumb", 4, 2),
    ("index", 8, 6),
    ("middle", 12, 10),
    ("ring", 16, 14),
    ("pinky", 20, 18),
)
# A tip this much farther from the wrist than its own knuckle is stretched out.
# 1.0 would be the boundary and reads a curled finger's noise as an extension.
EXTENDED_RATIO = 1.25


@dataclass
class LandmarkRead:
    """What the landmarks said, with the reason attached."""

    hands: int
    fingers: int | None
    per_hand: list[int]
    confident: bool
    reason: str
    simulated: bool = False

    def spoken(self) -> str:
        if not self.hands:
            return ("I cannot see a hand." if self.reason == "no-hand"
                    else "I cannot get a reliable finger count from that.")
        if self.reason == "multiple-hands":
            counts = " and ".join(str(value) for value in self.per_hand)
            return (f"I see {self.hands} hands, with {counts} fingers raised, so "
                    "I have no single number for you.")
        if self.fingers is None:
            return "I cannot get a reliable finger count from that."
        return f"I see {self.fingers} fingers."


def _distance(a, b) -> float:
    # Fewer coordinates on one point than the other is a malformed landmark set,
    # and comparing the dimensions both have is truer than raising inside a
    # spoken question.
    shared = min(len(a), len(b))
    return sum((float(a[k]) - float(b[k])) ** 2 for k in range(shared)) ** 0.5


def extended_fingers(landmarks, *, ratio: float = EXTENDED_RATIO) -> int:
    """How many fingers are stretched out in one hand's 21 landmarks.

    Each finger is judged only against its own knuckle, so a tilted wrist or a
    hand at any distance in the frame shifts both measurements together instead
    of breaking the comparison.
    """
    if landmarks is None or len(landmarks) < 21:
        return 0
    wrist = landmarks[WRIST]
    count = 0
    for _name, tip, knuckle in _FINGERS:
        tip_reach = _distance(landmarks[tip], wrist)
        knuckle_reach = _distance(landmarks[knuckle], wrist)
        if knuckle_reach > 0 and tip_reach > knuckle_reach * ratio:
            count += 1
    return count


def read_hands(hands: list[list], *, simulated: bool = False) -> LandmarkRead:
    """Collapse one frame's landmark set (a list of hands) into an answer.

    One hand is counted in fingers; several are reported as hands with their own
    counts, because "I see 7 fingers" from two hands would be a number nobody
    asked for and nobody can check.
    """
    hands = [hand for hand in (hands or []) if hand]
    if not hands:
        return LandmarkRead(0, None, [], False, "no-hand", simulated)
    if any(len(hand) < 21 for hand in hands):
        # A truncated landmark set is a broken measurement, not a fist. Reading
        # the missing fingers as curled ones would turn a model fault into a
        # confident number, which is the one thing this tier may not do.
        return LandmarkRead(len(hands), None, [], False, "incomplete-landmarks",
                            simulated)
    counts = [extended_fingers(hand) for hand in hands]
    if len(counts) > 1:
        # Two hands in frame is not one number, and totalling them would be the
        # silhouette path's mistake all over again.
        return LandmarkRead(len(counts), None, counts, True, "multiple-hands",
                            simulated)
    return LandmarkRead(1, counts[0], counts, True, "ok", simulated)


__all__ = ["EXTENDED_RATIO", "LandmarkRead", "extended_fingers", "read_hands"]
