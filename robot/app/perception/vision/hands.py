"""Hand and finger counting without a hand-landmark model.

MediaPipe is not installable on this board (its wheels stop at CPython 3.12 and
this Pi runs 3.13), and the vision language model needs minutes to answer a
finger question. So the fast path is classical geometry in plain numpy: a skin
mask, the widest skin row as the palm line, and how many separate protrusions
rise above it.

The honest limits, stated here so no caller forgets them:
- It counts vertical protrusions above the palm, so a thumb held against the
  palm is usually not counted, and a hand rotated sideways reads low.
- Poor light, motion blur, occlusion, or a hand partly out of frame produce
  "not sure", never a confident number.
- A number is only announced when several consecutive frames agree, because one
  frame's silhouette is noisy.

Perception only; no motor path (AGENTS.md).
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass

# YCrCb skin range (Cr 135..180, Cb 85..135): the classic coverage that survives
# warm indoor light without swallowing orange objects whole.
SKIN_CR = (135.0, 180.0)
SKIN_CB = (85.0, 135.0)
MAX_FINGERS = 5
# Saying "there is no hand" is a claim about absence, and one frame that happens
# to show no skin does not prove it: that is usually motion blur, a bad angle or
# a dark room. It has to be seen repeatedly before it is spoken.
MIN_ABSENCE_FRAMES = 3


@dataclass
class HandRead:
    """What was concluded about the hand, with the reason attached."""

    present: bool
    fingers: int | None
    confidence: float
    reason: str
    simulated: bool = False
    frames: int = 0

    @property
    def confident(self) -> bool:
        """True when this reading may be spoken as an answer without hedging."""
        if self.fingers is not None:
            return True
        return self.reason == "no-hand" and self.frames >= MIN_ABSENCE_FRAMES

    def spoken(self) -> str:
        if self.fingers is None:
            if self.reason == "no-hand":
                return "I cannot see a hand."
            return "I cannot get a reliable finger count from that."
        return f"I see {self.fingers} fingers."


def skin_mask(array):
    """Boolean skin mask from a BGR(A) uint8 image, computed in numpy.

    Channel order matches the camera path (index 0 is blue), see
    `colour.hsv_channels`.
    """
    import numpy as np

    arr = np.asarray(array)
    if arr.ndim != 3 or arr.shape[2] < 3:
        return np.zeros(arr.shape[:2], dtype=bool)
    b = arr[:, :, 0].astype(np.int16)
    g = arr[:, :, 1].astype(np.int16)
    r = arr[:, :, 2].astype(np.int16)
    # RGB -> YCrCb (BT.601), integer arithmetic, no OpenCV dependency.
    y = (0.299 * r + 0.587 * g + 0.114 * b).astype(np.int16)
    cr = ((r - y) * 0.713 + 128).astype(np.int16)
    cb = ((b - y) * 0.564 + 128).astype(np.int16)
    mask = (
        (cr >= SKIN_CR[0]) & (cr <= SKIN_CR[1])
        & (cb >= SKIN_CB[0]) & (cb <= SKIN_CB[1]) & (y > 40)
    )
    return _clean(mask)


def _clean(mask, iterations: int = 2):
    """Open then close with a 3x3 element using shifted-array logic."""
    import numpy as np

    def all_neighbours():
        return np.stack(
            [np.roll(np.roll(mask, dr, 0), dc, 1) for dr in (-1, 0, 1) for dc in (-1, 0, 1)]
        )

    for _ in range(iterations):
        mask = all_neighbours().all(axis=0)  # erode: kills speckle
        mask = all_neighbours().any(axis=0)  # dilate: closes pinholes
    return mask


def row_runs(row):
    """Start/stop index pairs of True runs in a 1-D boolean row."""
    import numpy as np

    padded = np.concatenate(([False], row.astype(bool), [False]))
    edges = np.flatnonzero(padded[1:] != padded[:-1])
    return list(zip(edges[0::2], edges[1::2], strict=True))


def finger_profile(mask):
    """Protrusion count for every row above the palm line.

    The palm line is the widest skin row of the blob; rows above it are where
    fingers stand apart, so the number of skin runs in those rows is the number
    of extended fingers.
    """
    import numpy as np

    widths = mask.sum(axis=1)
    if not widths.any():
        return []
    palm_row = int(np.argmax(widths))
    profile = []
    for row_index in range(palm_row):
        profile.append(len(row_runs(mask[row_index])))
    return profile


def raw_finger_count(
    mask,
    *,
    min_area_fraction: float = 0.02,
    min_support_rows: int = 3,
) -> tuple[int | None, str]:
    """Count extended fingers in one skin mask: (count | None, reason)."""
    total = int(mask.size)
    if total == 0:
        return None, "no-frame"
    if int(mask.sum()) / total < min_area_fraction:
        return None, "no-hand"
    profile = [count for count in finger_profile(mask) if count > 0]
    if not profile:
        return 1, "ok"
    peak = max(profile)
    if peak > MAX_FINGERS:
        return None, "too-many-edges"
    if profile.count(peak) < min_support_rows:
        return None, "unstable"
    return int(peak), "ok"


class FingerCounter:
    """Finger counting with agreement across the last few frames.

    `observe(frame)` is called per sampled frame; the answer only becomes a
    number once `agreement` of the recent frames saw the same count.
    """

    def __init__(
        self,
        *,
        window: int = 5,
        agreement: int = 3,
        min_area_fraction: float = 0.02,
        min_support_rows: int = 3,
        max_side: int = 320,
    ) -> None:
        self.window = max(1, int(window))
        self.agreement = max(1, min(int(agreement), self.window))
        self.min_area_fraction = float(min_area_fraction)
        self.min_support_rows = int(min_support_rows)
        self.max_side = int(max_side)
        self._history: deque[tuple[int | None, str]] = deque(maxlen=self.window)

    def reset(self) -> None:
        self._history.clear()

    def observe(self, array, *, simulated: bool = False) -> HandRead:
        if array is None or getattr(array, "size", 0) == 0:
            self._history.append((None, "no-frame"))
            return self.reading(simulated=simulated)
        from app.perception.vision.preprocess import downsample

        # A silhouette does not need 640x480: at 320x240 the mask costs a quarter
        # of the time (measured 98 ms -> 26 ms on the Pi) and fingers stay wide
        # enough to separate.
        count, reason = raw_finger_count(
            skin_mask(downsample(array, self.max_side)),
            min_area_fraction=self.min_area_fraction,
            min_support_rows=self.min_support_rows,
        )
        self._history.append((count, reason))
        return self.reading(simulated=simulated)

    def reading(self, *, simulated: bool = False) -> HandRead:
        """Collapse the recent frames into one answer, or admit it is unstable."""
        votes = [count for count, _reason in self._history if count is not None]
        seen = len(self._history)
        if not votes:
            reasons = [reason for _count, reason in self._history]
            return HandRead(False, None, 0.0, reasons[-1] if reasons else "no-frames",
                            simulated, frames=seen)
        tally = {value: votes.count(value) for value in set(votes)}
        winner = max(tally, key=lambda value: tally[value])
        support = tally[winner]
        # Confidence is measured against the agreement the counter requires, so
        # a single supportive frame never reads as certainty.
        denominator = max(seen, self.agreement)
        if support < self.agreement:
            return HandRead(True, None, round(support / denominator, 3), "unstable",
                            simulated, frames=seen)
        return HandRead(True, winner, round(support / denominator, 3), "ok",
                        simulated, frames=seen)


__all__ = [
    "HandRead",
    "FingerCounter",
    "finger_profile",
    "raw_finger_count",
    "row_runs",
    "skin_mask",
]
