"""Where an enrolled name is allowed to reach the mouth, and where it is not.

`app.perception.vision.tiers` gained three calls into `learned.py` and each one
is a decision about what the robot is allowed to claim, so each one is pinned
here. The ordering is the whole feature:

  * a word the detector can never produce is where his own names are most
    useful, because that is the question the 80-slot model must refuse;
  * a detection above the pointing bar is NEVER overruled by a template - the
    model saw the thing, and a photograph he held up years ago is not evidence
    that it was something else;
  * a detection between the two bars reports both claims and voices neither as
    fact, because "slot 24 fired" and "this agrees with the crops called `pen`"
    are different kinds of evidence and choosing between them needs the bench's
    silence measurement, not a rule invented in a tier;
  * a match that fails its own agreement bar must change nothing at all, and a
    registry that raises must cost silence, not a wrong sentence.

AGENTS.md rule 2: the confident sentence says what it rests on ("I was shown
it"), so a learned name can never be mistaken for a detector reading. Nothing
here touches a motor value.
"""

from __future__ import annotations

import time
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from app.perception.vision.learned import (
    LearnedMatch,
    LearnedObjects,
    centre_region,
    crop_region,
)
from app.perception.vision.models import Detection
from app.perception.vision.tiers import IDENTIFY, FastVision

BACKGROUND = (118, 118, 118)


def object_frame(seed: int = 11) -> np.ndarray:
    """A textured frame: enough ORB corners that a real self-match can happen."""
    rng = np.random.default_rng(seed)
    image = np.full((480, 640, 3), BACKGROUND, dtype=np.uint8)
    for _ in range(60):
        left = int(rng.integers(200, 420))
        top = int(rng.integers(160, 300))
        colour = tuple(int(value) for value in rng.integers(0, 256, 3))
        cv2.rectangle(image, (left, top),
                      (left + int(rng.integers(8, 40)), top + int(rng.integers(8, 40))),
                      colour, -1)
    return image


def blank_frame() -> np.ndarray:
    return np.full((240, 240, 3), BACKGROUND, dtype=np.uint8)


def detection(label: str, score: float,
              box: tuple[float, float, float, float] = (0.4, 0.4, 0.6, 0.6)):
    return Detection(class_id=label, confidence=score, x_min=box[0], y_min=box[1],
                     x_max=box[2], y_max=box[3], simulated=False)


class FakeDetector:
    def __init__(self, detections):
        self.detections = list(detections)
        self.calls = 0

    def detect(self, array):
        self.calls += 1
        return list(self.detections)


class Grab:
    def __init__(self, frames, *, simulated: bool = False):
        self._frames = list(frames)
        self.simulated = simulated

    def __call__(self, hint=None):
        return self._frames[min(len(self._frames) - 1, 0)], (hint or "human"), self.simulated


class FakeRegistry:
    """A learned-objects registry that always answers with one predetermined match."""

    def __init__(self, match):
        self._match = match
        self.calls = 0

    @property
    def ready(self) -> bool:
        return True

    def best(self, array, *, budget_s: float = 0.5):
        self.calls += 1
        return self._match


class RaisingRegistry(FakeRegistry):
    def best(self, array, *, budget_s: float = 0.5):
        self.calls += 1
        raise RuntimeError("orb blew up on a 1x1 crop")


def matched(name: str = "pen", **kwargs) -> LearnedMatch:
    """A match that clears both bars by default, so each test can break one on purpose."""
    values = {"score": 0.62, "agreements": 150, "keypoints": 240,
              "threshold": 0.35, "min_agreements": 40, "templates": 3}
    values.update(kwargs)
    return LearnedMatch(name=name, region=centre_region(0.5), elapsed_ms=12.0,
                        **values)


def wired(detections=(), match=None, *, registry=None, deadline_s: float = 2.5,
          config=None):
    """A tier with the enrolment feature already resolved, so no folder is needed."""
    detector = FakeDetector(list(detections))
    vision = FastVision(Grab([blank_frame()]), detector_factory=lambda: detector,
                        deadline_s=deadline_s, config=config)
    vision._learned = registry if registry is not None else (
        FakeRegistry(match) if match is not None else None)
    vision._learned_tried = True
    return vision, detector


class TestTheFeatureIsInvisibleWhenItIsOff:
    def test_a_default_config_adds_no_names_to_any_answer(self) -> None:
        # `vision.learned_objects.enabled` is false until the bench silences the
        # matcher, and off has to mean byte-for-byte the answers we already
        # measured - not a second code path that quietly changes the wording.
        vision = FastVision(Grab([blank_frame()]),
                            detector_factory=lambda: FakeDetector([detection("cup", 0.3)]))

        box = vision.answer("Is this a box?")
        nothing = vision.answer("What is this?")

        assert vision._learned_instance() is None
        assert box.detail["reason"] == "label-not-in-vocabulary"
        assert "80 kinds of thing" in box.text and box.confident is True
        assert nothing.detail["reason"] in ("nothing-seen", "low-confidence")

    def test_a_missing_folder_is_not_an_error_and_not_a_capability(self) -> None:
        config = SimpleNamespace(learned_objects=SimpleNamespace(
            enabled=True, directory="/definitely/not/here", threshold=0.35,
            orb_count=400, min_keypoints=40, min_agreements=40, regions=[0.5, 0.3]))

        registry = FastVision(Grab([blank_frame()]),
                              detector_factory=lambda: FakeDetector([]),
                              config=config)._learned_instance()

        assert registry is None or not registry.ready


class TestAnEnrolledNameCanAnswer:
    def test_a_word_the_detector_cannot_say_is_answered_from_the_crops(self) -> None:
        vision, detector = wired(match=matched("my_pen"))

        answer = vision.answer("Is this a pen?")

        assert answer.tier == IDENTIFY and answer.available is True
        assert answer.confident is True
        assert answer.detail["reason"] == "learned-name"
        assert answer.detail["label"] == "my pen"
        assert "shown it" in answer.text

    def test_an_open_pointed_ask_names_the_enrolled_thing(self) -> None:
        # "What is this?" with nothing the detector can call sure is the case the
        # whole feature exists for: he is holding his charger, and no tuning of a
        # 80-slot model will ever name it.
        vision, _detector = wired(detections=[detection("cup", 0.3)],
                                  match=matched("my_charger"))

        answer = vision.answer("What is this?")

        assert answer.confident is True
        assert answer.detail["reason"] == "learned-name"
        assert "charger" in answer.text

    def test_a_learned_name_says_what_it_rests_on(self) -> None:
        # Truthfulness, not style: "That is a pen." from this path is a claim
        # about photographs, and the sentence has to make the operator able to
        # tell that apart from a detector reading.
        vision, _detector = wired(match=matched("pen"))

        assert "not because a model named it" in vision.answer("What is this?").text

    def test_the_evidence_is_reported_with_the_name(self) -> None:
        vision, _detector = wired(match=matched("pen", agreements=77, keypoints=200))

        detail = vision.answer("What is this?").detail

        assert detail["agreements"] == 77 and detail["matched_keypoints"] == 200
        assert detail["bar"] == 0.35


class TestANameCannotOverruleADetection:
    def test_a_sure_centred_detection_never_asks_the_registry(self) -> None:
        registry = FakeRegistry(matched("pen"))

        # A centred 0.85 `bottle` is above the pointing bar: the tier returns the
        # detector's own answer and must not even spend the look on templates.
        vision, _detector = wired(detections=[detection("bottle", 0.85)],
                                  registry=registry)

        answer = vision.answer("What is this?")

        assert answer.text == "That is a bottle."
        assert answer.detail["reason"] == "named" and answer.confident is True
        assert registry.calls == 0

    def test_a_detector_guess_between_the_bars_reports_both_and_calls_neither_fact(
        self,
    ) -> None:
        # 0.70 is sure enough to be a detection and under the pointing bar, so the
        # honest sentence carries both kinds of evidence instead of picking one.
        vision, _detector = wired(detections=[detection("cup", 0.70)],
                                  match=matched("my_mug"))

        answer = vision.answer("What is this?")

        assert answer.confident is False
        assert answer.detail["reason"] == "below-point-bar-also-shown"
        assert "cup" in answer.text and "my mug" in answer.text

    def test_an_unasked_enrolment_stays_a_hedge(self) -> None:
        # He asked about a lock and the crops say wallet. Naming the wallet
        # confidently is the exact wrong-label failure this bench keeps
        # re-measuring, so this answer refuses to be sure.
        vision, _detector = wired(match=matched("wallet"))

        answer = vision.answer("Is this a lock?")

        assert answer.confident is False
        assert answer.detail["reason"] == "learned-other"
        assert "I was not shown anything by that name either" in answer.text
        assert "agrees with a wallet" in answer.text


class TestASilentMatcherChangesNothing:
    def test_a_match_below_its_agreement_bar_is_not_an_answer(self) -> None:
        # The dangerous case is a high fraction over three lucky keypoints. The
        # tier must behave exactly as if the feature were switched off.
        registry = FakeRegistry(matched("pen", agreements=6))

        vision, _detector = wired(registry=registry)

        answer = vision.answer("Is this a pen?")

        assert answer.detail["reason"] == "label-not-in-vocabulary"
        assert answer.confident is True  # confident about the model, not the object

    def test_a_registry_that_raises_costs_silence_not_a_wrong_sentence(self) -> None:
        vision, _detector = wired(detections=[detection("cup", 0.3)],
                                  registry=RaisingRegistry(matched("pen")))

        answer = vision.answer("What is this?")

        assert answer.available is True
        assert answer.detail["reason"] == "low-confidence"

    def test_a_deadline_that_is_already_gone_skips_the_match(self) -> None:
        registry = FakeRegistry(matched("pen"))
        vision, _detector = wired(registry=registry)

        # ~0.45 s is all the tier can lend inside its 2.5 s ask. Past that, the
        # answer stays the detector's and the look is not paid for at all.
        assert vision._learned_match(blank_frame(), time.perf_counter() - 5.0) is None
        assert registry.calls == 0


class TestTheRealRegistryReachesTheTier:
    def test_a_crop_enrolled_from_a_frame_names_that_frame(self, tmp_path) -> None:
        # The wiring test that cannot be faked: real ORB, real folder, real
        # LearnedMatch, and a confident name out of the tier. Every other class
        # here proves the ordering; this one proves the two modules still agree
        # about the interface.
        frame = object_frame()
        registry = LearnedObjects(tmp_path / "objects_live")
        registry.enrol(frame, "pen", centre_region(0.5))
        registry.load()
        assert registry.ready, "the fixture lost its texture"
        config = SimpleNamespace(learned_objects=SimpleNamespace(
            enabled=True, directory=str(tmp_path / "objects_live"), threshold=0.35,
            orb_count=400, min_keypoints=40, min_agreements=40, regions=[0.5, 0.3]))
        vision = FastVision(Grab([frame]), detector_factory=lambda: FakeDetector([]),
                            config=config)

        answer = vision.answer("What is this?")

        assert answer.tier == IDENTIFY
        assert answer.confident is True and answer.detail["reason"] == "learned-name"
        assert answer.detail["agreements"] >= registry.min_agreements

    def test_the_same_frame_from_a_different_object_names_nothing(self, tmp_path) -> None:
        registry = LearnedObjects(tmp_path / "objects_live")
        registry.enrol(object_frame(seed=11), "pen", centre_region(0.5))
        registry.load()
        config = SimpleNamespace(learned_objects=SimpleNamespace(
            enabled=True, directory=str(tmp_path / "objects_live"), threshold=0.35,
            orb_count=400, min_keypoints=40, min_agreements=40, regions=[0.5, 0.3]))
        vision = FastVision(Grab([object_frame(seed=77)]),
                            detector_factory=lambda: FakeDetector([]), config=config)

        answer = vision.answer("What is this?")

        assert answer.confident is False
        assert "pen" not in answer.text

    @pytest.mark.parametrize("fraction", [0.5, 0.3])
    def test_both_shipped_regions_carry_enough_texture_to_be_tested(
        self, tmp_path, fraction
    ) -> None:
        # If a shipped crop of the fixture had no keypoints, a passing self-match
        # would only ever exercise the wide region and the narrow one would be
        # silently untested.
        frame = object_frame()
        registry = LearnedObjects(tmp_path / "objects_live")
        registry.enrol(frame, "pen", centre_region(0.5))
        registry.load()
        keypoints = cv2.ORB_create(400).detectAndCompute(
            crop_region(frame, centre_region(fraction)), None)[0]
        assert len(keypoints) >= registry.min_keypoints
