"""The motion background: what it learns, what it refuses to learn, and what it is.

Nothing here touches a camera. Frames are built from flat colour plus a rectangle,
because the claims being tested are about the *policy* - when a frame may be folded
into the memory of the scene - and a policy test must not depend on light.

The measured basis is the 2026-10-19 shoot behind `logs/hand_sequence.py`: 218 real
frames at the CSI eye, where colour produced no hand at all and a difference against
the median of the handless frames produced a clean silhouette in every one.
"""

from __future__ import annotations

import numpy as np
import pytest

from app.perception.vision.hands import HandRead, MotionFingerCounter
from app.perception.vision.motion import MotionSegmenter

BENCH = 90
SIZE = (240, 320, 3)


def bench_frame(level: int = BENCH) -> np.ndarray:
    return np.full(SIZE, level, dtype=np.uint8)


def hand_frame(rows=range(60, 140), cols=range(120, 200), level: int = 200,
               base: int = BENCH) -> np.ndarray:
    frame = np.full(SIZE, base, dtype=np.uint8)
    frame[np.min(list(rows)):np.max(list(rows)), np.min(list(cols)):np.max(list(cols))] = level
    return frame


@pytest.fixture()
def warm() -> MotionSegmenter:
    """A segmenter that has already seen an empty bench long enough to trust it."""
    segmenter = MotionSegmenter(bootstrap_frames=3)
    for _ in range(3):
        assert segmenter.update(bench_frame()) is False
    assert segmenter.ready
    return segmenter


class TestBootstrap:
    def test_it_will_not_answer_before_it_has_seen_the_scene(self) -> None:
        segmenter = MotionSegmenter(bootstrap_frames=4)
        mask, reason = segmenter.silhouette(bench_frame())
        assert mask is None
        assert reason == "no-background"
        assert segmenter.ready is False

    def test_a_moving_thing_in_the_bootstrap_is_not_the_empty_scene(self) -> None:
        # If someone was standing over the bench for the whole warm-up the model
        # would learn their body as background. The candidate frames disagree, so
        # nothing is learned and the tier keeps refusing.
        segmenter = MotionSegmenter(bootstrap_frames=3)
        for frame in (bench_frame(), hand_frame(), bench_frame(), hand_frame()):
            segmenter.update(frame)
        assert segmenter.ready is False
        assert segmenter.reason == "bootstrap-disagrees"

    def test_simulated_frames_never_become_the_bench(self) -> None:
        segmenter = MotionSegmenter(bootstrap_frames=2)
        for _ in range(6):
            mask, reason = segmenter.silhouette(bench_frame(), simulated=True)
            assert mask is None
            assert reason == "simulated"
        assert segmenter.ready is False


class TestSilhouette:
    def test_a_change_against_the_scene_is_cut_out(self, warm: MotionSegmenter) -> None:
        mask, reason = warm.silhouette(hand_frame())
        assert reason == "ok"
        assert mask.dtype == bool
        assert 0.03 < float(mask.mean()) < 0.35
        assert mask[100, 160]
        assert not mask[10, 10]

    def test_an_unchanged_scene_is_nothing(self, warm: MotionSegmenter) -> None:
        mask, reason = warm.silhouette(bench_frame())
        assert reason == "ok"
        assert not mask.any()

    def test_a_hand_held_still_is_never_learned_away(self, warm: MotionSegmenter) -> None:
        # The measured failure this design exists to avoid: MOG2 absorbed a held-up
        # hand until the silhouette was a twentieth of its true size. Frames that
        # show movement do not update the background at all.
        hand = hand_frame()
        for _ in range(40):
            mask, _reason = warm.silhouette(hand)
        assert float(mask.mean()) > 0.05
        assert warm.ready

    def test_lighting_drift_is_followed_slowly(self, warm: MotionSegmenter) -> None:
        for level in range(BENCH, BENCH + 12, 2):
            warm.update(bench_frame(level))
        mask, _reason = warm.silhouette(bench_frame(BENCH + 12))
        assert float(mask.mean()) < 0.02

    def test_a_different_scene_rebuilds_instead_of_measuring_against_it(self, warm) -> None:
        # A lamp switched on, or the camera bumped: not a hand, and the old bench
        # must not be used to claim anything about the new one.
        mask, reason = warm.silhouette(bench_frame(200))
        assert mask is None
        assert reason == "scene-change"
        assert warm.scene_changes == 1
        after, _reason = warm.silhouette(bench_frame(200))
        assert not after.any()

    def test_a_frame_of_another_shape_discards_the_model(self, warm) -> None:
        # Frames are normalised to the counting side, so a real mismatch is a
        # different shape, not merely a bigger number: 640x360 lands at 320x180.
        other = np.full((360, 640, 3), BENCH, dtype=np.uint8)
        mask, reason = warm.silhouette(other)
        assert mask is None
        assert reason == "no-background"
        assert warm.ready is False

    def test_no_frame_is_no_frame(self, warm) -> None:
        mask, reason = warm.silhouette(None)
        assert mask is None
        assert reason == "no-frame"


class TestReporting:
    def test_status_never_learns_anything(self, warm: MotionSegmenter) -> None:
        before = warm.status()
        assert warm.status() == before
        assert before["ready"] is True
        assert before["reason"] == "ok"


class TestMotionFingerCounter:
    def test_it_says_the_memory_is_missing_not_the_hand(self) -> None:
        # The distinction AGENTS.md rule 2 is about: "I have not compared this to
        # anything yet" must not be spoken as "there is no hand".
        counter = MotionFingerCounter(MotionSegmenter(bootstrap_frames=4))
        read = counter.observe(bench_frame())
        assert isinstance(read, HandRead)
        assert read.fingers is None
        assert read.reason == "no-background"
        assert read.confident is False
        assert "cannot see a hand" not in read.spoken()

    def test_a_still_scene_votes_no_hand_after_three_agreeing_frames(self) -> None:
        counter = MotionFingerCounter(MotionSegmenter(bootstrap_frames=3))
        for _ in range(3):
            counter.observe(bench_frame())
        for _ in range(3):
            read = counter.observe(bench_frame())
        assert read.fingers is None
        assert read.reason == "no-hand"
        assert read.confident is True
        assert read.spoken() == "I cannot see a hand."

    def test_reset_forgets_the_votes_not_the_scene(self) -> None:
        counter = MotionFingerCounter(MotionSegmenter(bootstrap_frames=3))
        for _ in range(4):
            counter.observe(bench_frame())
        assert counter.segmenter.ready
        counter.reset()
        assert counter.segmenter.ready
        assert not counter._history
