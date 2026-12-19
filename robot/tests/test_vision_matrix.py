"""The vision accuracy matrix harness must not be able to flatter itself.

Every rule that keeps a reported percentage honest is asserted here on synthetic
frames, so the number that eventually comes off the bench can only mean what it
claims: simulated pixels excluded, unshot cases unresolved, routing and
recognition counted on separate axes, and a check the harness does not
understand scored as a failure rather than a pass.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.perception.vision.tiers import (
    COLOUR,
    FINGERS,
    IDENTIFY,
    OBJECTS,
    TierAnswer,
    role_hint,
)
from scripts.vision_matrix import (
    DEFAULT_OPEN_QUESTIONS,
    MANIFEST_NAME,
    MIN_SAMPLE,
    aggregate,
    check_recognition,
    check_routing,
    load_corpus,
    load_plan,
    render_open_ended,
    score_case,
    summarise_open_ended,
)


def answer(tier: str, *, detail: dict, text: str = "", confident: bool = True,
           available: bool = True, elapsed_ms: int = 50) -> TierAnswer:
    return TierAnswer(tier=tier, text=text or "an answer", confident=confident,
                      available=available, elapsed_ms=elapsed_ms, role="human",
                      simulated=False, detail=detail)


def case(case_id: str = "c1", category: str = "objects", role: str = "human",
         question: str = "What objects do you see?", check: dict | None = None,
         expect_tier: str | None = OBJECTS, expect_role: str = "human") -> dict:
    return {
        "id": case_id, "category": category, "role": role, "question": question,
        "expect_tier": expect_tier, "expect_role": expect_role,
        "check": check or {"kind": "object_present", "label": "cup"},
    }


def record(case_id: str = "c1", simulated: bool = False, frames: int = 1,
           role: str = "human") -> dict:
    return {"case_id": case_id, "role": role, "simulated": simulated,
            "source": "simulated" if simulated else "real",
            "frames": [f"{case_id}-{i}.png" for i in range(frames)]}


class TestThePlanItself:
    """A 30-case matrix that is 30 near-duplicates proves nothing either."""

    def test_the_shipped_plan_has_at_least_thirty_cases(self) -> None:
        assert len(load_plan()) >= 30

    def test_case_ids_are_unique(self) -> None:
        ids = [str(item["id"]) for item in load_plan()]
        assert len(ids) == len(set(ids))

    @pytest.mark.parametrize("category", [
        "objects", "colours", "person", "fingers", "lighting", "viewpoint",
        "routing", "identify",
    ])
    def test_every_required_category_is_represented(self, category: str) -> None:
        assert any(item["category"] == category for item in load_plan())

    def test_both_cameras_are_shot(self) -> None:
        roles = {str(item["role"]) for item in load_plan()}
        assert {"human", "ground"} <= roles

    def test_every_case_is_shot_at_the_eye_that_answers_it(self) -> None:
        # A case annotated from one camera cannot score an answer the router
        # reads from the other, so the plan and `role_hint` must agree case by
        # case. This is what caught the plan drifting after the bench tiers moved
        # to the CSI camera.
        for item in load_plan():
            want = role_hint(str(item["question"]), item.get("expect_tier"))
            assert str(item["expect_role"]) == want, (
                f"{item['id']}: plan expects {item['expect_role']}, the router "
                f"says {want}")
            assert str(item["role"]) == want, (
                f"{item['id']}: shot at {item['role']} but answered from {want}")

    def test_negative_controls_exist(self) -> None:
        # A detector that only ever gets asked to find something can look
        # perfect while it hallucinates on an empty desk.
        kinds = {str((item.get("check") or {}).get("kind")) for item in load_plan()}
        assert {"object_absent", "person_count", "refuses"} <= kinds

    def test_every_check_kind_is_one_the_harness_implements(self) -> None:
        implemented = {
            "object_present", "object_absent", "person_count", "person_present",
            "colour", "fingers", "refuses", "routing_only",
            "identify", "identify_unknown",
        }
        kinds = {str((item.get("check") or {}).get("kind")) for item in load_plan()}
        assert kinds <= implemented, f"plan asks for checks nobody scores: {kinds - implemented}"

    def test_every_case_declares_ground_truth_before_the_shoot(self) -> None:
        for item in load_plan():
            assert item["question"]
            assert item["instruction"], f"{item['id']} has no operator instruction"
            assert (item.get("check") or {}).get("kind"), f"{item['id']} has no ground truth"


class TestRecognitionChecks:
    def test_an_object_named_in_the_detections_passes(self) -> None:
        ok, actual, expected = check_recognition(
            case(), answer(OBJECTS, detail={"objects": [{"label": "cup", "score": 0.6}]}))
        assert ok is True and actual == "cup" and expected == "cup"

    def test_a_different_object_fails_rather_than_passing_on_being_recognised(
        self,
    ) -> None:
        ok, actual, _ = check_recognition(
            case(), answer(OBJECTS, detail={"objects": [{"label": "bottle"}]}))
        assert ok is False and actual == "bottle"

    def test_an_empty_frame_fails_an_absence_claim_by_being_honest(
        self,
    ) -> None:
        ok, _, _ = check_recognition(
            case(check={"kind": "object_absent", "label": "cup"}),
            answer(OBJECTS, detail={"objects": []}))
        assert ok is True
        hallucinated = check_recognition(
            case(check={"kind": "object_absent", "label": "cup"}),
            answer(OBJECTS, detail={"objects": [{"label": "cup"}]}))[0]
        assert hallucinated is False

    def test_a_colour_synonym_declared_in_the_plan_is_accepted(self) -> None:
        # Indoor light puts white paper under the saturation threshold, so the
        # plan says so up front instead of the scorer quietly widening the band.
        white = case(check={"kind": "colour", "name": "white", "also": ["grey"]})
        assert check_recognition(white, answer(COLOUR, detail={"colour": "grey"}))[0] is True
        assert check_recognition(white, answer(COLOUR, detail={"colour": "blue"}))[0] is False

    def test_a_finger_question_needs_the_exact_number(self) -> None:
        three = case(question="How many fingers am I showing?",
                     check={"kind": "fingers", "count": 3}, expect_tier=FINGERS)
        assert check_recognition(three, answer(FINGERS, detail={"fingers": 3}))[0] is True
        assert check_recognition(three, answer(FINGERS, detail={"fingers": 4}))[0] is False

    def test_no_hand_in_frame_only_passes_when_the_tier_says_no_hand(self) -> None:
        empty = case(question="How many fingers am I showing?",
                     check={"kind": "refuses"}, expect_tier=FINGERS)
        refused = answer(FINGERS, detail={"fingers": None, "reason": "no-hand"},
                         text="I cannot see a hand.")
        guessed = answer(FINGERS, detail={"fingers": 2, "reason": "ok"})
        assert check_recognition(empty, refused)[0] is True
        assert check_recognition(empty, guessed)[0] is False, \
            "a confident number at an empty desk is a false answer, not a pass"

    def test_an_identification_needs_a_confident_match_of_the_named_class(
        self,
    ) -> None:
        asked = case(category="identify", question="Is this a cup?",
                     check={"kind": "identify", "label": "cup"},
                     expect_tier=IDENTIFY)
        confirmed = answer(IDENTIFY, detail={"label": "cup", "score": 0.72},
                           text="Yes, that is a cup.")
        hedged = answer(IDENTIFY, detail={"label": "cup", "score": 0.44},
                        text="That might be a cup, but I am not sure.",
                        confident=False)
        wrong = answer(IDENTIFY, detail={"label": "book"}, confident=True)
        assert check_recognition(asked, confirmed)[0] is True
        # An honest "might be" is scored as a miss: the matrix measures whether
        # the robot can tell, not whether it hedged well.
        assert check_recognition(asked, hedged)[0] is False
        assert check_recognition(asked, wrong)[0] is False

    def test_a_negative_identification_fails_on_a_confident_yes(self) -> None:
        # Holding a book and being agreed with about a cup is the false positive
        # this control exists to catch.
        asked = case(category="identify", question="Is this a cup?",
                     check={"kind": "identify", "label": "cup", "expect": "no"},
                     expect_tier=IDENTIFY)
        hallucinated = answer(IDENTIFY, detail={"label": "cup", "score": 0.8},
                              text="Yes, that is a cup.")
        refused = answer(IDENTIFY, detail={"label": None},
                        text="I cannot make out anything I recognise in that.",
                        confident=False)
        assert check_recognition(asked, hallucinated)[0] is False
        assert check_recognition(asked, refused)[0] is True

    def test_an_unsupported_word_passes_only_when_tier_says_it_cannot_name_it(
        self,
    ) -> None:
        asked = case(category="identify", question="Is this a box?",
                     check={"kind": "identify_unknown", "word": "box"},
                     expect_tier=IDENTIFY)
        honest = answer(IDENTIFY, confident=True,
                        detail={"reason": "label-not-in-vocabulary",
                                "asked": ["box"], "vocabulary_size": 80},
                        text="My object detector knows 80 kinds of thing, and "
                             '"box" is not among them.')
        guessed = answer(IDENTIFY, detail={"label": "book", "score": 0.6},
                         text="That looks like a book.")
        assert check_recognition(asked, honest)[0] is True
        assert check_recognition(asked, guessed)[0] is False

    def test_an_unavailable_tier_is_a_failure_not_a_missing_row(self) -> None:
        ok, actual, _ = check_recognition(
            case(), answer(OBJECTS, detail={}, available=False))
        assert ok is False and "unavailable" in actual

    def test_a_check_the_harness_does_not_know_fails_loudly(self) -> None:
        # Positive control for the scorer itself: an unknown kind must not be
        # read as "nothing to complain about".
        ok, actual, _ = check_recognition(case(check={"kind": "telepathy"}),
                                          answer(OBJECTS, detail={"objects": []}))
        assert ok is False and "unknown check kind" in actual

    def test_a_routing_only_case_has_no_recognition_claim_to_pass(self) -> None:
        ok, _, _ = check_recognition(case(check={"kind": "routing_only"}),
                                     answer(OBJECTS, detail={"objects": ["cup"]}))
        assert ok is None, "None means 'not counted', which is not the same as 1.0"


class TestRoutingScoredApartFromRecognition:
    def test_routing_reads_the_question_text_alone(self) -> None:
        ok, got, _ = check_routing(case(question="What colour is this?",
                                         expect_tier=COLOUR,
                                         expect_role="ground"))
        assert ok is True and got == "colour/ground"

    def test_a_floor_question_is_routed_to_the_ground_eye(self) -> None:
        ok, got, _ = check_routing(case(
            question="What objects do you see on the ground?", expect_role="ground"))
        assert ok is True and got == "objects/ground"

    def test_a_wrong_tier_fails_the_case_even_when_the_answer_was_true(
        self,
    ) -> None:
        # The two axes stay separate in the summary: this row must count as a
        # recognition hit and a routing miss, never as a clean pass.
        row = score_case(case(question="What objects do you see?", expect_tier=None),
                         record(), answer(OBJECTS, detail={"objects": [{"label": "cup"}]}))
        assert row["status"] == "fail"
        assert row["routing_ok"] is False
        assert row["recognition_ok"] is True


class TestFrameProvenance:
    def test_a_simulated_frame_is_excluded_and_says_why(self) -> None:
        row = score_case(case(), record(simulated=True),
                         answer(OBJECTS, detail={"objects": [{"label": "cup"}]}))
        assert row["status"] == "excluded_simulated"
        assert row["real"] is False
        assert "simulated" in row["note"]

    def test_an_unshot_case_is_unverified_not_passed(self) -> None:
        row = score_case(case(), None, None)
        assert row["status"] == "unverified" and row["real"] is False

    def test_a_corpus_record_with_no_frames_in_it_cannot_pass(self) -> None:
        # A shoot that found the camera busy still wrote its record, claiming
        # `source: real` with an empty frame list. Scoring must not reward that.
        row = score_case(case(), record("c1", frames=0),
                         answer(OBJECTS, detail={"objects": [{"label": "cup"}]}))

        assert row["status"] == "unverified"
        assert row["real"] is False
        assert row["frames"] == 0
        assert row["recognition_ok"] is None

    def test_simulated_frames_cannot_lift_the_accuracy_number(self) -> None:
        rows = [
            score_case(case("a"), record("a"),
                       answer(OBJECTS, detail={"objects": [{"label": "cup"}]})),
            score_case(case("b"), record("b", simulated=True),
                       answer(OBJECTS, detail={"objects": [{"label": "cup"}]})),
        ]
        summary = aggregate(rows)
        assert summary["overall"]["recognition_n"] == 1
        assert summary["overall"]["accuracy"] == 1.0
        assert summary["counts"]["excluded_simulated"] == 1

    def test_unverified_cases_stay_visible_in_the_counts(self) -> None:
        rows = [score_case(case("a"), record("a"), answer(OBJECTS, detail={"objects": []})),
                score_case(case("b"), None, None)]
        summary = aggregate(rows)
        assert summary["counts"]["unverified"] == 1
        assert summary["overall"]["cases"] == 2


class TestAggregation:
    def _rows(self, passed: int, failed: int, category: str = "objects") -> list[dict]:
        rows = []
        for index in range(passed):
            rows.append(score_case(
                case(f"p{index}", category=category), record(f"p{index}"),
                answer(OBJECTS, detail={"objects": [{"label": "cup"}]},
                       elapsed_ms=40 + index)))
        for index in range(failed):
            rows.append(score_case(
                case(f"f{index}", category=category), record(f"f{index}"),
                answer(OBJECTS, detail={"objects": [{"label": "mug"}]},
                       elapsed_ms=900 + index)))
        return rows

    def test_accuracy_counts_only_real_scored_recognition_claims(self) -> None:
        summary = aggregate(self._rows(passed=8, failed=2))
        overall = summary["overall"]
        assert overall["recognition_n"] == 10
        assert overall["accuracy"] == pytest.approx(0.8)
        assert overall["insufficient_evidence"] is False

    def test_a_small_sample_is_flagged_instead_of_being_printed_as_a_result(
        self,
    ) -> None:
        summary = aggregate(self._rows(passed=2, failed=1))
        assert summary["overall"]["recognition_n"] < MIN_SAMPLE
        assert summary["overall"]["insufficient_evidence"] is True

    def test_latency_is_median_and_worst_over_real_scored_rows(self) -> None:
        summary = aggregate(self._rows(passed=5, failed=0))
        assert summary["overall"]["median_latency_ms"] == 42
        assert summary["overall"]["worst_latency_ms"] == 44

    def test_categories_are_reported_separately(self) -> None:
        rows = self._rows(passed=1, failed=0) + self._rows(passed=1, failed=1,
                                                           category="colours")
        summary = aggregate(rows)
        assert summary["categories"]["objects"]["accuracy"] == 1.0
        assert summary["categories"]["colours"]["accuracy"] == 0.5


class TestCorpusLoading:
    def test_a_torn_last_manifest_line_loses_one_case_not_the_corpus(
        self, tmp_path: Path,
    ) -> None:
        (tmp_path / MANIFEST_NAME).write_text(
            json.dumps(record("a")) + "\n" + '{"case_id": "b", "fram',
            encoding="utf-8")
        records = load_corpus(tmp_path)
        assert set(records) == {"a"}

    def test_a_missing_corpus_is_empty_rather_than_an_error(self, tmp_path: Path) -> None:
        assert load_corpus(tmp_path / "nope") == {}

    def test_a_re_shot_case_replaces_the_earlier_attempt(self, tmp_path: Path) -> None:
        first = record("a", frames=1)
        second = record("a", frames=3)
        (tmp_path / MANIFEST_NAME).write_text(
            json.dumps(first) + "\n" + json.dumps(second) + "\n", encoding="utf-8")
        assert len(load_corpus(tmp_path)["a"]["frames"]) == 3


def measurement(elapsed_ms: int, *, available: bool = True,
                confident: bool = True, recognised_only: bool = True,
                answer: str = "I see a cup. That is all I recognised.") -> dict:
    return {"case_id": "scene-1", "role": "human",
            "question": DEFAULT_OPEN_QUESTIONS[0], "elapsed_ms": elapsed_ms,
            "available": available, "confident": confident,
            "recognised_only": recognised_only, "answer": answer, "reason": ""}


class TestOpenEndedBenchmark:
    """The cold/warm numbers must describe what actually happened.

    An open question has no pre-declared ground truth, so this harness can never
    report accuracy for it - only latency, refusals, and whether every sentence
    was labelled as a list of recognitions.
    """

    def test_the_first_answer_is_the_cold_one_and_is_not_averaged_in(self) -> None:
        summary = summarise_open_ended(
            [measurement(2100)] + [measurement(400 + index) for index in range(5)])
        assert summary["cold_elapsed_ms"] == 2100
        assert summary["warm_median_ms"] == 402.0
        assert summary["warm_worst_ms"] == 404
        assert summary["warm_asks"] == 5

    def test_a_refusal_is_counted_rather_than_answered_around(self) -> None:
        rows = [measurement(300),
                measurement(280, available=False, confident=False,
                           answer=""),
                measurement(290)]
        summary = summarise_open_ended(rows)
        assert summary["refusals"] == 1
        assert summary["asks"] == 3

    def test_an_answer_that_is_not_labelled_as_a_composition_is_caught(
        self,
    ) -> None:
        # If a sentence ever arrives without the "this is only what I
        # recognised" flag, the report must not let it pass as a scene answer.
        summary = summarise_open_ended(
            [measurement(300), measurement(310, recognised_only=False)])
        assert summary["recognised_only"] is False

    def test_a_small_warm_sample_is_called_an_anecdote(self) -> None:
        summary = summarise_open_ended(
            [measurement(900 + index) for index in range(MIN_SAMPLE)])
        assert summary["warm_asks"] == MIN_SAMPLE - 1
        assert summary["insufficient_evidence"] is True

    def test_no_measurements_produce_no_numbers(self) -> None:
        summary = summarise_open_ended([])
        assert summary["cold_elapsed_ms"] is None
        assert summary["warm_median_ms"] is None
        assert summary["recognised_only"] is False

    def test_the_report_prints_cold_and_warm_as_separate_lines(self) -> None:
        text = render_open_ended(
            [measurement(2100)] + [measurement(400) for _ in range(5)],
            summarise_open_ended([measurement(2100)]
                                 + [measurement(400) for _ in range(5)]))
        assert "cold (first answer" in text
        assert "warm over 5 further asks" in text

    def test_the_shipped_open_questions_reach_no_bounded_tier(self) -> None:
        # If one of these ever routes to a tier, the matrix would be scoring a
        # label list as though it were an open-ended answer.
        from app.perception.vision.tiers import resolve_tier

        for question in DEFAULT_OPEN_QUESTIONS:
            assert resolve_tier(question) is None, question
