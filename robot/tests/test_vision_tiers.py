"""Fast vision tiers: which tier answers which question, and what it may claim.

These are the questions the redesign has to answer in well under a second -
fingers, colour, people, objects - plus the ones it must NOT claim: open-ended
description, a frame it never received, and a class the detector was not trained
on.
"""

from __future__ import annotations

import time
from types import SimpleNamespace

import numpy as np
import pytest

from app.perception.vision.models import Detection
from app.perception.vision.tiers import (
    COLOUR,
    COUNT,
    FINGERS,
    IDENTIFY,
    OBJECTS,
    PERSON,
    SCENE,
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


def detection(label: str, score: float = 0.72,
              box: tuple[float, float, float, float] = (0.1, 0.1, 0.5, 0.6)
              ) -> Detection:
    return Detection(class_id=label, confidence=score,
                     x_min=box[0], y_min=box[1], x_max=box[2], y_max=box[3],
                     simulated=False)


class FakeDetector:
    def __init__(self, detections: list[Detection]) -> None:
        self.detections = detections
        self.calls = 0

    def detect(self, array) -> list[Detection]:
        self.calls += 1
        return list(self.detections)


class NamedDetector(FakeDetector):
    """A detector that reports its own class names, as the ONNX wrapper does."""

    def __init__(self, detections: list[Detection], class_names: tuple[str, ...]):
        super().__init__(detections)
        self.class_names = class_names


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


def flat_frame(mark: int) -> np.ndarray:
    """A frame whose only content is a number, so a detector can tell eyes apart."""
    return np.full((64, 64, 3), mark, dtype=np.uint8)


class EyeDetector:
    """Reports different detections per frame, the way the two cameras differ.

    The pair this exists to test is one eye seeing the object and the other seeing
    the wall behind it; a detector that answers the same for every frame cannot
    express that, and the retry would look like it worked whether or not it did.
    """

    def __init__(self, by_marker: dict[int, list[Detection]]) -> None:
        self.by_marker = by_marker
        self.calls = 0

    def detect(self, array) -> list[Detection]:
        self.calls += 1
        return list(self.by_marker.get(int(array[0, 0, 0]), []))


class SlowFirstLookDetector(EyeDetector):
    """Makes only the first inference slow, the way service load does on the board."""

    def __init__(self, by_marker: dict[int, list[Detection]], *, delay_s: float) -> None:
        super().__init__(by_marker)
        self.delay_s = delay_s

    def detect(self, array) -> list[Detection]:
        if self.calls == 0:
            time.sleep(self.delay_s)
        return super().detect(array)


class TestQuestionRouting:
    @pytest.mark.parametrize(("question", "tier"), [
        ("How many fingers am I showing?", FINGERS),
        ("Do you see three fingers?", FINGERS),
        ("What colour is this?", COLOUR),
        ("What color is the cup?", COLOUR),
        ("Is there a person in front of you?", PERSON),
        ("How many people can you see?", PERSON),
        ("What is in front of you?", OBJECTS),
        ("Are there objects in front of you?", OBJECTS),
        ("How many cups are there?", COUNT),
        ("How many bottles do you see?", COUNT),
        ("Count the books.", COUNT),
        ("How many objects are in front of you?", COUNT),
        ("Is this a cup?", IDENTIFY),
        ("Is that a bottle", IDENTIFY),
        ("What is this?", IDENTIFY),
        ("Tell me what this is", IDENTIFY),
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

    def test_a_finger_question_uses_the_lower_ground_camera(self) -> None:
        # The operator's split, stated 2026-11-23: the lower camera sees the
        # hand, the upper USB camera is for human faces. Holding the hand over
        # the bench is what puts it in this eye's view.
        assert role_hint("How many fingers am I showing?", FINGERS) == "ground"
        # Every question about a thing sitting on the bench stays there.
        assert role_hint("What objects do you see?", OBJECTS) == "ground"
        assert role_hint("What colour is this?", COLOUR) == "ground"
        assert role_hint("Is this a cup?", IDENTIFY) == "ground"
        # A place named out loud still beats any default.
        assert role_hint("What is on the floor?", FINGERS) == "ground"

    def test_only_the_face_questions_stay_on_the_usb_camera(self) -> None:
        # The USB eye is the one that sees the person standing there, so the
        # person tier and an open-ended description must not migrate with the
        # bench tiers.
        assert role_hint("Is there a person in front of you?", PERSON) == "human"
        assert role_hint("Describe what you see in the room.") == "human"
        assert role_hint("What is this?", None) == "human"

    def test_the_finger_tier_asks_the_pipeline_for_the_ground_frame(self) -> None:
        grab = Grab([synthetic_hand(3)])
        FastVision(grab, deadline_s=0.2).answer(
            "How many fingers am I showing?")
        assert set(grab.hints) == {"ground"}

    def test_the_configured_eye_moves_the_objects_but_not_the_person(self) -> None:
        # `vision.awareness_camera` moves the object family onto one eye, and the
        # module-level hint has to be able to say the same thing or the acceptance
        # matrix checks a routing rule the service does not use. Measured drift: the
        # plan shoots 43 of its 49 cases at the CSI eye while a service with
        # `awareness_camera: human` answered them from the USB one.
        assert role_hint("Is this a cup?", IDENTIFY) == "ground"
        assert role_hint("Is this a cup?", IDENTIFY, awareness_role="human") == "human"
        assert role_hint("What objects are here?", OBJECTS,
                         awareness_role="human") == "human"
        # But the operator does not move with the bench. The USB eye is the only one
        # with a face in it, so a person question stays there even when every object
        # question has been pointed at the CSI camera - which is the default now.
        assert role_hint("How many people are there?", PERSON,
                         awareness_role="ground") == "human"
        assert role_hint("Is there a person in front of you?", PERSON,
                         awareness_role="ground") == "human"
        # A place named out loud still beats both.
        assert role_hint("What is on the ground?", IDENTIFY,
                         awareness_role="human") == "ground"

    def test_the_default_eye_for_objects_is_the_one_that_sees_the_bench(self) -> None:
        # The shipped default, stated as a test so a future flip back to the narrow
        # USB eye has to be a decision someone wrote down rather than a drift.
        from app.config.models import VisionConfig

        assert VisionConfig().awareness_camera == "ground"
        assert role_hint("What is this?", IDENTIFY,
                         awareness_role=VisionConfig().awareness_camera) == "ground"
        assert role_hint("What colour is this?", COLOUR,
                         awareness_role=VisionConfig().awareness_camera) == "ground"

    def test_the_identify_tier_asks_the_eye_the_config_names(self) -> None:
        detector = FakeDetector([detection("bottle", 0.9, box=(0.4, 0.4, 0.7, 0.8))])
        grab = Grab([synthetic_hand(0)])
        vision = FastVision(grab, config=SimpleNamespace(awareness_camera="ground"),
                            detector_factory=lambda: detector)

        answer = vision.answer("What is this?")

        assert answer.confident is True
        assert grab.hints == ["ground"]


class TestFingerTier:
    """The colour path, pinned as the documented rollback.

    `fingers_segmentation` now defaults to "motion", which needs a feed (see
    `TestMotionFingerTier`); these frames were written against the skin mask and
    the row profile, and say nothing about which one is better on a real hand.
    """

    @staticmethod
    def _skin(**kwargs):
        from types import SimpleNamespace

        return FastVision(Grab(kwargs.pop("frames")), deadline_s=kwargs.pop("deadline_s", 2.0),
                          config=SimpleNamespace(fingers_segmentation="skin"), **kwargs)

    def test_a_steady_hand_is_counted_from_repeated_frames(self) -> None:
        vision = self._skin(frames=[synthetic_hand(3)])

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
        vision = self._skin(frames=[background])

        answer = vision.answer("How many fingers am I showing?")

        assert answer is not None
        assert answer.confident is True
        assert answer.text == "I cannot see a hand."
        assert answer.detail["fingers"] is None

    def test_the_deadline_bounds_the_smoothing_loop(self) -> None:
        frames = [synthetic_hand(count) for count in (1, 4, 2, 5, 3) * 6]
        vision = self._skin(frames=frames, deadline_s=0.3)

        answer = vision.answer("How many fingers am I showing?")

        assert answer.elapsed_ms < 1500
        assert answer.confident is False
        assert answer.text == "I cannot get a reliable finger count from that."


class FakeFeed:
    """The capture loop's observer contract, without a camera or a thread."""

    def __init__(self, roles=("ground", "human")) -> None:
        self.roles = roles
        self.observers: list[tuple[str | None, object]] = []

    def add_observer(self, callback, *, role=None) -> None:
        self.observers.append((role, callback))

    def push(self, array, *, role="ground", simulated=False) -> None:
        for want, callback in self.observers:
            if want in (None, role):
                callback(array, simulated=simulated)


class TestMotionFingerTier:
    """The tier as it ships: a silhouette cut from the scene's own memory."""

    @staticmethod
    def _bench(size=(240, 320)) -> np.ndarray:
        background = np.zeros((*size, 3), dtype=np.uint8)
        background[:, :] = BACKGROUND_BGR
        return background

    @staticmethod
    def _hand(fingers: int) -> np.ndarray:
        # The drawn hand on the bench's own colour, so the only thing that differs
        # from the background is the hand. Fingers of unequal length, because a
        # convex hull cannot see a tip that is level with its neighbours.
        from scripts.vision_hands_probe import BACK_BGR, draw_hand

        frame = draw_hand(fingers=fingers, width=320, height=240)
        frame[np.all(frame == np.array(BACK_BGR), axis=2)] = BACKGROUND_BGR
        return frame

    def test_it_refuses_before_it_has_seen_the_scene_empty(self) -> None:
        vision = FastVision(Grab([self._hand(3)]), deadline_s=0.3)
        feed = FakeFeed()
        assert vision.attach_stream(feed) is True

        answer = vision.answer("How many fingers am I showing?")

        assert answer.confident is False
        assert answer.detail["reason"] == "no-background"
        # Not "I cannot see a hand": there is nothing to compare this frame to yet,
        # and the two must never be spoken as one (AGENTS.md rule 2).
        assert "cannot see a hand" not in answer.text
        assert answer.detail["vision"]["ready"] is False

    def test_a_fed_scene_counts_the_hand_that_appears_in_it(self) -> None:
        vision = FastVision(Grab([self._hand(3)]), deadline_s=2.0)
        feed = FakeFeed()
        vision.attach_stream(feed)
        for _ in range(10):
            feed.push(self._bench())

        answer = vision.answer("How many fingers am I showing?")

        assert answer.confident is True
        assert answer.detail["fingers"] == 3
        assert answer.detail["vision"]["backend"] == "convexity-defects"

    def test_a_hand_never_becomes_part_of_the_background(self) -> None:
        # The measured reason MOG2 was rejected: it kept learning the held-up hand
        # until there was nothing left to count. The frames the tier polls go
        # through the same feed, and must not poison it.
        vision = FastVision(Grab([self._hand(5)]), deadline_s=2.0)
        feed = FakeFeed()
        vision.attach_stream(feed)
        for _ in range(10):
            feed.push(self._bench())
        for _ in range(20):
            feed.push(self._hand(5))

        assert vision.answer("How many fingers am I showing?").detail["fingers"] == 5

    def test_an_empty_bench_after_warming_is_absence_not_a_number(self) -> None:
        vision = FastVision(Grab([self._bench()]), deadline_s=0.4)
        feed = FakeFeed()
        vision.attach_stream(feed)
        for _ in range(10):
            feed.push(self._bench())

        answer = vision.answer("How many fingers am I showing?")

        assert answer.detail["fingers"] is None
        assert answer.text == "I cannot see a hand."

    def test_simulated_frames_are_not_learned_as_the_scene(self) -> None:
        vision = FastVision(Grab([self._hand(2)]), deadline_s=0.4)
        feed = FakeFeed()
        vision.attach_stream(feed)
        for _ in range(20):
            feed.push(self._bench(), simulated=True)

        assert vision.finger_status("ground")["ready"] is False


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

        answer = vision.answer("Are there objects in front of you?")

        assert answer.confident is True
        assert answer.text == "I cannot make out anything I recognise in that."

    def test_a_missing_detector_falls_through_to_the_vlm(self) -> None:
        vision = FastVision(Grab([synthetic_hand(0)]), config=None)

        answer = vision.answer("Are there objects in front of you?")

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


class TestIdentifyTier:
    """`is this a X?` answered against the model's own vocabulary.

    The measured defect this tier exists for: "is this a box?" reached no tier at
    all, so the operator got either nothing or a 320 s VLM - while the deployed
    ONNX file's own metadata says it has no `box` class and never will. An
    unknown word is a fact about the model, and saying so is a better answer than
    naming the nearest class the detector happened to fire on.
    """

    def test_an_unsupported_word_is_answered_without_paying_for_an_inference(
        self,
    ) -> None:
        detector = FakeDetector([detection("book", 0.44)])
        vision = FastVision(Grab([synthetic_hand(0)]),
                            detector_factory=lambda: detector)

        answer = vision.answer("Is this a box?")

        assert answer.tier == IDENTIFY
        assert answer.confident is True
        assert answer.available is True
        assert detector.calls == 0
        assert "80 kinds of thing" in answer.text
        assert '"box"' in answer.text
        assert answer.detail["reason"] == "label-not-in-vocabulary"

    def test_the_vocabulary_comes_from_the_detector_not_a_hardcoded_list(self) -> None:
        # A model file can be swapped without editing this module, so the words it
        # can say are what the answer is allowed to speak.
        detector = NamedDetector([detection("widget", 0.8)], ("cup", "widget"))
        vision = FastVision(Grab([synthetic_hand(0)]),
                            detector_factory=lambda: detector)

        sure = vision.answer("Is this a widget?")
        unknown = vision.answer("Is this a brass brush?")

        assert sure.text == "Yes, that is a widget."
        assert "2 kinds of thing" in unknown.text
        assert '"brush"' in unknown.text

    def test_a_label_seen_above_the_identification_bar_is_confirmed(self) -> None:
        detector = FakeDetector([detection("cup", 0.72)])
        vision = FastVision(Grab([synthetic_hand(0)]),
                            detector_factory=lambda: detector)

        answer = vision.answer("Is this a cup?")

        assert answer.confident is True
        assert answer.text == "Yes, that is a cup."
        assert answer.detail["score"] == 0.72

    def test_a_word_the_model_renames_is_still_matched_to_its_class(self) -> None:
        detector = FakeDetector([detection("cell phone", 0.9)])
        vision = FastVision(Grab([synthetic_hand(0)]),
                            detector_factory=lambda: detector)

        answer = vision.answer("Is this my phone?")

        assert answer.confident is True
        assert "cell phone" in answer.text

    def test_a_weak_hit_is_offered_as_a_maybe_never_as_a_fact(self) -> None:
        # 0.44 is over the detector's own 0.40 threshold, and under the 0.53 the
        # 24-frame sweep measured as the top of this model's wrong answers.
        detector = FakeDetector([detection("cup", 0.44)])
        vision = FastVision(Grab([synthetic_hand(0)]),
                            detector_factory=lambda: detector)

        answer = vision.answer("Is this a cup?")

        assert answer.confident is False
        assert answer.available is True
        assert answer.text == "That might be a cup, but I am not sure."

    def test_an_unseen_label_refuses_rather_than_naming_a_neighbour(self) -> None:
        detector = FakeDetector([detection("book", 0.8)])
        vision = FastVision(Grab([synthetic_hand(0)]),
                            detector_factory=lambda: detector)

        answer = vision.answer("Is this a cup?")

        assert answer.confident is False
        assert "I cannot see a cup in that" in answer.text
        assert "book" in answer.text

    def test_a_pointed_question_without_a_noun_names_the_nearest_thing(self) -> None:
        # "What is this?" points: the thing near the centre of the view is what
        # was meant far more often than the one parked in a corner.
        detector = FakeDetector([
            detection("chair", 0.8, box=(0.0, 0.0, 0.2, 0.2)),
            detection("bottle", 0.9, box=(0.4, 0.4, 0.7, 0.8))])
        vision = FastVision(Grab([synthetic_hand(0)]),
                            detector_factory=lambda: detector)

        answer = vision.answer("What is this?")

        # 0.9 is what a thing held up for the lens actually scores on this board, so
        # this is said as a name, not a guess: the operator asked what the thing is,
        # and the corner chair is not what they were holding.
        assert answer.text == "That is a bottle."
        assert answer.confident is True
        assert answer.detail["label"] == "bottle"
        assert answer.detail["reason"] == "named"

    def test_a_pointed_question_is_never_answered_as_knowledge(self) -> None:
        # Measured on a real frame the day this shipped: the detector read `oven`
        # at 0.615 - over the confirm bar - on a desk with no oven on it, and the
        # tier said "That looks like an oven." A listener cannot tell a hedged name
        # from a certain one, so the branch with nothing to check the detector
        # against is exactly the branch that must not sound certain.
        detector = FakeDetector([detection("oven", 0.615)])
        vision = FastVision(Grab([synthetic_hand(0)]),
                            detector_factory=lambda: detector)

        pointed = vision.answer("What is this?")
        asked = vision.answer("Is this an oven?")

        assert pointed.confident is False
        # The asked-class branch keeps its 0.55 confirm bar for now because the
        # listener put a claim on the table to check, and the negative control
        # ("Is this a cup?" over that same frame) refuses correctly. That bar is
        # under review, not validated: every detection measured on unattended
        # frames so far has been wrong, up to and including this 0.615, and only
        # the held-target cases can say where the real line is.
        assert asked.confident is True
        assert asked.text == "Yes, that is an oven."

    def test_only_unsure_candidates_are_reported_as_uncertain(self) -> None:
        detector = FakeDetector([detection("book", 0.44), detection("cup", 0.41)])
        vision = FastVision(Grab([synthetic_hand(0)]),
                            detector_factory=lambda: detector)

        answer = vision.answer("What is this?")

        assert answer.confident is False
        assert "cannot name that with confidence" in answer.text
        assert "book at 0.44" in answer.text
        assert "cup at 0.41" in answer.text
        # Measured live 2026-10-19: a real phone ask reached this branch and said
        # "the closest I can get is cell phone", but the journal could not show the
        # score because only the sentence carried it. The strongest candidate is now
        # evidence in the detail too, so a bench read can tell a 0.44 from a 0.54 -
        # the difference between a bar that is too high and an eye that is blind.
        assert answer.detail["label"] == "book"
        assert answer.detail["score"] == 0.44

    def test_a_vowel_initial_class_gets_the_article_it_sounds_like(self) -> None:
        # Measured live on the Pi 2026-10-16: the tier said "That looks like
        # a oven." on a real frame. The number can be wrong on a hard scene;
        # the English has no excuse.
        detector = FakeDetector([detection("orange", 0.8)])
        vision = FastVision(Grab([synthetic_hand(0)]),
                            detector_factory=lambda: detector)

        confirmed = vision.answer("Is this an orange?")
        hedged = vision.answer("Is this a cup?")

        assert confirmed.text == "Yes, that is an orange."
        assert "I cannot see a cup in that" in hedged.text

    def test_an_empty_frame_is_admitted_not_invented(self) -> None:
        vision = FastVision(Grab([synthetic_hand(0)]),
                            detector_factory=lambda: FakeDetector([]))

        answer = vision.answer("What is this?")

        assert answer.confident is False
        assert answer.text == "I cannot make out anything I recognise in that."

    def test_a_sure_object_in_the_middle_is_named_as_fact(self) -> None:
        detector = FakeDetector([detection("bottle", 0.9,
                                           box=(0.4, 0.4, 0.7, 0.8))])
        vision = FastVision(Grab([synthetic_hand(0)]),
                            detector_factory=lambda: detector)

        answer = vision.answer("What is this?")

        assert answer.text == "That is a bottle."
        assert answer.confident is True
        assert answer.detail["reason"] == "named"
        assert answer.detail["score"] == 0.9

    def test_a_centred_object_between_the_two_bars_is_read_not_stated(self) -> None:
        # 0.62 is the oven number: above the general confirm bar, below the
        # pointing bar, and measured wrong on a real desk. The name is still worth
        # saying - it is just not worth saying as fact.
        detector = FakeDetector([detection("bottle", 0.62,
                                           box=(0.4, 0.4, 0.7, 0.8))])
        vision = FastVision(Grab([synthetic_hand(0)]),
                            detector_factory=lambda: detector)

        answer = vision.answer("What is this?")

        assert answer.text == "That looks like a bottle."
        assert answer.confident is False
        assert answer.detail["reason"] == "below-point-bar"

    def test_the_phantom_name_the_corpus_actually_produced_is_not_a_fact(self) -> None:
        # 0.7076 is not a made-up number: it is the score the deployed detector gave
        # `oven`, dead centre, on the second stored frame of a burst of a desk with
        # nothing readable on it (measured 2026-10-19 on the board). It is what broke
        # the first version of the pointing bar, and a hedge is the only true answer
        # the model has for it.
        detector = FakeDetector([detection("oven", 0.7076,
                                           box=(0.4, 0.4, 0.7, 0.8))])
        vision = FastVision(Grab([synthetic_hand(0)]),
                            detector_factory=lambda: detector)

        answer = vision.answer("What is this?")

        assert answer.text == "That looks like an oven."
        assert answer.confident is False
        assert answer.detail["reason"] == "below-point-bar"
        assert answer.detail["bar"] == 0.8

    def test_two_rivals_in_the_middle_are_reported_as_an_ambiguity(self) -> None:
        # Non-overlapping boxes, because the tracker would fold an overlapping pair
        # into one sighting and the tier would never see a contest.
        detector = FakeDetector([
            detection("cup", 0.8, box=(0.36, 0.36, 0.5, 0.64)),
            detection("bottle", 0.78, box=(0.52, 0.4, 0.66, 0.6))])
        vision = FastVision(Grab([synthetic_hand(0)]),
                            detector_factory=lambda: detector)

        answer = vision.answer("What is this?")

        assert "a bottle and a cup" in answer.text
        assert "which one you mean" in answer.text
        assert answer.confident is False
        assert answer.detail["reason"] == "ambiguous-pointing"

    def test_a_much_weaker_neighbour_is_not_competition(self) -> None:
        # A 0.6 shadow of a cup next to a 0.92 bottle is not a second candidate for
        # the pointing hand, and refusing to answer here would be the robot
        # hedging the object the operator is clearly holding up.
        detector = FakeDetector([
            detection("bottle", 0.92, box=(0.36, 0.36, 0.5, 0.64)),
            detection("cup", 0.6, box=(0.52, 0.4, 0.66, 0.6))])
        vision = FastVision(Grab([synthetic_hand(0)]),
                            detector_factory=lambda: detector)

        answer = vision.answer("What is this?")

        assert answer.text == "That is a bottle."
        assert answer.confident is True

    def test_a_sure_thing_only_at_the_frame_edge_hands_over_an_instruction(self) -> None:
        detector = FakeDetector([detection("bottle", 0.9, box=(0.0, 0.0, 0.2, 0.2))])
        vision = FastVision(Grab([synthetic_hand(0)]),
                            detector_factory=lambda: detector)

        answer = vision.answer("What is this?")

        assert "edge of my view" in answer.text
        assert "Hold it in front of me and ask again" in answer.text
        assert answer.confident is False
        assert answer.detail["reason"] == "off-centre"
        assert answer.detail["label"] == "bottle"

    def test_a_thing_named_off_the_optical_axis_is_still_named(self) -> None:
        # Four real frames of a person standing in front of the robot put the box
        # centre at x=0.733, y=0.58 and scored it 0.905-0.939 - and the sixth-of-the-
        # view band refused every one of them as "at the edge of my view", which is a
        # story about the gate, not about the frame.
        detector = FakeDetector([detection("person", 0.905,
                                           box=(0.60, 0.36, 0.86, 0.80))])
        vision = FastVision(Grab([synthetic_hand(0)]), detector_factory=lambda: detector)

        answer = vision.answer("What is this?")

        assert answer.text == "That is a person."
        assert answer.confident is True
        assert answer.detail["reason"] == "named"

    def test_the_pointing_bar_is_a_setting_not_a_constant(self) -> None:
        config = SimpleNamespace(pointing_confirm_confidence=0.5)
        detector = FakeDetector([detection("bottle", 0.62,
                                          box=(0.4, 0.4, 0.7, 0.8))])
        vision = FastVision(Grab([synthetic_hand(0)]), config=config,
                            detector_factory=lambda: detector)

        answer = vision.answer("What is this?")

        assert answer.text == "That is a bottle."
        assert answer.confident is True

    def test_an_asked_label_is_answered_exactly_as_before(self) -> None:
        # The negative control on the whole change: the pointing bar belongs to the
        # branch with nothing to check, and must not move the branch where the
        # listener named the thing. 0.62 still gets a plain "yes" here.
        detector = FakeDetector([detection("bottle", 0.62, box=(0.4, 0.4, 0.7, 0.8))])
        vision = FastVision(Grab([synthetic_hand(0)]),
                            detector_factory=lambda: detector)

        answer = vision.answer("Is this a bottle?")

        assert answer.text == "Yes, that is a bottle."
        assert answer.confident is True

    def test_one_look_is_enough_when_the_first_eye_named_something(self) -> None:
        detector = FakeDetector([detection("bottle", 0.9, box=(0.4, 0.4, 0.7, 0.8))])
        grab = Grab([synthetic_hand(0), synthetic_hand(1)])
        vision = FastVision(grab, detector_factory=lambda: detector)

        answer = vision.answer("What is this?")

        assert answer.confident is True
        # The retry is only for a look that could not say it with confidence: a
        # second inference is ~1 s on this board and would buy nothing here.
        assert grab.hints == ["human"]
        assert detector.calls == 1

    def test_a_pointed_ask_the_first_eye_cannot_name_reads_the_other_eye(
        self,
    ) -> None:
        # Measured defect this closes: the USB eye is narrow enough to cut a held
        # hand at the frame edge and the CSI eye covers the whole bench, so an
        # operator showing the robot an object has no way of knowing which of the
        # two is pointed at it. Nothing was said to be wrong about the frame that
        # the second camera cannot see - and it records both eyes in the answer.
        detector = EyeDetector({7: [], 9: [detection("bottle", 0.9,
                                                    box=(0.4, 0.4, 0.7, 0.8))]})
        grab = Grab([flat_frame(7), flat_frame(9)])
        vision = FastVision(grab, detector_factory=lambda: detector)

        answer = vision.answer("What is this?")

        assert answer.text == "That is a bottle."
        assert answer.confident is True
        assert answer.role == "ground"
        assert answer.detail["looked_with"] == ["human", "ground"]
        assert answer.detail["first_eye"]["reason"] == "empty"
        assert grab.hints == ["human", "ground"]

    def test_a_weak_name_from_the_first_eye_still_buys_a_second_look(self) -> None:
        # Measured on the stored corpus: the USB eye read `oven` at 0.615 on a desk
        # holding no oven, and under the first version of the retry that hedge was
        # final - a label of any strength stopped the second camera from being read.
        # A hedged name is exactly when the wide eye is worth asking.
        detector = EyeDetector({
            7: [detection("oven", 0.615, box=(0.4, 0.4, 0.7, 0.8))],
            9: [detection("bottle", 0.9, box=(0.4, 0.4, 0.7, 0.8))],
        })
        grab = Grab([flat_frame(7), flat_frame(9)])
        vision = FastVision(grab, detector_factory=lambda: detector)

        answer = vision.answer("What is this?")

        assert answer.text == "That is a bottle."
        assert answer.confident is True
        assert answer.role == "ground"
        assert answer.detail["first_eye"]["reason"] == "below-point-bar"

    def test_a_hedge_is_not_traded_for_a_weaker_hedge(self) -> None:
        # Two eyes, two weak readings, neither above the pointing bar. The better
        # reading is the one already in hand; swapping it for the other eye's lower
        # score would make the answer change with the order the cameras were asked.
        detector = EyeDetector({
            7: [detection("oven", 0.62, box=(0.4, 0.4, 0.7, 0.8))],
            9: [detection("book", 0.58, box=(0.4, 0.4, 0.7, 0.8))],
        })
        grab = Grab([flat_frame(7), flat_frame(9)])
        vision = FastVision(grab, detector_factory=lambda: detector)

        answer = vision.answer("What is this?")

        assert answer.text == "That looks like an oven."
        assert answer.role == "human"
        assert answer.detail["looked_with"] == ["human", "ground"]
        assert "both_eyes_empty" not in answer.detail

    def test_the_second_look_is_not_taken_without_budget(self) -> None:
        # The retry is a whole second of inference, so it is only taken while the
        # tier's own deadline still has room for it. A robot that is going to be late
        # says the first true thing it has instead.
        detector = EyeDetector({
            7: [detection("oven", 0.615, box=(0.4, 0.4, 0.7, 0.8))],
            9: [detection("bottle", 0.9, box=(0.4, 0.4, 0.7, 0.8))],
        })
        grab = Grab([flat_frame(7), flat_frame(9)])
        vision = FastVision(grab, deadline_s=0.2, detector_factory=lambda: detector)

        answer = vision.answer("What is this?")

        assert grab.hints == ["human"]
        assert answer.detail["second_eye"] == "skipped-no-budget"
        assert answer.text == "That looks like an oven."

    def test_a_slow_first_look_does_not_buy_a_late_second_one(self) -> None:
        # Measured on the board with the real 2.5 s deadline: a first look that took
        # 1.9 s under service load still left more than the flat 1 s retry budget, so
        # the retry ran and the answer arrived at 3.9 s - past the promise the tier
        # makes out loud. A second inference costs roughly what the first one cost, so
        # the time left has to cover that as well, not just a number off a datasheet.
        detector = SlowFirstLookDetector(
            {7: [detection("oven", 0.615, box=(0.4, 0.4, 0.7, 0.8))],
             9: [detection("bottle", 0.9, box=(0.4, 0.4, 0.7, 0.8))]},
            delay_s=1.5)
        grab = Grab([flat_frame(7), flat_frame(9)])
        vision = FastVision(grab, deadline_s=2.7, detector_factory=lambda: detector)

        answer = vision.answer("What is this?")

        assert detector.calls == 1
        assert grab.hints == ["human"]
        assert answer.detail["second_eye"] == "skipped-no-budget"

    def test_an_object_no_eye_can_name_is_still_admitted(self) -> None:
        detector = EyeDetector({7: [], 9: []})
        grab = Grab([flat_frame(7), flat_frame(9)])
        vision = FastVision(grab, detector_factory=lambda: detector)

        answer = vision.answer("What is this?")

        assert answer.confident is False
        assert answer.text == "I cannot make out anything I recognise in that."
        assert answer.detail["looked_with"] == ["human", "ground"]

    def test_a_word_outside_the_vocabulary_never_costs_a_second_look(self) -> None:
        # The refusal is knowledge about the model, not about the bench: no camera
        # can supply a class the file does not contain, so looking twice would be a
        # slower way of saying the same true thing.
        detector = FakeDetector([detection("book", 0.9)])
        grab = Grab([synthetic_hand(0), synthetic_hand(1)])
        vision = FastVision(grab, detector_factory=lambda: detector)

        answer = vision.answer("Is this a box?")

        assert answer.confident is True
        assert answer.detail["reason"] == "label-not-in-vocabulary"
        assert grab.hints == ["human"]
        assert detector.calls == 0

    def test_a_missing_detector_falls_through_to_the_vlm(self) -> None:
        vision = FastVision(Grab([synthetic_hand(0)]), config=None)

        answer = vision.answer("Is this a box?")

        assert answer.available is False
        assert answer.confident is False
        assert "detector" in answer.detail["reason"]

    def test_a_simulated_frame_stays_labelled_simulated(self) -> None:
        detector = FakeDetector([detection("cup", 0.9)])
        vision = FastVision(Grab([synthetic_hand(0)], simulated=True),
                            detector_factory=lambda: detector)

        answer = vision.answer("Is this a cup?")

        assert answer.simulated is True


class TestCountTier:
    """A tally is the one visual answer an operator can check at a glance."""

    def _vision(self, detections: list[Detection]) -> FastVision:
        return FastVision(Grab([bgr_swatch(20, 30, 210)]),
                          detector_factory=lambda: FakeDetector(detections))

    def test_two_cups_and_a_bottle_are_counted_by_class(self) -> None:
        vision = self._vision([
            detection("cup", 0.90, box=(0.05, 0.1, 0.3, 0.4)),
            detection("bottle", 0.85, box=(0.4, 0.3, 0.55, 0.7)),
            detection("cup", 0.80, box=(0.7, 0.1, 0.95, 0.4)),
        ])

        answer = vision.answer("How many cups are there?")

        assert answer.tier == COUNT
        assert answer.text == "I see two cups."
        assert answer.confident is True
        assert answer.detail["tally"] == {"cup": 2}

    def test_a_total_counts_every_class_in_view(self) -> None:
        vision = self._vision([
            detection("cup", 0.90, box=(0.05, 0.1, 0.3, 0.4)),
            detection("bottle", 0.85, box=(0.4, 0.3, 0.55, 0.7)),
            detection("cup", 0.80, box=(0.7, 0.1, 0.95, 0.4)),
        ])

        answer = vision.answer("How many objects do you see?")

        assert answer.text == ("I can see three things I recognise: "
                               "two cups and a bottle.")

    def test_a_word_for_one_class_is_said_as_one(self) -> None:
        vision = self._vision([detection("cup", 0.90,
                                         box=(0.1, 0.1, 0.3, 0.3))])

        answer = vision.answer("How many cups are there?")

        assert answer.text == ("I see one cup on the left side of my view, "
                               "near the top.")

    def test_no_sighting_is_an_honest_zero(self) -> None:
        vision = self._vision([detection("bottle", 0.90,
                                         box=(0.4, 0.3, 0.55, 0.7))])

        answer = vision.answer("How many cups do you see?")

        assert answer.text == "I do not see any cups in that."
        assert answer.confident is True

    def test_a_box_below_the_speak_bar_is_a_maybe_not_a_count(self) -> None:
        # The bar is 0.55 by default: a 0.45 cup is a thing the detector saw and
        # is not sure of. Counting it would turn a guess into a number.
        vision = self._vision([detection("cup", 0.45,
                                         box=(0.1, 0.1, 0.3, 0.3))])

        answer = vision.answer("How many cups are there?")

        assert answer.confident is False
        assert "might see a cup" in answer.text
        assert answer.detail["tally"] == {"cup": 0}

    def test_a_class_the_model_cannot_produce_is_not_counted_as_zero(self) -> None:
        # "Pencil" is not one of the 80 COCO classes. Saying "none" would be a
        # claim about the bench; the truth here is a claim about the model, so the
        # tier declines and the caller can fall back.
        vision = self._vision([detection("cup", 0.90)])

        answer = vision.answer("How many pencils are there?")

        assert answer.available is False
        assert answer.text == ""
        assert answer.detail["reason"] == "label-not-in-vocabulary"

    def test_a_spoken_synonym_and_plural_reach_the_class(self) -> None:
        vision = self._vision([
            detection("wine glass", 0.90, box=(0.05, 0.1, 0.25, 0.5)),
            detection("wine glass", 0.85, box=(0.6, 0.1, 0.8, 0.5)),
        ])

        answer = vision.answer("How many glasses are on the table?")

        assert answer.text == "I see two wine glasses."

    def test_no_detector_is_reported_not_answered(self) -> None:
        vision = FastVision(Grab([bgr_swatch(20, 30, 210)]))

        answer = vision.answer("How many cups are there?")

        assert answer.available is False
        assert "not configured" in answer.detail["reason"]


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


class TestSceneComposition:
    """`answer_scene` is the model-free answer to "what do you see?".

    It exists so an open ask on a board with the VLM switched off still gets
    something true. Every test here guards the line between "recognised" and
    "understood": the sentence must end by admitting it is only a list.
    """

    def test_one_detector_run_names_objects_and_counts_people(self) -> None:
        detector = FakeDetector([detection("cup"), detection("person")])
        vision = FastVision(Grab([bgr_swatch(20, 30, 210)]),
                            detector_factory=lambda: detector)

        answer = vision.answer_scene("What do you see?")

        assert answer.tier == SCENE
        assert answer.confident is True
        assert "cup" in answer.text
        assert "one person" in answer.text
        assert answer.text.endswith("That is all I recognised.")
        assert answer.detail["recognised_only"] is True
        assert answer.detail["people"] == 1
        assert answer.detail["objects"] == ["cup"]
        assert detector.calls == 1

    def test_nothing_recognised_is_said_as_nothing(self) -> None:
        mixed = np.zeros((120, 120, 3), dtype=np.uint8)
        mixed[:40] = (20, 30, 210)
        mixed[40:80] = (30, 200, 40)
        mixed[80:] = (210, 60, 30)
        vision = FastVision(Grab([mixed]),
                            detector_factory=lambda: FakeDetector([]))

        answer = vision.answer_scene("What do you see?")

        assert answer.confident is True
        assert answer.text == "I cannot make out anything I am sure of in that."

    def test_a_marginal_detection_is_not_spoken_as_a_thing(self) -> None:
        # Measured on 24 unattended real frames (2026-10-16): the detector's only
        # claims scored 0.40-0.53 and every one was wrong - a nutrition pouch
        # became a "book". The composition must keep that out of the sentence and
        # still show it in the evidence.
        detector = FakeDetector([detection("book", score=0.5),
                                 detection("person", score=0.4)])
        vision = FastVision(Grab([bgr_swatch(20, 30, 210)]),
                            detector_factory=lambda: detector)

        answer = vision.answer_scene("What do you see?")

        assert "book" not in answer.text
        assert "person" not in answer.text
        assert answer.detail["objects"] == []
        assert answer.detail["people"] == 0
        assert [item["label"] for item in answer.detail["below_threshold"]] == [
            "book", "person"]
        # The colour reader is independent of the detector and still true.
        assert "red" in answer.text

    def test_a_missing_detector_refuses_instead_of_naming_colours(self) -> None:
        # The composition promises objects, people and colour together. With no
        # detector the sentence it could say is true but read as a complete look,
        # so it refuses and gives the reason instead.
        vision = FastVision(Grab([bgr_swatch(20, 30, 210)]), config=None)

        answer = vision.answer_scene("What do you see?")

        assert answer.available is False
        assert answer.confident is False
        assert "detector" in answer.detail["reason"]
        assert answer.text == ""

    def test_a_crashing_detector_is_not_reported_as_an_empty_room(self) -> None:
        class Broken:
            def detect(self, array):
                raise RuntimeError("onnxruntime not importable")

        vision = FastVision(Grab([bgr_swatch(20, 30, 210)]),
                            detector_factory=lambda: Broken())

        answer = vision.answer_scene("What do you see?")

        assert answer.available is False
        assert "onnxruntime" in answer.detail["reason"]

    def test_no_frame_is_reported_as_cant_look(self) -> None:
        vision = FastVision(lambda hint=None: fails(hint))

        answer = vision.answer_scene("What do you see?")

        assert answer.available is False
        assert answer.confident is False
        assert "5000 ms old" in answer.detail["reason"]

    def test_a_simulated_frame_stays_labelled(self) -> None:
        vision = FastVision(Grab([bgr_swatch(20, 30, 210)], simulated=True),
                            detector_factory=lambda: FakeDetector([]))

        answer = vision.answer_scene("What do you see?")

        assert answer.simulated is True
        assert answer.as_dict()["simulated"] is True

    def test_a_floor_question_uses_the_ground_eye(self) -> None:
        grab = Grab([bgr_swatch(20, 30, 210)])
        vision = FastVision(grab)

        vision.answer_scene("What do you see on the ground?")

        assert grab.hints[0] == "ground"


class TestFingerEvidenceDump:
    """Every finger answer keeps the frame it judged, so a refusal is checkable."""

    def test_a_finger_answer_keeps_its_frame_and_numbers(self, tmp_path, monkeypatch):
        # Measured 2026-11-23: three rounds of bench guesses about a background that
        # had learned a hand could not be settled because the tier did not keep the
        # frame it had judged. The dump is the evidence a spoken refusal needs.
        import json
        import tempfile

        from app.perception.vision.tiers import TierAnswer

        monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
        fast = FastVision.__new__(FastVision)
        frame = np.zeros((24, 32, 3), dtype=np.uint8)
        answer = TierAnswer(tier=FINGERS, text="I cannot see a hand.", confident=True,
                            role="ground",
                            detail={"fingers": None, "reason": "no-hand",
                                    "vision": {"ready": True, "frames_seen": 40}})
        fast._save_finger_evidence("ground", frame, answer, False)
        png = tmp_path / "finger_ground.png"
        txt = tmp_path / "finger_ground.txt"
        assert png.is_file() and png.stat().st_size > 50
        saved = json.loads(txt.read_text(encoding="utf-8"))
        assert saved["detail"]["reason"] == "no-hand"
        assert saved["detail"]["vision"]["frames_seen"] == 40
        assert saved["frame"] == [24, 32, 3]

    def test_an_absent_frame_writes_nothing(self, tmp_path, monkeypatch):
        import tempfile

        from app.perception.vision.tiers import TierAnswer

        monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
        fast = FastVision.__new__(FastVision)
        answer = TierAnswer(tier=FINGERS, text="no frame", confident=False)
        fast._save_finger_evidence("ground", None, answer, False)
        assert not list(tmp_path.iterdir())
