"""Silhouettes cut from what the eye saw when nothing was in shot.

Colour is dead on this camera. Measured 2026-10-19 against a real hand held over
the bench the CSI eye looks at: the hand sits at Cr-Cb about -8.8 while the bench
sits at +4.5 and the paper on it at +12.6, so the hand is *cooler* than the things
behind it and no YCrCb skin band (Cr 135..180) can contain both. A grey-world white
balance cannot help either, and that is provable rather than a guess: a white
balance is a per-channel scale, so it preserves the ordering of hand-versus-bench
chroma, and a band that misses the bench cannot be made to catch the hand. Relative
chroma and plain brightness were both tried on the same frames and both lit up the
wall behind the bench - the grey-world version reported "4 fingers" that were
counted on the wall. The full record is in `hands.py` and
`logs/{chroma_rects,relative_chroma,luma_segment,wb_where}.py`.

What does work is time. `mask = |frame - background| > 18` cut a complete, clean
hand out of every frame of a 218-frame shoot at the CSI eye, including all five
digits spread, and produced nothing at all on the 73 frames with nobody in shot.
The background was the per-pixel median of the handless frames, which a labeller
chose. This module chooses them itself, which is the whole content of the design:

- a frame only contributes to the background when it shows little movement, so a
  hand can never be learned into the scene the next hand is measured against. This
  is exactly why MOG2 failed here (measured: it absorbed a held-up hand down to a
  0.028-0.048 mask area against the median's 0.09-0.15) - it updates unconditionally;
- the bootstrap is the median of the first frames, taken from a bench that is
  assumed empty because the service boots to nobody standing over it;
- a frame that differs from the background over more than a third of the image is
  not a hand, it is a different scene (a light switched on, the camera bumped), so
  the background is replaced and the old one is not used to claim anything.

Perception only; no motor path (AGENTS.md). Feeds `hands.MotionFingerCounter`.
"""

from __future__ import annotations

from typing import Any

# Measured on the 2026-10-19 corpus; see `logs/hand_sequence.py` for the shoot.
THRESHOLD = 18.0  # max channel difference that makes a pixel "different"
CLEAN_FRACTION = 0.03  # at or below this much movement the frame is background material
SCENE_CHANGE_FRACTION = 0.35  # above this the scene itself changed, not a hand
BOOTSTRAP_FRAMES = 8  # frames needed before a background is worth trusting
BOOTSTRAP_AGREEMENT = 4.0  # how much the bootstrap frames must agree (the shoot's own check)
ALPHA = 0.25  # how fast the background follows drift it has accepted
MAX_SIDE = 320  # counting resolution, the same one `hands.FingerCounter` uses

NO_BACKGROUND = "no-background"


class MotionSegmenter:
    """A long-lived background model for one camera role.

    Feed every frame the eye produces with `update()`, ask for a silhouette with
    `silhouette()`. Neither ever raises: a frame that cannot be interpreted is a
    missing perception, reported as one, and never a hardware failure (AGENTS.md
    rule 2 keeps those two apart).

    The model is per-pixel, so it belongs to exactly one camera. Feeding it frames
    from another role, or at another size, discards it rather than mixing two
    scenes into a background that describes neither.
    """

    def __init__(
        self,
        *,
        max_side: int = MAX_SIDE,
        threshold: float = THRESHOLD,
        clean_fraction: float = CLEAN_FRACTION,
        scene_change_fraction: float = SCENE_CHANGE_FRACTION,
        bootstrap_frames: int = BOOTSTRAP_FRAMES,
        bootstrap_agreement: float = BOOTSTRAP_AGREEMENT,
        alpha: float = ALPHA,
    ) -> None:
        self.max_side = int(max_side)
        self.threshold = float(threshold)
        self.clean_fraction = float(clean_fraction)
        self.scene_change_fraction = float(scene_change_fraction)
        self.bootstrap_frames = max(2, int(bootstrap_frames))
        self.bootstrap_agreement = float(bootstrap_agreement)
        self.alpha = float(alpha)
        self._background: Any = None
        self._candidates: list[Any] = []
        self.frames_seen = 0
        self.movement_fraction: float | None = None
        self.scene_changes = 0
        self.reason = "no-frames"

    # -- feeding -------------------------------------------------------------

    def update(self, array, *, simulated: bool = False) -> bool:
        """Learn from one frame. True when it contains a moving silhouette."""
        mask, reason = self._process(array, simulated=simulated)
        return mask is not None and bool(mask.any()) and reason == "ok"

    def silhouette(self, array, *, simulated: bool = False):
        """(mask | None, reason) for one frame - the shape this eye sees moving."""
        return self._process(array, simulated=simulated)

    @property
    def ready(self) -> bool:
        return self._background is not None

    # -- internals -----------------------------------------------------------

    def _small(self, array):
        import numpy as np

        from app.perception.vision.preprocess import downsample

        arr = np.asarray(array)
        if arr.ndim != 3 or arr.shape[2] < 3:
            return None
        return downsample(arr, self.max_side).astype(np.float32)

    def _process(self, array, *, simulated: bool):
        import numpy as np

        from app.perception.vision.hands import _clean

        if array is None or getattr(array, "size", 0) == 0:
            self.reason = "no-frame"
            return None, self.reason
        if simulated:
            # A synthesised frame is not the bench. Learning from one would put a
            # picture of a bench into the model of the bench.
            self.reason = "simulated"
            return None, self.reason
        frame = self._small(array)
        if frame is None:
            self.reason = "no-frame"
            return None, self.reason
        self.frames_seen += 1

        if self._background is not None and frame.shape != self._background.shape:
            self._reset()
        if self._background is None and not self._learn(frame):
            # `_learn` has already said why there is nothing to compare against
            # yet: too few frames, or frames that disagree because something was
            # moving in them.
            return None, self.reason

        diff = np.abs(frame - self._background).max(axis=2)
        mask = _clean(diff > self.threshold)
        self.movement_fraction = float(mask.mean())
        if self.movement_fraction > self.scene_change_fraction:
            # Not a hand: the scene itself moved. Keep the truth that something
            # changed, and rebuild from here rather than measure against a bench
            # that is no longer there.
            self.scene_changes += 1
            self._background = frame.copy()
            self.reason = "scene-change"
            return None, self.reason
        if self.movement_fraction <= self.clean_fraction:
            follow = ~mask
            self._background[follow] += self.alpha * (frame[follow] - self._background[follow])
        self.reason = "ok"
        return mask, self.reason

    def _learn(self, frame) -> bool:
        """Accumulate bootstrap frames; True once a background exists."""
        import numpy as np

        self._candidates.append(frame)
        if len(self._candidates) < self.bootstrap_frames:
            self.reason = NO_BACKGROUND
            return False
        stack = np.stack(self._candidates)
        median = np.median(stack, axis=0)
        # The shoot checked its own handless frames this way before scoring anything:
        # if the candidate frames disagree by more than a few grey levels, someone
        # was in shot, and their body must not become the empty bench.
        worst = float(np.abs(stack - median).mean(axis=(1, 2)).max())
        if worst > self.bootstrap_agreement:
            self._candidates = self._candidates[1:]
            self.reason = "bootstrap-disagrees"
            return False
        self._background = median.astype(np.float32)
        self._candidates = []
        return True

    def _reset(self) -> None:
        self._background = None
        self._candidates = []
        self.movement_fraction = None

    # -- reporting -----------------------------------------------------------

    def status(self) -> dict[str, Any]:
        """What the model knows, for the screen and the log. Learns nothing."""
        return {
            "ready": self.ready,
            "frames_seen": self.frames_seen,
            "learning_from": len(self._candidates),
            "needs": self.bootstrap_frames,
            "movement_fraction": (
                None if self.movement_fraction is None
                else round(self.movement_fraction, 4)
            ),
            "scene_changes": self.scene_changes,
            "reason": self.reason,
        }


__all__ = ["MotionSegmenter", "NO_BACKGROUND"]
