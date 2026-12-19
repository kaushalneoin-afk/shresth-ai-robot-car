"""The convexity-defect finger counter, on shapes whose count is known.

Every pose here is drawn, not shot. That is the point and the limit: these tests
prove the geometry arithmetic finds the valleys it claims to find and refuses when
it finds none, and they prove nothing whatsoever about a camera. Real-frame finger
accuracy stays BLOCKED until a frame containing a hand is shot
(`docs/VISION_BENCH.md`), and nothing in this file may be quoted as a measured
recognition rate.
"""

from __future__ import annotations

import importlib.util
import math

import pytest

from app.perception.vision.defects import (
    DefectEvidence,
    Valley,
    _angle_at,
    _clustered,
    _perpendicular_distance,
    _settle,
    _touches_border,
    _wide_dent,
    count_fingers,
    skeleton_tips,
)
from app.perception.vision.hands import DefectFingerCounter, raw_finger_count, skin_mask

needs_cv2 = pytest.mark.skipif(
    importlib.util.find_spec("cv2") is None,
    reason="the drawn-hand rig needs OpenCV; the Pi has 4.10.0",
)


class TestDefectGeometryMath:
    """The arithmetic, without a camera or OpenCV in sight."""

    def test_depth_is_measured_perpendicular_to_the_opening(self) -> None:
        assert _perpendicular_distance((5, 10), (0, 0), (10, 0)) == pytest.approx(10.0)
        # A point on the line between the two tips is not a dent at all.
        assert _perpendicular_distance((5, 0), (0, 0), (10, 0)) == pytest.approx(0.0)

    def test_an_angle_never_reads_as_the_reflex_side(self) -> None:
        # 170 degrees one way and -170 the other is a 20 degree gap, not 340. The
        # first version of this helper reported the reflex angle and rejected every
        # real valley, because 340 > the cutoff.
        assert _angle_at((0, 0), (-0.985, 0.174), (-0.985, -0.174)) == pytest.approx(
            20.0, abs=0.5)
        assert _angle_at((0, 0), (1, 0), (0, 1)) == pytest.approx(90.0)

    def test_two_endpoints_of_one_fingertip_merge(self) -> None:
        tips = _clustered([(100.0, 20.0), (103.0, 22.0), (60.0, 30.0)], radius=80.0)
        assert len(tips) == 2
        assert tips[0][0] == pytest.approx(101.5)

    def test_a_tip_on_the_border_is_a_cut_not_a_fingertip(self) -> None:
        # 320x240, the counting resolution the tier actually uses.
        assert _touches_border([(120.0, 50.0), (319.0, 92.0)], (240, 320)) is True
        assert _touches_border([(120.0, 50.0), (200.0, 92.0)], (240, 320)) is False
        # The margin is a ratio of the shorter edge, so it means the same distance
        # at any frame size or hand distance.
        assert _touches_border([(0.0, 50.0)], (240, 320)) is True

    def test_an_empty_mask_is_an_absence_not_a_zero(self) -> None:
        import numpy as np

        read = count_fingers(np.zeros((60, 80), dtype=bool))
        assert read.fingers is None
        assert read.reason == "no-hand"
        assert read.present is False


@needs_cv2
class TestConvexityDefectCounter:
    """Counts on drawn hands: known by construction, unknown to a camera."""

    def _count(self, **kwargs):
        from scripts.vision_hands_probe import draw_hand

        return count_fingers(skin_mask(draw_hand(**kwargs)))

    @pytest.mark.parametrize("fingers", [1, 2, 3, 5])
    def test_a_raised_finger_count_is_read_back(self, fingers: int) -> None:
        read = self._count(fingers=fingers)
        assert read.fingers == fingers
        assert read.reason == "ok"
        assert read.present is True

    def test_a_closed_fist_is_zero_and_not_one(self) -> None:
        # The plan's ground truth for fin-06-fist is 0: skin is present, no finger
        # is showing. Saying "1" here is the confident false answer the whole
        # tier exists to avoid.
        read = self._count(fingers=0)
        assert read.fingers == 0
        assert read.reason == "closed"
        assert read.solidity > 0.9

    def test_a_tilted_hand_still_counts(self) -> None:
        # The row-profile counter reads a sideways hand as one protrusion; the hull
        # does not care which way is up. This is the case that justifies the work.
        read = self._count(fingers=2, rotation=90.0)
        assert read.fingers == 2

    def test_blur_is_survived_or_refused_but_never_guessed(self) -> None:
        read = self._count(fingers=3, blur=15)
        assert read.fingers in (None, 3)

    def test_two_hands_are_not_pretended_to_be_one_hand_of_the_right_size(self) -> None:
        # Known limitation, pinned so a future change notices it: nothing in a
        # silhouette separates two hands, so this cannot answer 2. Only a landmark
        # model can, and this board cannot run one.
        read = self._count(fingers=2, second_hand=True)
        assert read.fingers != 2

    def test_a_hand_cut_by_the_frame_border_refuses_rather_than_recounts(self) -> None:
        # Measured on the 2026-10-19 shoot: the single pointing hand entered the
        # CSI frame at its right border, the hull put a vertex at exactly that
        # column, and the counter answered "2" on 13 real frames. A truncated
        # *fingertip* still supports no count at all, so the verdict is withdrawn.
        import numpy as np

        from scripts.vision_hands_probe import draw_hand

        hand = skin_mask(draw_hand(fingers=1))
        rows, cols = np.where(hand)
        top = int(rows.min())
        tip_x = int(np.mean(cols[rows == top]))
        cut = hand.copy()
        cut[:top, tip_x - 6:tip_x + 6] = True
        read = count_fingers(cut)
        assert read.fingers is None
        assert read.reason == "cut-by-frame-edge"
        assert read.present is True
        # The skeleton saw the same cut and declined to answer over it.
        assert read.skeleton is not None
        assert read.skeleton.reason == "cut-by-frame-edge"

    def test_a_hand_whose_arm_is_cut_is_still_counted(self) -> None:
        # The other cut: the arm runs off the frame edge, every fingertip is in
        # shot. The hull cannot tell that arm vertex from a fingertip, but the
        # skeleton can: the cut endpoint is as thick as the palm. Answering three
        # is honest here; the withdrawn verdict was the fallback for the case
        # above, where the cut is through a fingertip.
        import numpy as np

        from scripts.vision_hands_probe import draw_hand

        hand = skin_mask(draw_hand(fingers=5))
        rows, cols = np.where(hand)
        arm = hand.copy()
        arm[rows.max() - 60:rows.max() - 5, cols.max():] = True
        read = count_fingers(arm)
        assert read.fingers == 5
        assert read.reason == "skeleton"
        assert read.skeleton is not None
        assert read.skeleton.clear is True

    def test_the_evidence_carries_the_numbers_behind_the_answer(self) -> None:
        detail = self._count(fingers=5).as_dict()
        assert detail["valleys"] == 4
        assert detail["tips"] == 5
        assert detail["radius"] > 0
        assert detail["solidity"] < 1.0


@needs_cv2
class TestSkeletonFallback:
    """The one-pixel skeleton that settles the counts the hull cannot.

    Drawn shapes only, like everything else here: the fallback's real-frame
    accuracy is UNVERIFIED until a labelled real shoot is scored.
    """

    def _count(self, **kwargs):
        from scripts.vision_hands_probe import draw_hand

        return count_fingers(skin_mask(draw_hand(**kwargs)))

    @pytest.mark.parametrize("rotation", [0.0, 15.0, 25.0, 45.0, 90.0])
    @pytest.mark.parametrize("blur", [0, 15])
    def test_a_raised_single_finger_is_one_not_two(self, rotation, blur) -> None:
        # The bug the operator reported live ("it cannot count 5,1"): the hull's
        # one dent joins the fingertip to a corner of the palm and counts both, so
        # a hand showing one finger came back as two. The dent opens at 94-96
        # degrees, and the skeleton shows a single clearly-thin tip.
        read = self._count(fingers=1, rotation=rotation, blur=blur)
        assert read.fingers == 1
        assert read.present is True

    def test_the_single_finger_fix_names_its_reason(self) -> None:
        read = self._count(fingers=1, rotation=25.0)
        # The hull said two, so the fallback had to speak: the reason is recorded
        # rather than the number appearing from nowhere.
        assert read.reason == "skeleton"
        assert read.skeleton is not None
        assert len(read.skeleton.tips) == 1
        assert read.skeleton.clear is True

    def test_a_wide_dent_is_a_palm_corner(self) -> None:
        def dent(angle: float) -> DefectEvidence:
            return DefectEvidence(
                True, 2, "ok",
                valleys=[Valley(start=(0.0, 0.0), far=(1.0, 1.0), end=(2.0, 2.0),
                                depth=40.0, angle=angle, arms=(0.9, 0.6))],
                tips=[(0.0, 0.0), (2.0, 2.0)],
            )

        # The drawn single finger's only dent opens at 94-96 degrees; a real gap
        # between two fingers opens at 15-61.
        assert _wide_dent(dent(95.0)) is True
        assert _wide_dent(dent(58.0)) is False

    def test_a_blurred_five_is_never_lowered_by_a_merged_skeleton(self) -> None:
        # Measured on the drawn rig: at blur 18-21 the thinning merges all five
        # fingers into one branch while the hull still sees five tips. The
        # fallback's measured failure is merging, so it may raise a count but
        # never lower one.
        from scripts.vision_hands_probe import draw_hand

        mask = skin_mask(draw_hand(fingers=5, blur=21))
        assert len(skeleton_tips(mask).tips) < 5
        assert count_fingers(mask).fingers == 5

    def test_a_hull_four_is_raised_when_the_skeleton_sees_five(self) -> None:
        # The hull read five as four in 3 of 29 labelled frames; this is the one
        # count it gets a second opinion on. `_settle` is fed the hull's verdict
        # directly, so the rule is proven without needing a mask the hull misreads.
        from scripts.vision_hands_probe import draw_hand

        evidence = DefectEvidence(True, 4, "ok")
        settled = _settle(evidence, skin_mask(draw_hand(fingers=5)), None)
        assert settled.fingers == 5
        assert settled.reason == "skeleton"

    def test_an_ordinary_count_builds_no_skeleton(self) -> None:
        # A 1, 2, 3 or 5 the hull read must not pay for a thinning: the evidence
        # carries no skeleton at all.
        read = self._count(fingers=3)
        assert read.fingers == 3
        assert read.skeleton is None

    def test_a_bar_has_no_fingertips(self) -> None:
        # Endpoints of a uniform bar are as thick as the bar: nothing is thin.
        import numpy as np

        bar = np.zeros((120, 320), dtype=bool)
        bar[50:70, 40:280] = True
        found = skeleton_tips(bar)
        assert found.reason == "all-thick"
        assert found.tips == []
        assert len(found.thick) >= 2

    def test_an_empty_mask_reports_absence_not_zero(self) -> None:
        import numpy as np

        found = skeleton_tips(np.zeros((60, 80), dtype=bool))
        assert found.reason == "empty"
        assert found.tips == []


@needs_cv2
class TestShippedProfileCounterOnTheSameShapes:
    """What the deployed geometry does with these frames, recorded not fixed."""

    def _profile(self, **kwargs):
        from scripts.vision_hands_probe import draw_hand

        return raw_finger_count(skin_mask(draw_hand(**kwargs)))

    def test_the_shipped_counter_answers_a_fist_with_one(self) -> None:
        # A defect in what ships, pinned here rather than papered over: a closed
        # fist has one skin run above its widest row, so the deployed counter says
        # "I see 1 fingers" when the plan's ground truth is 0. The tier is not
        # switched on the strength of drawn shapes, so this stays the live
        # behaviour until a real shoot decides which counter owns the tier.
        from scripts.vision_hands_probe import draw_hand

        assert self._profile(fingers=0) == (1, "ok")
        assert count_fingers(skin_mask(draw_hand(fingers=0))).fingers == 0

    def test_the_shipped_counter_reads_a_tilted_hand_as_one(self) -> None:
        assert self._profile(fingers=2, rotation=90.0)[0] == 1


@needs_cv2
class TestDefectFingerCounterAgreement:
    """The defect backend has to sit inside the same smoothing as the shipped one."""

    def test_one_frame_is_never_a_spoken_number(self) -> None:
        from scripts.vision_hands_probe import draw_hand

        counter = DefectFingerCounter()
        read = counter.observe(draw_hand(fingers=3))
        assert counter.evidence is not None
        assert read.fingers is None
        assert read.confident is False

    def test_three_agreeing_frames_are(self) -> None:
        from scripts.vision_hands_probe import draw_hand

        counter = DefectFingerCounter()
        frame = draw_hand(fingers=3)
        for _ in range(3):
            read = counter.observe(frame)
        assert read.fingers == 3
        assert read.confident is True
        assert read.spoken() == "I see 3 fingers."

    def test_a_frame_without_a_number_does_not_vote_for_one(self) -> None:
        from scripts.vision_hands_probe import draw_hand

        counter = DefectFingerCounter()
        empty = draw_hand(fingers=-1)
        hand = draw_hand(fingers=1)
        counter.observe(empty)
        counter.observe(hand)
        two = counter.observe(hand)
        # Two frames agree, and the counter requires three: an empty frame still
        # sits in the window and holds the answer below the bar.
        assert two.fingers is None
        assert two.reason == "unstable"
        assert two.confident is False
        assert math.isclose(two.confidence, 2 / 3, abs_tol=0.01)

        third = counter.observe(hand)
        assert third.fingers == 1
        assert third.confident is True
