"""Tests for the deterministic intent parser."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.ai.intent import DEFAULT_INTENT_PROCESSOR, IntentProcessor
from app.controllers.simulated import SimMissionController
from app.missions.memory import MissionMemory
from app.missions.planner import MissionPlanner, UnsupportedMissionError


class TestIntentProcessor:
    def test_parses_forward(self) -> None:
        intent = DEFAULT_INTENT_PROCESSOR.parse("go forward slowly")
        assert intent.action == "move"
        assert intent.target == "forward"
        assert intent.known

    def test_parses_estop_with_highest_precedence(self) -> None:
        intent = DEFAULT_INTENT_PROCESSOR.parse("stop and estop now")
        assert intent.action == "estop"
        assert intent.target == "immediate"

    def test_unknown_returns_unknown(self) -> None:
        intent = DEFAULT_INTENT_PROCESSOR.parse("sing a song")
        assert intent.action == "unknown"
        assert not intent.known

    def test_mission_intent(self) -> None:
        intent = DEFAULT_INTENT_PROCESSOR.parse("start a patrol sweep")
        assert intent.action == "mission"

    def test_query_intent(self) -> None:
        intent = DEFAULT_INTENT_PROCESSOR.parse("give me a battery report")
        assert intent.action == "query"

    def test_custom_rules_injected(self) -> None:
        import re

        processor = IntentProcessor(rules=(("test", re.compile(r"\bbanana\b"), "fruit"),))
        assert processor.parse("give me a banana").action == "test"

    def test_understand_flag(self) -> None:
        assert DEFAULT_INTENT_PROCESSOR.understand("turn right")
        assert not DEFAULT_INTENT_PROCESSOR.understand("xyzzy")

    def test_empty_text_is_unknown(self) -> None:
        assert DEFAULT_INTENT_PROCESSOR.parse("").action == "unknown"


class TestPatrolCommands:
    """The three patrol utterances, and the one thing none of them may do.

    "start patrol" is the only one of the three that may reach the planner,
    because it is the only one that orders a mission. Before these rules existed
    both other utterances fell through to a rule that was not about a patrol at
    all: "stop patrol" became `action="stop"` (the wheels, with the mission still
    queued), and "what is your patrol status" became `action="mission",
    target="patrol"` - a question starting a mission.

    The planner is exercised through `SimMissionController`, which is the object
    the runtime and the AI bridge actually call, so what is pinned here is the
    door an intent really walks through.
    """

    @pytest.fixture
    def controller(self, tmp_path: Path) -> SimMissionController:
        return SimMissionController(MissionPlanner(),
                                    MissionMemory(tmp_path / "missions.json"))

    @pytest.mark.parametrize("utterance", ["start patrol", "begin a patrol",
                                           "patrol the room"])
    def test_an_order_to_patrol_reaches_the_planner(
        self, controller: SimMissionController, utterance: str
    ) -> None:
        intent = DEFAULT_INTENT_PROCESSOR.parse(utterance)
        assert intent.action == "mission"
        assert intent.target == "patrol"
        assert controller.plan(intent).mission == "patrol"

    @pytest.mark.parametrize("utterance", [
        "stop patrol", "stop the patrol", "cancel the patrol", "end the patrol",
        "finish the patrol", "stop our patrol run", "stop the mission",
    ])
    def test_stopping_a_patrol_names_the_mission_not_just_the_wheels(
        self, utterance: str
    ) -> None:
        intent = DEFAULT_INTENT_PROCESSOR.parse(utterance)
        assert intent.action == "mission_stop"
        assert intent.target == "patrol"

    @pytest.mark.parametrize("utterance", [
        "what is your patrol status", "patrol status", "is the patrol running",
        "how is the patrol going", "what is the mission status",
        "report the patrol progress",
    ])
    def test_a_question_about_a_patrol_is_a_question(self, utterance: str) -> None:
        intent = DEFAULT_INTENT_PROCESSOR.parse(utterance)
        assert intent.action == "mission_status"
        assert intent.target == "patrol"

    @pytest.mark.parametrize("utterance", [
        "stop patrol", "what is your patrol status", "is the patrol running",
        "cancel the mission",
    ])
    def test_no_patrol_question_or_stop_can_be_planned(
        self, controller: SimMissionController, utterance: str
    ) -> None:
        # The planner refuses these outright: a spoken word cannot author a
        # mission plan, so nothing downstream can turn a question into a route.
        intent = DEFAULT_INTENT_PROCESSOR.parse(utterance)
        assert intent.action != "mission"
        with pytest.raises(UnsupportedMissionError):
            controller.plan(intent)

    def test_a_bare_stop_still_stops(self) -> None:
        # Narrowing "stop patrol" must not have narrowed "stop": an operator who
        # says one word gets the wheels halted, and a halt is never refused for
        # not naming a mission.
        intent = DEFAULT_INTENT_PROCESSOR.parse("stop")
        assert intent.action == "stop"

    def test_an_order_wins_over_a_status_word_in_the_same_sentence(self) -> None:
        # "...and report its status" must not turn an order into a question, and
        # must not turn a question into an order either: the imperative is what
        # decides, so the planner still gets this one.
        intent = DEFAULT_INTENT_PROCESSOR.parse(
            "start a patrol and report its status")
        assert intent.action == "mission"

    def test_emergency_stop_still_outranks_a_patrol_stop(self) -> None:
        # The precedence that existed before these rules and must survive them.
        intent = DEFAULT_INTENT_PROCESSOR.parse("abort the patrol now")
        assert intent.action == "estop"
        assert intent.target == "immediate"


class TestSearchGoalWord:
    """A spoken "find the bottle" now carries the thing asked for.

    Only the `search` rule's goal noun is captured, kept as spoken and
    lower-cased (never mapped to a detector class here). Everything else parses
    exactly as before, and the e-stop / mission-stop / mission-status rules that
    win ahead of `search` still never reach the goal extractor.
    """

    @pytest.mark.parametrize(
        ("utterance", "goal"),
        [
            ("find the bottle", "bottle"),
            ("find a bottle", "bottle"),
            ("search for the water bottle", "water bottle"),
            ("search for my chair", "chair"),
            ("look for the chair", "chair"),
            ("search for a chair", "chair"),
            # filler between the verb and the noun, and trailing noise, dropped
            ("find that bottle for me", "bottle"),
            ("find the bottle please", "bottle"),
            ("look for some water bottle", "water bottle"),
            # a bare noun with no determiner is kept
            ("find bottle", "bottle"),
        ],
    )
    def test_goal_word_extracted(self, utterance: str, goal: str) -> None:
        intent = DEFAULT_INTENT_PROCESSOR.parse(utterance)
        assert intent.action == "mission"
        assert intent.target == "search"
        assert intent.params == {"goal_word": goal}

    @pytest.mark.parametrize("utterance", ["find", "search for", "search for the"])
    def test_no_noun_leaves_params_empty(self, utterance: str) -> None:
        # A search with nothing to look for behaves exactly as a goal-less
        # search always has: it is still the intent, but carries no guess.
        intent = DEFAULT_INTENT_PROCESSOR.parse(utterance)
        assert intent.action == "mission"
        assert intent.target == "search"
        assert intent.params == {}

    def test_stop_searching_is_not_a_goal_bearing_search(self) -> None:
        # The bare `stop` rule sits above the search rule, so an operator who
        # says stop does not get a search mission with a goal word.
        intent = DEFAULT_INTENT_PROCESSOR.parse("stop searching for the bottle")
        assert intent.action == "stop"
        assert intent.params == {}

    def test_mission_stop_still_wins_over_a_search_word(self) -> None:
        intent = DEFAULT_INTENT_PROCESSOR.parse("cancel the patrol and find it")
        assert intent.action == "mission_stop"
        assert intent.target == "patrol"
        assert intent.params == {}

    def test_estop_outranks_a_search_goal(self) -> None:
        intent = DEFAULT_INTENT_PROCESSOR.parse("abort, find the bottle")
        assert intent.action == "estop"
        assert intent.params == {}

    def test_other_intents_are_unchanged(self) -> None:
        # Precedence and every non-search parse are pinned.
        assert DEFAULT_INTENT_PROCESSOR.parse("patrol").params == {}
        patrol = DEFAULT_INTENT_PROCESSOR.parse("start a patrol sweep")
        assert (patrol.action, patrol.target, patrol.params) == ("mission", "patrol", {})
        move = DEFAULT_INTENT_PROCESSOR.parse("go forward slowly")
        assert (move.action, move.target, move.params) == ("move", "forward", {})
        query = DEFAULT_INTENT_PROCESSOR.parse("give me a battery report")
        assert (query.action, query.params) == ("query", {})


class TestBareDirectionOrders:
    """One-word orders, and the sentence that must not be mistaken for one.

    The turn rules need a verb, so "left" and "right" spoken alone reached the
    mission planner and came back `mission refused`. The fallback is consulted
    only after every rule has failed, which is what keeps a description that
    happens to contain a direction word (`"find the bottle on the left"`)
    parsing as the search it is.
    """

    @pytest.mark.parametrize(
        ("utterance", "direction"),
        [
            ("left", "left"),
            ("right", "right"),
            ("Left.", "left"),
            ("right!", "right"),
            ("just left please", "left"),
            ("go right now", "right"),
            ("forward", "forward"),
            ("straight", "forward"),
            ("ahead", "forward"),
            ("back", "backward"),
            ("reverse", "backward"),
        ],
    )
    def test_a_direction_word_alone_is_a_move(self, utterance: str,
                                              direction: str) -> None:
        intent = DEFAULT_INTENT_PROCESSOR.parse(utterance)
        assert intent.action == "move"
        assert intent.target == direction
        assert intent.params == {}

    @pytest.mark.parametrize(
        ("utterance", "action", "target"),
        [
            ("find the bottle on the left", "mission", "search"),
            ("what is on the right", "unknown", None),
            ("turn to the left", "move", "left"),
            ("steer toward the right", "move", "right"),
        ],
    )
    def test_precedence_is_unchanged(self, utterance: str, action: str,
                                     target: str | None) -> None:
        intent = DEFAULT_INTENT_PROCESSOR.parse(utterance)
        assert intent.action == action
        assert intent.target == target

    def test_a_halt_outranks_a_direction_word(self) -> None:
        # E-stop and stop own the highest precedence and must still own it when
        # the sentence also carries a direction.
        assert DEFAULT_INTENT_PROCESSOR.parse("halt left").action == "estop"
        assert DEFAULT_INTENT_PROCESSOR.parse("stop left").action == "stop"

    def test_two_words_are_not_a_bare_order(self) -> None:
        # A direction plus a content word is not an order: it must not be
        # promoted to motion by the filler-stripping fallback.
        assert DEFAULT_INTENT_PROCESSOR.parse("left shelf").action == "unknown"
        assert DEFAULT_INTENT_PROCESSOR.parse("").action == "unknown"

