"""Hand and finger counting without a hand-landmark model.

This board has no landmark model: the deployed fast path is classical geometry in
plain numpy - a skin mask, the widest skin row as the palm line, and how many
separate protrusions rise above it. (Measured 2026-10-16, on this board, in an
isolated directory: MediaPipe 1.1.1 and 1.0.0 both install and import on this Pi's
CPython 3.13, and both then kill the interpreter the moment a landmarker session is
built - `FATAL ERROR: This binary was compiled with aes enabled, but this feature is
not available on this processor`. This BCM2711 Cortex-A72 reports
`fp asimd evtstrm crc32 cpuid`, with no `aes`, and piwheels has no MediaPipe build
at all. So it is a platform block, not a packaging choice, and the silhouette path
is what this hardware can actually run. See `scripts/vision_hands_probe.py`.)

The honest limits, stated here so no caller forgets them:
- On the CSI eye the skin mask is not merely imperfect, it is empty: the hand is
  cooler in chroma than the bench it is held over, so no YCrCb skin band contains
  both. `motion.py` is the segmentation that measurably works there, and
  `MotionFingerCounter` is the counter that uses it. Everything below this line
  about skin is what the colour path does, which is not what the tier should do.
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
            if self.reason == "no-background":
                # Not a failure to see: there is nothing to compare this frame to
                # yet. Saying "I cannot see a hand" here would be a claim about
                # the bench, and it would be untrue.
                return "I have not seen this place empty enough to compare against."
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

    def mask(self, array):
        """The silhouette this frame reduces to, at counting resolution.

        A silhouette does not need 640x480: at 320x240 the mask costs a quarter
        of the time (measured 98 ms -> 26 ms on the Pi) and fingers stay wide
        enough to separate.
        """
        from app.perception.vision.preprocess import downsample

        return skin_mask(downsample(array, self.max_side))

    def count(self, array, *, simulated: bool = False) -> tuple[int | None, str]:
        """One frame's verdict from one geometry. Overridden to change geometry."""
        return raw_finger_count(
            self.mask(array),
            min_area_fraction=self.min_area_fraction,
            min_support_rows=self.min_support_rows,
        )

    def observe(self, array, *, simulated: bool = False) -> HandRead:
        if array is None or getattr(array, "size", 0) == 0:
            self._history.append((None, "no-frame"))
            return self.reading(simulated=simulated)
        self._history.append(self.count(array, simulated=simulated))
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


class DefectFingerCounter(FingerCounter):
    """The same frame agreement, fed by convexity defects instead of row runs.

    Only `count()` changes, so a bench can run both counters over identical
    frames and attribute any difference to the geometry rather than to the
    smoothing. `evidence` holds the last frame's numbers - solidity, radius,
    accepted valleys and the tips between them - because a count without its
    reason is the thing this project keeps getting told not to publish.

    Measured 2026-10-19 against 218 real frames of a hand at the CSI eye: 105
    spoken counts of which 101 were right, and silence on all 73 handless frames,
    where the shipped row profile says "two" for any hand whatever the number of
    fingers. That is the comparison that was missing; see `defects.py` for what it
    decided. It still does not own the tier on its own, because the silhouette it
    is handed matters more than the geometry: see `MotionFingerCounter`.
    """

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.evidence = None

    def count(self, array, *, simulated: bool = False) -> tuple[int | None, str]:
        from app.perception.vision.defects import count_fingers

        self.evidence = count_fingers(self.mask(array))
        return self.evidence.fingers, self.evidence.reason


class MotionFingerCounter(DefectFingerCounter):
    """Defect geometry over a silhouette cut from the scene's own past.

    One input changes: the mask comes from `motion.MotionSegmenter` rather than
    from a colour rule, which is the only difference that has ever made this
    hardware see a hand at all (see `motion.py` for why every chroma rule
    failed). The segmenter has to be fed continuously, so this counter is only as
    good as the frames the stream has been giving it: before the eye has seen the
    scene empty it answers `None` with "no-background", which the tier must speak
    as "I have not seen this bench empty enough to tell" and never as "I cannot
    see a hand".
    """

    def __init__(self, segmenter=None, **kwargs) -> None:
        super().__init__(**kwargs)
        if segmenter is None:
            from app.perception.vision.motion import MotionSegmenter

            segmenter = MotionSegmenter(max_side=self.max_side)
        self.segmenter = segmenter

    def count(self, array, *, simulated: bool = False) -> tuple[int | None, str]:
        from app.perception.vision.defects import count_fingers

        mask, reason = self.segmenter.silhouette(array, simulated=simulated)
        if mask is None:
            self.evidence = None
            return None, reason
        self.evidence = count_fingers(mask)
        return self.evidence.fingers, self.evidence.reason

    def reset(self) -> None:
        # Only the votes are forgotten. The background is a fact about the scene,
        # not about this question, and clearing it would make every new question
        # start blind.
        self._history.clear()


__all__ = [
    "HandRead",
    "DefectFingerCounter",
    "FingerCounter",
    "MotionFingerCounter",
    "finger_profile",
    "raw_finger_count",
    "row_runs",
    "skin_mask",
]
