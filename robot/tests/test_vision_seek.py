"""The `seek` tier: "find the bottle" answered as a goal read, honestly.

A seek is the mirror image of a `where` question: instead of assuming a thing is
in view and asking where it sits, it has to say whether there was anything to
find at all, and only some reasons for not finding one justify sweeping the room.
These tests reuse the `test_vision_tiers.py` harness (its fake `grab`, fake
detector, config object, `TierAnswer` assertions) and pin the truthfulness rules
that make a seek safe to speak (AGENTS.md rule 2):

  * a real find names the class and its place in the view, and the structured goal
    read carries no angle or distance claim (a frame offset is not a bearing);
  * an unknown word is refused as a fact about the detector's vocabulary - the
    seeking verb is never quoted as a class the model failed to recognise;
  * a below-gate sighting is hedged, never spoken as a find;
  * an honest empty/not-in-view look says there is no such thing in view, hedged
    that the detector misses things;
  * a stale look is refused BEFORE any sighting is spoken, and a cache hit inside
    the window is not the same fact as "too old";
  * a detector that raises is a tool fault, never an empty bench;
  * asking twice pays for one inference.

Nothing here implies a motor value: this is perception only.
"""

from __future__ import annotations

import numpy as np
import pytest

from app.perception.vision import tiers
from app.perception.vision.awareness import AwarenessItem, SceneSnapshot
from app.perception.vision.goal import (
    ALIGN_CENTRED,
    ALIGN_LEFT,
    ALIGN_RIGHT,
    GoalRead,
    read_goal,
)
from app.perception.vision.models import Detection
from app.perception.vision.tiers import SEEK, FastVision, resolve_tier

BACKGROUND_BGR = (140, 90, 60)


def blank_frame(size: int = 120) -> np.ndarray:
    image = np.zeros((size, size, 3), dtype=np.uint8)
    image[:, :] = BACKGROUND_BGR
    return image


def detection(label: str, score: float = 0.72,
              box: tuple[float, float, float, float] = (0.1, 0.1, 0.5, 0.6)
              ) -> Detection:
    return Detection(class_id=label, confidence=score,
                     x_min=box[0], y_min=box[1], x_max=box[2], y_max=box[3],
                     simulated=False)


class CountingDetector:
    """A detector that reports its own vocabulary and counts how often it ran."""

    def __init__(self, detections, class_names: tuple[str, ...]) -> None:
        self.detections = list(detections)
        self.class_names = tuple(class_names)
        self.calls = 0

    def detect(self, array) -> list[Detection]:
        self.calls += 1
        return list(self.detections)


class RaisingDetector(CountingDetector):
    def detect(self, array) -> list[Detection]:
        self.calls += 1
        raise RuntimeError("onnxruntime is not importable")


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


def seek_vision(detections, class_names=("bottle", "cup", "book"), *,
                simulated: bool = False, config=None, detector_cls=CountingDetector):
    detector = detector_cls(detections, class_names)
    vision = FastVision(Grab([blank_frame()], simulated=simulated),
                        detector_factory=lambda: detector,
                        config=config)
    return vision, detector


class FakeAwareness:
    """A pre-labelled awareness layer: no detector, no inference, just a read."""

    def __init__(self, snapshot: SceneSnapshot | None) -> None:
        self._snapshot = snapshot
        self.observed = 0

    def observe(self, array, *, role="human", simulated=False, timestamp_ms=0):
        self.observed += 1
        return self._snapshot

    def latest(self) -> SceneSnapshot | None:
        return self._snapshot

    def status(self) -> dict:
        return {"has_snapshot": self._snapshot is not None}


def snapshot_with(*, name="bottle", confidence=0.8,
                  box=(0.1, 0.1, 0.5, 0.6), stale=False, frame_age_ms=0,
                  simulated=False, reason="ok", gated=True) -> SceneSnapshot:
    """A one-item snapshot whose only variable is the honesty flag under test."""
    cx, cy = (box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0
    item = AwarenessItem(
        name=name, confidence=confidence, box=box, center=(cx, cy),
        side=("left" if cx < 1 / 3 else "right" if cx >= 2 / 3 else "centre"),
        height=("top" if cy < 1 / 3 else "bottom" if cy >= 2 / 3 else "middle"),
        track_id=1,
    )
    counts = {name: 1} if gated and confidence >= 0.55 else {}
    return SceneSnapshot(
        items=(item,), counts=counts, summary="I can see a bottle.",
        camera="human", simulated=simulated, captured_ms=0,
        frame_age_ms=frame_age_ms, confidence=confidence, reason=reason,
        stale=stale,
    )


class TestSeekRouting:
    """Which sentences the tier reads as a seek, and which it must not steal."""

    @pytest.mark.parametrize("question", [
        "find the bottle",
        "look for the remote",
        "can you find the cup",
        "please locate my mug",
        "search for a chair",
    ])
    def test_a_looking_order_resolves_to_seek(self, question: str) -> None:
        assert resolve_tier(question) == SEEK

    def test_a_position_question_stays_where_not_objects(self) -> None:
        # The load-bearing ordering: with `objects` first, "where is the bottle?"
        # was answered as a list of everything in view.
        assert resolve_tier("where is the bottle?") == tiers.WHERE
        assert resolve_tier("where is the bottle?") != SEEK

    def test_a_person_ask_for_a_place_is_not_answered_as_a_headcount(self) -> None:
        # Measured on the Pi 2026-10-19 against six real frames of a person: the
        # headcount tier matched the word "person" first, so "where is the person?"
        # and "find the person" were both spoken as "I see one person." A count is
        # not a place, and a seek order needs the alignment a caller acts on.
        assert resolve_tier("where is the person?") == tiers.WHERE
        assert resolve_tier("find the person") == SEEK

    def test_a_person_ask_for_a_number_stays_with_the_headcount(self) -> None:
        # The questions the acceptance list actually asks must not move.
        assert resolve_tier("how many people are there?") == tiers.PERSON
        assert resolve_tier("is there a person in front of you?") == tiers.PERSON

    def test_an_object_list_is_still_objects(self) -> None:
        assert resolve_tier("what objects are here?") == tiers.OBJECTS

    def test_a_description_is_still_the_vlms(self) -> None:
        assert resolve_tier("describe what you see") is None

    @pytest.mark.parametrize("question", [
        "search the web for news",
        "you will find that running is fun",
        "find out the time",
    ])
    def test_a_looking_word_that_asks_for_nothing_is_not_seek(self, question: str) -> None:
        assert resolve_tier(question) != SEEK

    def test_a_web_search_is_left_for_the_lookup_branch_entirely(self) -> None:
        assert resolve_tier("search the web for news") is None

    def test_a_mid_sentence_verb_does_not_turn_smalltalk_into_a_seek(self) -> None:
        # "you will find that running is fun" carries the verb and names nothing
        # the camera could hold; a refusal about the vocabulary would be a non
        # sequitur read aloud.
        assert resolve_tier("you will find that running is fun") is None

    def test_find_out_idiom_is_not_a_thing_to_look_for(self) -> None:
        assert resolve_tier("find out the time") is None

    def test_a_seek_uses_the_awareness_eye(self) -> None:
        grab = Grab([blank_frame()])
        FastVision(grab, detector_factory=lambda: CountingDetector([], ("bottle",))) \
            .answer("find the bottle")
        # Seek is an object question, so it follows `awareness_camera` (human).
        assert grab.hints[0] == "human"


class TestSeekFound:
    def test_a_found_object_names_the_class_and_its_place(self) -> None:
        vision, detector = seek_vision([detection("bottle", 0.8)])

        answer = vision.answer("find the bottle")

        assert answer is not None and answer.tier == SEEK
        assert answer.available is True
        assert answer.confident is True
        assert "bottle" in answer.text
        assert "left" in answer.text  # box centre 0.3 -> left third of the view
        assert detector.calls == 1

    def test_a_found_person_is_reported_as_a_place_not_a_number(self) -> None:
        # The routing hole this tier had on the Pi: a person ask was answered with
        # a headcount. A seek about a person still owes a place.
        vision, detector = seek_vision(
            [detection("person", 0.92, box=(0.6, 0.45, 0.9, 0.75))],
            class_names=("person", "bottle"))

        answer = vision.answer("find the person")

        assert answer is not None and answer.tier == SEEK
        assert "person" in answer.text
        assert answer.confident is True
        # centre x 0.75 -> a quarter of the view to the right of the middle.
        assert answer.detail["goal"]["align"] == ALIGN_RIGHT
        assert detector.calls == 1

    def test_the_goal_read_carries_no_angle_or_distance_claim(self) -> None:
        vision, _ = seek_vision([detection("bottle", 0.8)])

        answer = vision.answer("find the bottle")

        goal = answer.detail["goal"]
        assert goal["seen"] is True
        assert goal["align"] == ALIGN_LEFT
        assert goal["offset_x"] == pytest.approx(-0.2)
        assert goal["confidence"] == 0.8
        # A frame fraction is not a bearing and one monocular box is not metres.
        assert goal["angle_claim"] is False
        assert goal["distance_claim"] is False

    def test_a_centred_object_promises_no_turn(self) -> None:
        vision, _ = seek_vision([detection("bottle", 0.9, box=(0.4, 0.4, 0.6, 0.6))])

        answer = vision.answer("find the bottle")

        assert answer.detail["goal"]["align"] == ALIGN_CENTRED
        assert "I would have to turn" not in answer.text


class TestSeekUnknownClass:
    def test_the_refusal_is_about_the_vocabulary_not_the_verb(self) -> None:
        # "search for my keys": a refusal that quoted "search" would blame the
        # detector for a word the operator only used to ask.
        vision, detector = seek_vision([detection("cup", 0.9)],
                                       class_names=("cup", "bottle"))

        answer = vision.answer("search for my keys")

        assert answer.tier == SEEK
        assert answer.detail["reason"] == "label-not-in-vocabulary"
        assert '"keys"' in answer.text
        # The verb the operator used to ask is never quoted as a class the
        # detector failed to recognise.
        assert '"search"' not in answer.text
        assert '"for"' not in answer.text

    def test_an_unknown_class_refusal_runs_no_inference(self) -> None:
        # The vocabulary is a fact about the model, so it answers before any frame
        # is looked at, and it claims nothing about the scene.
        vision, detector = seek_vision([detection("cup", 0.9)],
                                       class_names=("cup", "bottle"))

        answer = vision.answer("search for my keys")

        assert detector.calls == 0
        assert "in what I can see" not in answer.text
        assert "I have found" not in answer.text


class TestSeekLowConfidence:
    def test_a_below_gate_sighting_is_hedged_not_a_find(self) -> None:
        # 0.44 is over the detector's own threshold and under the speak bar, so it
        # is a hedge, never a sighting to steer toward.
        vision, _ = seek_vision([detection("bottle", 0.44)])

        answer = vision.answer("find the bottle")

        assert answer.confident is False
        assert answer.available is True
        assert "not sure" in answer.text.lower()
        assert "I have found" not in answer.text
        assert answer.detail["goal"]["seen"] is False
        assert answer.detail["goal"]["reason"] == "low-confidence"

    def test_a_weak_other_class_never_becomes_a_zero_score_hedge(self) -> None:
        # The bench read `cup` at 0.44 and nothing else; asked for a bottle the
        # robot must state an absence, not hedge over a sighting of 0.00 (which is
        # what it said on the board before this was fixed).
        vision, _ = seek_vision([detection("cup", 0.44)])

        answer = vision.answer("find the bottle")

        assert answer.detail["goal"]["reason"] == "not-in-view"
        assert "0.00" not in answer.text
        assert "There is no bottle in what I can see" in answer.text


class TestSeekEmptyLook:
    def test_an_honest_absence_says_there_is_none_here(self) -> None:
        vision, _ = seek_vision([])

        answer = vision.answer("find the bottle")

        assert "There is no bottle in what I can see" in answer.text
        assert "detector misses things" in answer.text
        assert answer.confident is True

    def test_a_confidently_absent_look_is_an_honest_absence(self) -> None:
        # An empty look that worked is `empty`/`not-in-view`, the two reasons that
        # justify sweeping the room - and never a claim that the way is clear.
        vision, _ = seek_vision([])

        answer = vision.answer("find the bottle")
        goal = answer.detail["goal"]

        assert goal["seen"] is False
        assert goal["reason"] in ("empty", "not-in-view")
        assert goal["stale"] is False and goal["simulated"] is False
        assert goal["actionable"] is False


class TestSeekStale:
    def test_a_stale_look_is_refused_before_any_sighting(self) -> None:
        # This is the "do not answer from stale frames" rule: the class is present
        # in the cached snapshot, and it still must not be spoken as found.
        config = type("Cfg", (), {"awareness_cache_ms": 1000,
                                  "awareness_camera": "human"})()
        vision, _ = seek_vision([], config=config)
        vision._detector = CountingDetector([detection("bottle", 0.9)],
                                            ("bottle",))
        vision._awareness = FakeAwareness(snapshot_with(stale=True, frame_age_ms=5000))

        answer = vision.answer("find the bottle")

        assert answer.tier == SEEK
        assert answer.confident is False
        assert answer.detail["reason"] == "stale"
        assert "5000 ms old" in answer.text
        assert "I have found" not in answer.text

    def test_goal_read_marks_stale_only_past_the_window(self) -> None:
        config = type("Cfg", (), {"awareness_cache_ms": 1000,
                                  "awareness_camera": "human"})()
        vision, _ = seek_vision([], config=config)
        vision._detector = CountingDetector([detection("bottle", 0.9)], ("bottle",))
        vision._awareness = FakeAwareness(
            snapshot_with(stale=True, frame_age_ms=5000))

        goal = vision.goal_read("find the bottle")

        assert goal is not None
        assert goal["stale"] is True
        # The cache hit itself is a separate fact from "too old to act on".
        assert goal["from_cache"] is True

    def test_a_cache_hit_inside_the_window_is_current_not_stale(self) -> None:
        config = type("Cfg", (), {"awareness_cache_ms": 1000,
                                  "awareness_camera": "human"})()
        vision, _ = seek_vision([], config=config)
        vision._detector = CountingDetector([detection("bottle", 0.9)], ("bottle",))
        vision._awareness = FakeAwareness(
            snapshot_with(stale=True, frame_age_ms=200))

        goal = vision.goal_read("find the bottle")

        assert goal["stale"] is False
        assert goal["from_cache"] is True
        assert goal["seen"] is True


class TestSeekSimulated:
    def test_a_simulated_frame_is_neither_a_find_nor_a_licence_to_search(self) -> None:
        vision, _ = seek_vision([detection("bottle", 0.9)], simulated=True)

        answer = vision.answer("find the bottle")

        assert answer.confident is False
        assert answer.simulated is True
        assert answer.detail["reason"] == "simulated"
        assert "I have found" not in answer.text


class TestSeekDetectorFault:
    def test_a_raising_detector_is_a_tool_fault_not_an_empty_bench(self) -> None:
        vision, _ = seek_vision([detection("bottle", 0.9)],
                                detector_cls=RaisingDetector)

        answer = vision.answer("find the bottle")

        assert answer.available is False
        assert "onnxruntime" in answer.detail["reason"]
        # Never spoken as a claim about the room.
        assert "There is no bottle" not in answer.text

    def test_a_missing_detector_falls_through_to_the_vlm(self) -> None:
        vision = FastVision(Grab([blank_frame()]), config=None)

        answer = vision.answer("find the bottle")

        assert answer.available is False
        assert "detector" in answer.detail["reason"]


class TestSeekSingleInference:
    def test_a_repeated_ask_pays_for_one_inference(self) -> None:
        vision, detector = seek_vision([detection("bottle", 0.8)])

        first = vision.answer("find the bottle")
        goal = vision.goal_read("find the bottle")

        assert first.detail["goal"]["seen"] is True
        assert goal is not None and goal["seen"] is True
        # `goal_read` reads the cached inference the spoken answer already ran.
        assert detector.calls == 1


class TestAwarenessSnapshot:
    def test_it_is_none_before_anybody_has_looked(self) -> None:
        vision, _ = seek_vision([detection("bottle", 0.8)])

        assert vision.awareness_snapshot() is None

    def test_it_lists_objects_counts_and_is_honest_after_a_look(self) -> None:
        vision, _ = seek_vision([detection("bottle", 0.8)])

        vision.answer("find the bottle")
        snapshot = vision.awareness_snapshot()

        assert snapshot is not None
        assert snapshot["objects"] == ["bottle"]
        assert snapshot["counts"] == {"bottle": 1}
        assert snapshot["simulated"] is False
        # A real look is current: neither "too old" nor "came from cache".
        assert snapshot["stale"] is False
        assert snapshot["from_cache"] is False

    def test_stale_means_too_old_not_came_from_cache(self) -> None:
        config = type("Cfg", (), {"awareness_cache_ms": 1000,
                                  "awareness_camera": "human"})()
        vision, _ = seek_vision([], config=config)
        # A cache hit older than the window: stale True.
        vision._awareness = FakeAwareness(
            snapshot_with(stale=True, frame_age_ms=5000))
        assert vision.awareness_snapshot()["stale"] is True
        # A cache hit inside the window: from_cache True but not stale.
        vision._awareness = FakeAwareness(
            snapshot_with(stale=True, frame_age_ms=200))
        snapshot = vision.awareness_snapshot()
        assert snapshot["from_cache"] is True
        assert snapshot["stale"] is False


class TestGoalReadUnit:
    """`read_goal` in isolation, so the tier's honesty has a unit-level anchor."""

    def test_a_none_snapshot_is_blind_not_empty(self) -> None:
        read = read_goal(None, "bottle", "bottle")
        assert isinstance(read, GoalRead)
        assert read.seen is False
        assert read.reason == "no-snapshot"
        assert read.actionable is False and read.can_sweep is False

    def test_a_no_class_word_is_not_an_absence(self) -> None:
        read = read_goal(snapshot_with(), "keys", None)
        assert read.reason == "not-a-class"
        # A caller that swept the room after this would be turning for nothing.
        assert read.can_sweep is False

    def test_a_real_look_that_missed_the_class_is_sweepable(self) -> None:
        # The look worked (reason ok) and the class was simply not in it: that is
        # the one absence that justifies looking elsewhere.
        read = read_goal(snapshot_with(name="cup"), "bottle", "bottle",
                         min_confidence=0.55)
        assert read.reason == "not-in-view"
        assert read.can_sweep is True and read.seen is False
