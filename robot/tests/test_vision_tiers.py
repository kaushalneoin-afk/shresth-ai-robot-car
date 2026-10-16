"""Fast vision tiers: which tier answers which question, and what it may claim.

These are the questions the redesign has to answer in well under a second -
fingers, colour, people, objects - plus the ones it must NOT claim: open-ended
description, a frame it never received, and a class the detector was not trained
on.
"""

from __future__ import annotations

import numpy as np
import pytest

from app.perception.vision.models import Detection
from app.perception.vision.tiers import (
    COLOUR,
    FINGERS,
    OBJECTS,
    PERSON,
    FastVision,
    resolve_tier,
    role_hint,
)

# BGR, matching the camera path (index 0 is blue).
SKIN_BGR = (150, 170, 210)
BACKGROUND_BGR = (140, 90, 60)


def synthetic_hand(fingers: int, size: int = 240) -> np.ndarray:
    image = np.zeros((size, size, 3), dtype=np.uint8)
    image[:, :] = BACKGROUND_BGR
    centre_y, centre_x = size // 2 + 20, size // 2
    rows, cols = np.mgrid[0:size, 0:size]
    palm = (cols - centre_x) ** 2 + (rows - centre_y) ** 2 <= 45 ** 2
    image[palm] = SKIN_BGR
    for index in range(fingers):
        offset = index - (fingers - 1) / 2.0
        left = int(centre_x + offset * 18 - 6)
        image[centre_y - 90: centre_y - 8, left: left + 12] = SKIN_BGR
    return image


def bgr_swatch(blue: int, green: int, red: int, size: int = 120) -> np.ndarray:
    image = np.zeros((size, size, 3), dtype=np.uint8)
    image[:, :] = (blue, green, red)
    return image


def detection(label: str, score: float = 0.72) -> Detection:
    return Detection(class_id=label, confidence=score,
                     x_min=0.1, y_min=0.1, x_max=0.5, y_max=0.6, simulated=False)


class FakeDetector:
    def __init__(self, detections: list[Detection]) -> None:
        self.detections = detections
        self.calls = 0

    def detect(self, array) -> list[Detection]:
        self.calls += 1
        return list(self.detections)


class Grab:
    """Stands in for `RuntimeVisionAnalyzer._grab`, including its failures."""

    def __init__(self, frames, *, simulated: bool = False) -> None:
        self._frames = list(frames)
        self.simulated = simulated
        self.hints: list[str] = []

    def __call__(self, hint: str | None = None):
        self.hints.append(hint or "")
        index = min(len(self._frames) - 1, len(self.hints) - 1)
        return self._frames[index], (hint or "human"), self.simulated


def fails(hint: str | None = None):
    raise LookupError("newest frame is 5000 ms old, past the 1500 ms limit")


class TestQuestionRouting:
    @pytest.mark.parametrize(("question", "tier"), [
        ("How many fingers am I showing?", FINGERS),
        ("Do you see three fingers?", FINGERS),
        ("What colour is this?", COLOUR),
        ("What color is the cup?", COLOUR),
        ("Is there a person in front of you?", PERSON),
        ("How many people can you see?", PERSON),
        ("What is in front of you?", OBJECTS),
        ("What object is that?", OBJECTS),
        ("Describe what you see.", None),
        ("What is in this room?", None),
        ("Tell me about the scene.", None),
        ("Read the sign in front of you.", None),
        ("What is 12 times 8?", None),
        ("", None),
    ])
    def test_the_goal_questions_land_on_the_tier_that_can_answer_them(
        self, question: str, tier: str | None
    ) -> None:
        assert resolve_tier(question) == tier

    def test_a_description_beats_the_object_it_mentions(self) -> None:
        # "describe the cup" has no fast answer; a detector that knows 80 class
        # names would otherwise claim to have described it.
        assert resolve_tier("Describe the cup in front of you.") is None

    def test_the_eye_is_chosen_by_what_the_question_is_about(self) -> None:
        assert role_hint("Is there a person in front of you?") == "human"
        assert role_hint("What is on the ground below you?") == "ground"


class TestFingerTier:
    def test_a_steady_hand_is_counted_from_repeated_frames(self) -> None:
        vision = FastVision(Grab([synthetic_hand(3)]), deadline_s=2.0)

        answer = vision.answer("How many fingers am I showing?")

        assert answer is not None and answer.tier == FINGERS
        assert answer.confident is True
        assert answer.text == "I see 3 fingers."
        assert answer.detail["fingers"] == 3
        assert answer.detail["polls"] >= 3

    def test_an_empty_view_says_there_is_no_hand_instead_of_guessing(
        self,
    ) -> None:
        background = np.zeros((240, 240, 3), dtype=np.uint8)
        background[:, :] = BACKGROUND_BGR
        vision = FastVision(Grab([background]), deadline_s=2.0)

        answer = vision.answer("How many fingers am I showing?")

        assert answer is not None
        assert answer.confident is True
        assert answer.text == "I cannot see a hand."
        assert answer.detail["fingers"] is None

    def test_the_deadline_bounds_the_smoothing_loop(self) -> None:
        frames = [synthetic_hand(count) for count in (1, 4, 2, 5, 3) * 6]
        vision = FastVision(Grab(frames), deadline_s=0.3)

        answer = vision.answer("How many fingers am I showing?")

        assert answer.elapsed_ms < 1500
        assert answer.confident is False
        assert answer.text == "I cannot get a reliable finger count from that."


class TestColourTier:
    def test_a_red_frame_is_called_red_without_a_model(self) -> None:
        vision = FastVision(Grab([bgr_swatch(20, 30, 210)]))

        answer = vision.answer("What colour is this?")

        assert answer.tier == COLOUR
        assert answer.confident is True
        assert answer.text == "It looks red."
        assert answer.detail["colour"] == "red"

    def test_a_mixed_frame_refuses_instead_of_picking_a_dominant_thing(
        self,
    ) -> None:
        # Three colours at a third each: no band reaches the agreement the
        # reader requires, and naming one of them would be a guess.
        mixed = np.zeros((120, 120, 3), dtype=np.uint8)
        mixed[:40] = (20, 30, 210)
        mixed[40:80] = (30, 200, 40)
        mixed[80:] = (210, 60, 30)
        vision = FastVision(Grab([mixed]))

        answer = vision.answer("What colour is this?")

        assert answer.confident is False
        assert answer.text == "I cannot tell the colour from what I can see."
        assert answer.detail["fraction"] < 0.35


class TestDetectorTier:
    def test_people_are_counted_from_the_detector_not_a_language_model(
        self,
    ) -> None:
        detector = FakeDetector([detection("person"), detection("person")])
        vision = FastVision(Grab([synthetic_hand(0)]),
                            detector_factory=lambda: detector)

        answer = vision.answer("Is there a person in front of you?")

        assert answer.tier == PERSON
        assert answer.confident is True
        assert answer.text == "I see 2 people."
        assert answer.detail["people"] == 2
        assert detector.calls == 1

    def test_objects_are_named_only_from_classes_the_model_knows(self) -> None:
        detector = FakeDetector([detection("cup"), detection("car")])
        vision = FastVision(Grab([synthetic_hand(0)]),
                            detector_factory=lambda: detector)

        answer = vision.answer("What is in front of you?")

        assert answer.confident is True
        assert "cup" in answer.text and "car" in answer.text
        assert {item["label"] for item in answer.detail["objects"]} == {"cup", "car"}

    def test_nothing_recognised_is_admitted_not_invented(self) -> None:
        vision = FastVision(Grab([synthetic_hand(0)]),
                            detector_factory=lambda: FakeDetector([]))

        answer = vision.answer("What object is that?")

        assert answer.confident is True
        assert answer.text == "I cannot make out anything I recognise in that."

    def test_a_missing_detector_falls_through_to_the_vlm(self) -> None:
        vision = FastVision(Grab([synthetic_hand(0)]), config=None)

        answer = vision.answer("What object is that?")

        assert answer.available is False
        assert answer.confident is False
        assert "detector" in answer.detail["reason"]

    def test_the_session_is_built_once_and_reused(self) -> None:
        built: list[int] = []

        def factory():
            built.append(1)
            return FakeDetector([detection("person")])

        vision = FastVision(Grab([synthetic_hand(0)]), detector_factory=factory)
        vision.answer("Is there a person?")
        vision.answer("Are there people?")

        assert built == [1]
        assert vision.detector_ready() is True


class TestDetectorStatus:
    """What the screen is told about the detector, and who pays for loading it.

    Measured on the Pi 2026-10-16: the ONNX session loads in 0.21 s but its FIRST
    inference takes 4.1-4.4 s. If that is paid inside a spoken question the robot
    goes silent for four seconds after saying it would look, so the warm-up has to
    live somewhere the operator is not waiting.
    """

    def test_status_loads_nothing(self) -> None:
        built: list[int] = []

        def factory():
            built.append(1)
            return FakeDetector([])

        vision = FastVision(Grab([synthetic_hand(0)]), detector_factory=factory)
        status = vision.detector_status()

        assert built == []
        assert status["loaded"] is False
        assert status["warmed"] is False

    def test_an_unrunnable_model_reports_its_reason_and_stays_unwarmed(self) -> None:
        # An ONNX wrapper builds happily around a file that is not there. If the
        # status layer only asked "did I construct one?", a broken install reads
        # as a working detector and the operator never finds out.
        class MissingModel:
            onnx_model_path = "/models/definitely-not-here.onnx"

        vision = FastVision(Grab([synthetic_hand(0)]), config=MissingModel)
        before = vision.detector_status()
        status = vision.warm_up_detector()

        # Not yet attempted: honest "unknown", not a fabricated reason.
        assert before == {"configured": True, "loaded": False, "warmed": False,
                          "error": ""}
        assert status["warmed"] is False
        assert status["loaded"] is False
        # Which reason depends on the host (no onnxruntime here, a missing file on
        # the Pi); what must never happen is an empty reason next to a "loaded
        # False", because that is the message an operator cannot act on.
        assert status["error"]
        assert any(needle in status["error"]
                   for needle in ("definitely-not-here.onnx", "onnxruntime"))

    def test_warm_up_runs_one_inference_and_then_costs_nothing(self) -> None:
        detector = FakeDetector([detection("person")])
        vision = FastVision(Grab([synthetic_hand(0)]),
                            detector_factory=lambda: detector)

        first = vision.warm_up_detector()
        second = vision.warm_up_detector()

        assert first["warmed"] is True
        assert second["warmed"] is True
        assert detector.calls == 1

    def test_warm_up_survives_a_camera_with_no_frame_yet(self) -> None:
        detector = FakeDetector([])
        vision = FastVision(fails, detector_factory=lambda: detector)

        status = vision.warm_up_detector()

        assert status["loaded"] is True
        assert detector.calls == 0


class TestHonestFailures:
    def test_a_camera_that_cannot_produce_a_frame_is_reported_as_one(self) -> None:
        grab = Grab([synthetic_hand(2)])
        vision = FastVision(lambda hint=None: fails(hint))

        answer = vision.answer("How many fingers am I showing?")

        assert answer.available is False
        assert "5000 ms old" in answer.detail["reason"]
        assert answer.text == ""
        assert grab.hints == []

    def test_an_open_question_returns_no_tier_answer_at_all(self) -> None:
        vision = FastVision(Grab([synthetic_hand(2)]))

        assert vision.answer("Describe what you see.") is None

    def test_a_simulated_frame_stays_labelled_simulated(self) -> None:
        vision = FastVision(Grab([bgr_swatch(20, 30, 210)], simulated=True))

        answer = vision.answer("What colour is this?")

        assert answer.simulated is True
        assert answer.as_dict()["simulated"] is True

    def test_the_ground_eye_answers_a_floor_question(self) -> None:
        grab = Grab([bgr_swatch(20, 30, 210)])
        vision = FastVision(grab)

        vision.answer("What colour is the ground below you?")

        assert grab.hints[0] == "ground"
