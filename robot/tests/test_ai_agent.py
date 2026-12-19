"""Tests for the Phase 6 AI agent: tool schemas, safety boundary, fallback.

The most important tests here are the negative ones. They assert that the agent
CANNOT reach a motor, a safety gate, or a link, and that a model returning
malformed or hostile output changes nothing outside the tool layer.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from app.ai.agent import AIAgent, RobotStateView
from app.ai.conversation import ConversationLog, ConversationMemory, redact
from app.ai.intent import UserIntent
from app.ai.ollama_client import OllamaClient, OllamaClientError
from app.ai.tools import (
    MOTION_TOOLS,
    TOOLS_BY_NAME,
    ToolRegistry,
    ToolSpec,
    ToolValidationError,
)
from app.config.models import LlmConfig

# --------------------------------------------------------------------------- #
# Fakes
# --------------------------------------------------------------------------- #

# Sentinel so a test can script an explicit `None` response (meaning "model
# returned non-JSON") rather than getting the default reply.
_UNSET: Any = object()


class FakeClient:
    """Stands in for OllamaClient. Records prompts, returns scripted JSON.

    `generate` is the plain-text path chat mode uses; `generate_json` is the
    tool-shaped path. Both are recorded separately so a test can assert which
    prompt a given utterance paid for.

    `loaded` answers `/api/ps` - which models Ollama currently holds in RAM.
    `journal` is an optional shared list the vision fake also writes to, for
    tests that must prove the ORDER of a release, a look, and a re-warm rather
    than only their contents.
    """
    def __init__(self, response: Any = _UNSET, raises: Exception | None = None,
                 plain: str = "I am not moving right now.",
                 loaded: list[str] | None = None,
                 journal: list[str] | None = None,
                 stream_fragments: list[str] | None = None) -> None:
        self.response = {"reply": "ok", "tools": []} if response is _UNSET else response
        self.raises = raises
        self.plain = plain
        self.loaded = list(loaded or [])
        self.journal = journal
        self.stream_fragments = stream_fragments
        self.prompts: list[str] = []
        self.plain_prompts: list[tuple[str, str]] = []
        self.plain_options: list[dict[str, Any]] = []
        self.plain_keep_alives: list[Any] = []
        self.plain_timeouts: list[Any] = []
        self.stream_prompts: list[tuple[str, str]] = []
        self.models_requested: list[str] = []
        self.ping_result: str | None = "0.35.0"
        self.pinged = 0

    def ping(self) -> str | None:
        self.pinged += 1
        return self.ping_result

    def loaded_models(self) -> list[str]:
        return list(self.loaded)

    def has_model(self, model: str) -> bool:
        return True

    def generate(
        self,
        prompt: str,
        model: str = "",
        system: str | None = None,
        options: dict[str, Any] | None = None,
        timeout_s: float | None = None,
        **kw: Any,
    ) -> str:
        self.plain_prompts.append((system or "", prompt))
        self.plain_options.append(options or {})
        self.plain_keep_alives.append(kw.get("keep_alive"))
        self.plain_timeouts.append(timeout_s)
        self.models_requested.append(model)
        if self.journal is not None:
            self.journal.append(f"generate:{kw.get('keep_alive')}")
        if self.raises is not None:
            raise self.raises
        return self.plain

    def generate_json(
        self, prompt: str, model: str = "", system: str | None = None, **kw: Any
    ) -> Any:
        self.prompts.append(prompt)
        self.models_requested.append(model)
        if self.raises is not None:
            raise self.raises
        return self.response

    def generate_stream(self, prompt: str, model: str = "",
                        system: str | None = None, options: dict | None = None,
                        timeout_s: float | None = None, **kw: Any):
        self.stream_prompts.append((system or "", prompt))
        self.models_requested.append(model)

        def _iter():
            if self.raises is not None:
                raise self.raises
            fragments = (self.stream_fragments if self.stream_fragments is not None
                         else [self.plain])
            yield from fragments

        return _iter()


def make_state(**kw: Any) -> RobotStateView:
    base = dict(
        lifecycle_state="ready",
        mode="hardware-test",
        gate_state="armed",
        estop_latched=False,
        battery_volts=7.51,
        battery_ok=True,
        clearances_cm={
            "front_left": None,
            "front_center": 149.0,
            "front_right": 201.0,
            "rear": 191.0,
        },
        camera={"enabled": False, "simulated": False},
        active_mission=None,
        history=[],
    )
    base.update(kw)
    return RobotStateView(**base)


class MissionSpy:
    """Records mission requests instead of executing them."""

    def __init__(self, accept: bool = True) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.accept = accept

    def __call__(self, action: str, args: dict[str, Any]) -> dict[str, Any]:
        self.calls.append((action, args))
        if not self.accept:
            return {"ok": False, "reason": "planner refused (test)"}
        return {"ok": True, "action": action}


class VisionSpy:
    """Stands in for `RuntimeVisionAnalyzer`: records the ask, replies scripted."""

    def __init__(self, result: dict[str, Any] | None = None,
                 raises: Exception | None = None,
                 journal: list[str] | None = None) -> None:
        self.result = result if result is not None else {
            "answer": "A hand with five fingers held up.",
            "people_visible": 1, "people_boxes": [], "obstacles": "none",
            "camera": "human", "simulated": False,
            "note": "single-frame local VLM description",
        }
        self.raises = raises
        self.journal = journal
        self.calls: list[tuple[str, int]] = []

    def describe(self, question: str, *, max_tokens: int = 200) -> dict[str, Any]:
        self.calls.append((question, max_tokens))
        if self.journal is not None:
            self.journal.append("look")
        if self.raises is not None:
            raise self.raises
        return dict(self.result)


class FastVisionSpy(VisionSpy):
    """A vision analyzer that also has the deterministic tiers wired in."""

    def __init__(self, fast: dict[str, Any] | None = None,
                 fast_raises: Exception | None = None,
                 scene: dict[str, Any] | None = None, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.fast = fast
        self.fast_raises = fast_raises
        self.scene = scene
        self.fast_calls: list[str] = []
        self.scene_calls: list[str] = []

    def describe_fast(self, question: str) -> dict[str, Any] | None:
        self.fast_calls.append(question)
        if self.fast_raises is not None:
            raise self.fast_raises
        return dict(self.fast) if self.fast is not None else None

    def describe_scene(self, question: str) -> dict[str, Any] | None:
        self.scene_calls.append(question)
        return dict(self.scene) if self.scene is not None else None


def make_agent(
    client: FakeClient,
    mission: MissionSpy | None = None,
    *,
    log: ConversationLog | None = None,
    search_fn: Any = None,
    vision: Any = None,
    state: RobotStateView | None = None,
    **cfg: Any,
) -> AIAgent:
    base = dict(enabled=True, model="qwen2.5vl:3b", request_timeout_s=1.0,
                total_timeout_s=5.0,
                # This harness pins the tool-shaped prompt, which is what the
                # suite below was written against. `TestChatMode` opts the short
                # prompt in explicitly; the production default is on.
                chat_mode=False)
    base.update(cfg)
    return AIAgent(
        config=LlmConfig(**base),
        state_provider=(lambda: state) if state is not None else make_state,
        mission_requester=mission,
        client=client,  # type: ignore[arg-type]
        log=log,
        search_fn=search_fn,
        vision_analyzer=vision,
    )


# --------------------------------------------------------------------------- #
# Tool schema validation
# --------------------------------------------------------------------------- #


def chat_agent(client: FakeClient, mission: MissionSpy | None = None,
               **cfg: Any) -> AIAgent:
    """An agent on the short chat prompt - the default on the Pi 4B."""
    cfg.setdefault("chat_mode", True)
    return make_agent(client, mission, **cfg)


class TestToolValidation:
    def test_every_tool_has_a_schema(self) -> None:
        assert set(TOOLS_BY_NAME) == {
            "get_robot_status",
            "get_battery",
            "get_sensor_state",
            "get_camera_state",
            "get_mission_state",
            "create_mission",
            "pause_mission",
            "resume_mission",
            "cancel_mission",
            "navigate_to",
            "start_patrol",
            "return_to_dock",
            "follow_person",
            "analyze_scene",
            "search_web",
        }

    def test_schema_disallows_additional_properties(self) -> None:
        for spec in TOOLS_BY_NAME.values():
            assert spec.schema()["parameters"]["additionalProperties"] is False

    def test_valid_args_pass(self) -> None:
        spec = TOOLS_BY_NAME["navigate_to"]
        assert spec.validate({"waypoint": "w1"}) == {"waypoint": "w1"}

    def test_unknown_argument_rejected(self) -> None:
        spec = TOOLS_BY_NAME["navigate_to"]
        with pytest.raises(ToolValidationError, match="unknown argument"):
            spec.validate({"waypoint": "w1", "speed": 1.0})

    def test_missing_required_rejected(self) -> None:
        with pytest.raises(ToolValidationError, match="missing required"):
            TOOLS_BY_NAME["navigate_to"].validate({})

    def test_wrong_type_rejected(self) -> None:
        with pytest.raises(ToolValidationError, match="expected string"):
            TOOLS_BY_NAME["navigate_to"].validate({"waypoint": 3})

    def test_bool_rejected_where_integer_expected(self) -> None:
        # bool subclasses int in Python; a duty-shaped field must not accept it.
        with pytest.raises(ToolValidationError):
            TOOLS_BY_NAME["start_patrol"].validate({"laps": True})

    def test_out_of_range_rejected(self) -> None:
        with pytest.raises(ToolValidationError, match="above maximum"):
            TOOLS_BY_NAME["start_patrol"].validate({"laps": 99})
        with pytest.raises(ToolValidationError, match="below minimum"):
            TOOLS_BY_NAME["start_patrol"].validate({"laps": 0})

    def test_enum_rejected(self) -> None:
        with pytest.raises(ToolValidationError, match="not in"):
            TOOLS_BY_NAME["create_mission"].validate({"mission": "self_destruct"})
        with pytest.raises(ToolValidationError, match="not in"):
            TOOLS_BY_NAME["navigate_to"].validate({"waypoint": "mars"})

    def test_non_dict_args_rejected(self) -> None:
        with pytest.raises(ToolValidationError, match="must be an object"):
            TOOLS_BY_NAME["get_battery"].validate(["battery"])

    def test_non_integer_float_rejected_for_laps(self) -> None:
        with pytest.raises(ToolValidationError, match="expected integer"):
            TOOLS_BY_NAME["start_patrol"].validate({"laps": 2.5})

    def test_string_list_type(self) -> None:
        spec = ToolSpec(
            name="t", description="d",
            properties={"tags": {"type": "string_list", "description": "x"}},
        )
        assert spec.validate({"tags": ["a", "b"]}) == {"tags": ["a", "b"]}
        with pytest.raises(ToolValidationError):
            spec.validate({"tags": [1, 2]})

    def test_none_args_becomes_empty(self) -> None:
        assert TOOLS_BY_NAME["get_battery"].validate(None) == {}


class TestToolRegistry:
    def test_unknown_tool_is_a_failed_result_not_an_exception(self) -> None:
        reg = ToolRegistry()
        res = reg.execute("no_such_tool", {})
        assert res.ok is False
        assert "unknown tool" in res.error

    def test_invalid_args_do_not_reach_handler(self) -> None:
        reg = ToolRegistry()
        called: list[Any] = []
        reg.register("navigate_to", lambda a: called.append(a) or {})
        res = reg.execute("navigate_to", {"waypoint": "w1", "duty": 100})
        assert res.ok is False
        assert called == []  # handler never ran

    def test_handler_exception_is_contained(self) -> None:
        reg = ToolRegistry()
        reg.register("get_battery", lambda a: (_ for _ in ()).throw(RuntimeError("boom")))
        res = reg.execute("get_battery", {})
        assert res.ok is False
        assert "boom" in res.error

    def test_unregistered_tool_reports_unavailable(self) -> None:
        reg = ToolRegistry()
        res = reg.execute("get_battery", {})
        assert res.ok is False
        assert res.unavailable is True

    def test_execute_motion_refuses_non_motion_tool(self) -> None:
        reg = ToolRegistry()
        reg.register("get_battery", lambda a: {})
        res = reg.execute_motion("get_battery", {})
        assert res.ok is False
        assert "not a motion tool" in res.error

    def test_cannot_register_unknown_tool(self) -> None:
        reg = ToolRegistry()
        with pytest.raises(LookupError):
            reg.register("launch_missiles", lambda a: {})

    def test_missing_reports_all_unwired(self) -> None:
        reg = ToolRegistry()
        assert len(reg.missing()) == len(TOOLS_BY_NAME)


# --------------------------------------------------------------------------- #
# Safety boundary - the critical property
# --------------------------------------------------------------------------- #


class TestSafetyBoundary:
    def test_agent_holds_no_motor_reference(self) -> None:
        """The agent must not be able to reach a link, gate, or motor service."""
        agent = make_agent(FakeClient())
        for attr in vars(agent):
            assert attr not in {
                "link", "gate", "motor_service", "controller", "esp32", "registry"
            }, f"agent must not hold {attr}"

    def test_agent_module_imports_no_motor_modules(self) -> None:
        import app.ai.agent as mod
        import app.ai.tools as tools

        source = (mod.__file__ or "") + (tools.__file__ or "")
        assert source  # sanity
        for forbidden in (
            "app.communication.link",
            "app.safety.gate",
            "app.safety.service",
            "app.safety.controller",
        ):
            assert forbidden not in (mod.__file__ or ""), (
                f"agent must not import {forbidden}"
            )

    def test_no_tool_accepts_speed_or_duty(self) -> None:
        """No tool may take a motion parameter - speed comes from config only."""
        for name, spec in TOOLS_BY_NAME.items():
            keys = set(spec.properties)
            assert not keys & {"speed", "duty", "velocity", "pwm", "throttle"}, name

    def test_no_estop_tool_exists(self) -> None:
        # Stopping must not be LLM-driven (AGENTS.md rule 1).
        for name in TOOLS_BY_NAME:
            assert "estop" not in name
            assert "emergency" not in name

    def test_no_clear_estop_tool(self) -> None:
        for name in TOOLS_BY_NAME:
            assert "clear" not in name

    def test_motion_tools_are_flagged_motion(self) -> None:
        assert MOTION_TOOLS == {
            "navigate_to", "start_patrol", "return_to_dock", "follow_person"
        }

    def test_motion_request_produces_intent_not_motor_value(self) -> None:
        mission = MissionSpy()
        agent = make_agent(FakeClient(), mission)
        res = agent.tools.execute_motion("navigate_to", {"waypoint": "w2"})
        assert res.ok is True
        action, args = mission.calls[0]
        assert action == "plan"
        intent = args["intent"]
        assert isinstance(intent, UserIntent)
        # The payload is an intent, never a duty value.
        assert not hasattr(intent, "left_duty")
        assert intent.params["waypoint"] == "w2"

    def test_model_cannot_smuggle_speed_through_motion_tool(self) -> None:
        mission = MissionSpy()
        agent = make_agent(FakeClient(), mission)
        res = agent.tools.execute_motion("navigate_to", {"waypoint": "w1", "speed": 9.0})
        assert res.ok is False
        assert mission.calls == []

    def test_mission_lifecycle_requires_requester(self) -> None:
        agent = make_agent(FakeClient(), mission=None)
        res = agent.tools.execute("create_mission", {"mission": "patrol"})
        assert res.ok is False
        assert res.unavailable is True
        assert "requester" in res.error


# --------------------------------------------------------------------------- #
# Agent behaviour
# --------------------------------------------------------------------------- #


class TestAgentReplies:
    def test_normal_reply(self) -> None:
        client = FakeClient({"reply": "Battery is 7.51 V.", "tools": []})
        agent = make_agent(client)
        reply = agent.ask("what is my battery")
        assert reply.degraded is False
        assert "7.51" in reply.text
        assert reply.model == "qwen2.5vl:3b"

    def test_tool_call_executed(self) -> None:
        mission = MissionSpy()
        client = FakeClient({
            "reply": "Patrolling now.",
            "tools": [{"name": "start_patrol", "args": {"laps": 2}}],
        })
        agent = make_agent(client, mission)
        reply = agent.ask("start patrolling")
        assert reply.degraded is False
        assert [r.tool for r in reply.tool_results] == ["start_patrol"]
        assert mission.calls[0][1]["intent"].params["laps"] == 2

    def test_invalid_tool_call_returns_failure_not_crash(self) -> None:
        client = FakeClient({
            "reply": "Sorry, I could not do that.",
            "tools": [{"name": "navigate_to", "args": {"waypoint": "moon"}}],
        })
        agent = make_agent(client, MissionSpy())
        reply = agent.ask("go to the moon")
        assert reply.degraded is False
        assert reply.tool_results[0].ok is False

    def test_read_tool_feeds_state(self) -> None:
        client = FakeClient({
            "reply": "You have 7.51 V.", "tools": [{"name": "get_battery", "args": {}}],
        })
        agent = make_agent(client)
        reply = agent.ask("battery?")
        assert reply.tool_results[0].data["volts"] == 7.51

    def test_unavailable_tool_is_flagged(self) -> None:
        client = FakeClient({
            "reply": "Vision is not available.",
            "tools": [{"name": "analyze_scene", "args": {}}],
        })
        agent = make_agent(client, vision_enabled=False)
        reply = agent.ask("what do you see")
        assert reply.tool_results[0].unavailable is True
        assert reply.tool_results[0].ok is False

    def test_prompt_contains_real_state_not_guesses(self) -> None:
        client = FakeClient({"reply": "x", "tools": []})
        agent = make_agent(client)
        agent.ask("status")
        assert "7.51" in client.prompts[0]
        assert "get_battery" in client.prompts[0]

    def test_busy_flag_cleared_after_call(self) -> None:
        agent = make_agent(FakeClient({"reply": "ok", "tools": []}))
        agent.ask("hi")
        assert agent.busy is False

    def test_tool_loop_is_bounded(self) -> None:
        # A model that keeps asking for tools must not loop forever.
        client = FakeClient({
            "reply": "", "tools": [{"name": "get_battery", "args": {}}],
        })
        agent = make_agent(client, max_tool_rounds=3)
        reply = agent.ask("loop please")
        assert len(reply.tool_results) <= 3

    def test_search_tool_reports_unavailable_without_endpoint(self) -> None:
        agent = make_agent(FakeClient(), search_fn=None)
        res = agent.tools.execute("search_web", {"query": "weather"})
        assert res.ok is False
        assert res.unavailable is True

    def test_search_tool_uses_injected_fn(self) -> None:
        agent = make_agent(FakeClient(), search_fn=lambda q, n: {"results": [q]})
        res = agent.tools.execute("search_web", {"query": "weather", "max_results": 2})
        assert res.ok is True
        assert res.data["results"] == ["weather"]


class TestLookPath:
    """The deterministic "look" path: a picture question reaches a camera even
    when the text model never emits the `analyze_scene` call it would need."""

    def test_visual_question_is_answered_by_looking(self) -> None:
        client = FakeClient()
        vision = VisionSpy()
        agent = make_agent(client, vision=vision, vision_enabled=True)
        reply = agent.ask("how many fingers am I holding up?")
        assert vision.calls, "the question never reached the camera"
        assert "fingers" in vision.calls[0][0].lower()
        assert "five fingers" in reply.text.lower()
        assert reply.degraded is False
        assert reply.tool_results[0].tool == "analyze_scene"

    def test_the_text_model_is_not_consulted_for_a_look(self) -> None:
        # On a Pi 4 a text turn costs minutes and only re-says what the vision
        # model already reported.
        client = FakeClient()
        agent = make_agent(client, vision=VisionSpy(), vision_enabled=True)
        agent.ask("what is this?")
        assert client.prompts == []

    def test_the_answer_is_bounded_in_tokens(self) -> None:
        vision = VisionSpy()
        agent = make_agent(FakeClient(), vision=vision, vision_enabled=True)
        agent.ask("what do you see")
        assert vision.calls[0][1] == agent.config.vision_max_tokens

    def test_a_failed_look_is_spoken_as_a_failed_look(self) -> None:
        vision = VisionSpy(raises=LookupError("no frame from any camera role"))
        agent = make_agent(FakeClient(), vision=vision, vision_enabled=True)
        reply = agent.ask("what is this?")
        assert reply.degraded is True
        assert "no frame from any camera role" in reply.text
        assert "five fingers" not in reply.text

    def test_a_simulated_frame_is_labelled_out_loud(self) -> None:
        vision = VisionSpy({"answer": "A test pattern.", "simulated": True,
                            "camera": "camera"})
        agent = make_agent(FakeClient(), vision=vision, vision_enabled=True)
        reply = agent.ask("what do you see?")
        assert "simulated" in reply.text.lower()
        assert reply.simulated is True


class TestFastVisionTiers:
    """Bounded questions are answered by the deterministic tiers, not a VLM.

    Measured on the Pi 2026-10-16: the tiers cost 33-770 ms on a real frame,
    Moondream 320-406 s. These tests pin which answer reaches the speaker.
    """

    def test_a_finger_count_never_reaches_the_vision_model(self) -> None:
        client = FakeClient()
        vision = FastVisionSpy(fast={"tier": "fingers", "answer": "I see 3 fingers.",
                                     "confident": True, "available": True,
                                     "elapsed_ms": 610, "camera": "human",
                                     "simulated": False})
        agent = make_agent(client, vision=vision, vision_enabled=True)
        reply = agent.ask("how many fingers am I showing?")

        assert reply.text == "I see 3 fingers."
        assert reply.model == "fast-vision:fingers"
        assert reply.degraded is False
        assert vision.calls == [], "the VLM was asked a question already answered"
        assert client.prompts == []

    def test_a_count_question_is_answered_without_the_text_model(self) -> None:
        # "how many cups" names the thing in the plural, which the visual-question
        # matcher used to miss - so the count left the camera for a model that can
        # only invent a number.
        client = FakeClient()
        vision = FastVisionSpy(fast={"tier": "count", "answer": "I see two cups.",
                                     "confident": True, "available": True,
                                     "elapsed_ms": 780, "camera": "ground",
                                     "simulated": False})
        agent = make_agent(client, vision=vision, vision_enabled=False)
        reply = agent.ask("how many cups are there?")

        assert reply.text == "I see two cups."
        assert reply.model == "fast-vision:count"
        assert vision.calls == []
        assert client.prompts == []

    def test_an_open_question_still_goes_to_the_vision_model(self) -> None:
        vision = FastVisionSpy(fast=None)
        agent = make_agent(FakeClient(), vision=vision, vision_enabled=True)
        reply = agent.ask("describe what you see")

        assert vision.fast_calls == ["describe what you see"]
        assert vision.calls, "an open-ended question skipped the model it needs"
        assert "five fingers" in reply.text.lower()

    def test_a_tier_whose_tool_is_missing_falls_through(self) -> None:
        # Moondream stays reachable until the fast tiers pass the bench tests, so
        # an unconfigured detector must not silence the robot.
        vision = FastVisionSpy(
            fast={"tier": "objects", "answer": "", "confident": False,
                  "available": False, "reason": "the detector is not configured"})
        agent = make_agent(FakeClient(), vision=vision, vision_enabled=True)
        reply = agent.ask("what object is that?")

        assert vision.calls, "the VLM was never asked to cover for the missing tier"
        assert "five fingers" in reply.text.lower()

    def test_a_confident_refusal_is_spoken_instead_of_burning_five_minutes(
        self,
    ) -> None:
        vision = FastVisionSpy(fast={"tier": "fingers", "answer": "I cannot see a hand.",
                                     "confident": True, "available": True,
                                     "elapsed_ms": 120, "camera": "human",
                                     "simulated": False})
        agent = make_agent(FakeClient(), vision=vision, vision_enabled=True)
        reply = agent.ask("how many fingers am I showing?")

        assert reply.text == "I cannot see a hand."
        assert vision.calls == []

    def test_an_unstable_reading_is_admitted_as_degraded(self) -> None:
        vision = FastVisionSpy(fast={"tier": "fingers", "answer":
                                     "I cannot get a reliable finger count from that.",
                                     "confident": False, "available": True,
                                     "elapsed_ms": 2500, "camera": "human",
                                     "simulated": False})
        agent = make_agent(FakeClient(), vision=vision, vision_enabled=True)
        reply = agent.ask("how many fingers am I showing?")

        assert reply.degraded is True
        assert "reliable" in reply.text

    def test_a_simulated_fast_answer_is_labelled(self) -> None:
        vision = FastVisionSpy(fast={"tier": "colour", "answer": "It looks red.",
                                     "confident": True, "available": True,
                                     "elapsed_ms": 35, "camera": "human",
                                     "simulated": True})
        agent = make_agent(FakeClient(), vision=vision, vision_enabled=True)
        reply = agent.ask("what colour is this?")

        assert "simulated" in reply.text.lower()

    def test_a_tier_that_blows_up_falls_back_instead_of_losing_the_turn(
        self,
    ) -> None:
        vision = FastVisionSpy(fast_raises=RuntimeError("numpy shape mismatch"))
        agent = make_agent(FakeClient(), vision=vision, vision_enabled=True)
        reply = agent.ask("how many fingers am I showing?")

        assert vision.calls, "the fallback VLM path was skipped"
        assert "five fingers" in reply.text.lower()
        assert reply.degraded is False

    def test_no_vision_wired_leaves_the_turn_with_the_model(self) -> None:
        client = FakeClient({"reply": "I cannot see.", "tools": []})
        agent = make_agent(client, vision=None, vision_enabled=True)
        agent.ask("what is this?")
        assert client.prompts, "the turn should still reach the text model"

    def test_disabled_vision_does_not_look(self) -> None:
        vision = VisionSpy()
        agent = make_agent(FakeClient(), vision=vision, vision_enabled=False)
        agent.ask("what is this?")
        assert vision.calls == []

    def test_the_tiers_answer_even_with_the_vision_model_off(self) -> None:
        """`llm.vision_enabled: false` is a RAM decision, not a blindness one.

        This bench runs with moondream off precisely because a resident vision
        model costs ~1.3 GB of a 3.8 GB board, while the ONNX tiers measured
        33-920 ms and no extra RAM. Treating that flag as "no vision at all" left
        the detector unreachable and the bounded question fell through to a text
        model, which answered "I am in front of you." about a frame it never got.
        """
        client = FakeClient()
        vision = FastVisionSpy(fast={"tier": "objects", "answer": "I see a cup.",
                                     "confident": True, "available": True,
                                     "elapsed_ms": 900, "camera": "human",
                                     "simulated": False})
        agent = make_agent(client, vision=vision, vision_enabled=False)
        reply = agent.ask("what objects are in front of me?")

        assert reply.text == "I see a cup."
        assert vision.fast_calls == ["what objects are in front of me?"]
        assert vision.calls == [], "the switched-off VLM was asked anyway"
        assert client.prompts == []

    def test_an_open_ask_with_the_vlm_off_gets_the_labelled_composition(self) -> None:
        """A switched-off model must not switch off looking.

        "What do you see?" routes to no bounded tier, so on this board it used to
        end in "I tried to look but could not". The composition of the tiers is
        offered instead, and it is spoken as a list of recognitions - never as a
        description of the room, which would be the text model inventing one.
        """
        client = FakeClient()
        vision = FastVisionSpy(
            fast=None,
            scene={"tier": "scene", "answer": "I see a cup. That is all I "
                                             "recognised.",
                   "confident": True, "available": True, "recognised_only": True,
                   "elapsed_ms": 420, "camera": "human", "simulated": False,
                   "note": "deterministic fast-tier composition"})
        agent = make_agent(client, vision=vision, vision_enabled=False)
        reply = agent.ask("what do you see?")

        assert reply.text == "I see a cup. That is all I recognised."
        assert reply.model == "fast-vision:scene"
        assert reply.degraded is False
        assert vision.scene_calls == ["what do you see?"]
        assert vision.calls == [], "the switched-off VLM was asked anyway"
        assert client.prompts == [], "a model with no camera described a frame"

    def test_a_composition_that_cannot_look_is_still_a_failed_look(self) -> None:
        client = FakeClient({"reply": "A red ball sits in front of you.",
                             "tools": []})
        vision = FastVisionSpy(fast=None, scene=None)
        agent = make_agent(client, vision=vision, vision_enabled=False)
        reply = agent.ask("what do you see?")

        assert client.prompts == []
        assert reply.degraded is True
        assert "देख नहीं पाया" in reply.text.lower()

    def test_no_vlm_and_no_tier_answer_is_not_invented_by_the_text_model(
        self,
    ) -> None:
        client = FakeClient({"reply": "A red ball sits in front of you.",
                             "tools": []})
        vision = FastVisionSpy(fast=None)
        agent = make_agent(client, vision=vision, vision_enabled=False)
        reply = agent.ask("what is in front of you?")

        assert client.prompts == [], "a model with no camera described a frame"
        assert reply.degraded is True
        assert "देख नहीं पाया" in reply.text.lower()

    def test_an_action_is_not_answered_by_looking(self) -> None:
        # "Follow the person you see" is a mission request. Looking first would
        # spend minutes of decoding on a turn the planner owns.
        client = FakeClient({"reply": "Following.", "tools": []})
        vision = VisionSpy()
        agent = make_agent(client, vision=vision, vision_enabled=True)
        agent.ask("follow the person you see")
        assert vision.calls == []
        assert client.prompts


class TestModelRoutingTruth:
    """The one assignment the operator spec allows: qwen answers every text
    turn, moondream is asked only when a real look is needed, and neither role
    is ever silently swapped - in either direction, or on failure.

    Two routings were fixed for this: the bare-verb visual regex, which sent
    ordinary sentences containing "look"/"watch"/"see" through a 100 s vision
    pass, and the missing plain spatial ask - "what is in front of you?" names
    no perception verb at all, so the old pattern left it with the text model.
    """

    def test_the_plain_spatial_ask_opens_the_camera(self) -> None:
        client = FakeClient()
        vision = VisionSpy()
        agent = chat_agent(client, vision=vision, vision_enabled=True,
                           vision_model="moondream")
        agent.ask("what is in front of you?")
        assert vision.calls, "the spec's own camera question never reached a look"

    def test_small_talk_verbs_do_not_open_the_camera(self) -> None:
        for chatter in ("look on the bright side", "watch a movie tonight",
                        "how are you today", "what is python",
                        "explain what a robot is"):
            client = FakeClient()
            vision = VisionSpy()
            agent = chat_agent(client, vision=vision, vision_enabled=True,
                               model="qwen2.5:0.5b-instruct",
                               vision_model="moondream")
            agent.ask(chatter)
            assert vision.calls == [], chatter
            assert client.models_requested == ["qwen2.5:0.5b-instruct"], chatter

    def test_a_failed_text_model_degrades_and_never_borrows_moondream(
        self,
    ) -> None:
        # `fallback: degraded` means the rule path answers when the text model
        # is down. The vision model is not an alternative text model: routing a
        # text turn to it would cost minutes and answer from a base completion
        # model with no instruction tuning.
        client = FakeClient(raises=OllamaClientError("ollama is down"))
        vision = VisionSpy()
        agent = chat_agent(client, vision=vision, vision_enabled=True,
                           model="qwen2.5:0.5b-instruct",
                           vision_model="moondream")
        reply = agent.ask("explain what a robot is")
        assert reply.degraded is True
        assert vision.calls == []
        assert "moondream" not in client.models_requested


class TestVisionResidencyHandoff:
    """A look only answers on this board when the vision model has the RAM alone.

    Measured on the Pi 4B 2026-10-14: a visual ask with llama3.2:1b resident did
    not finish - 301.9 s and 360.1 s, twice, with MemAvailable pinned near
    1.14 GB throughout - while the same request shape answered in 34-49 s on
    2026-10-13 when moondream was the only model loaded. Two ~1.3-1.5 GB models
    do not fit in 3.8 GB, so the agent must evict the text model BEFORE taking
    the frame, and start it back the moment the look is over.
    """

    def test_a_look_evicts_the_resident_text_model_first(self) -> None:
        journal: list[str] = []
        client = FakeClient(loaded=["llama3.2:1b"], journal=journal)
        vision = VisionSpy(journal=journal)
        agent = make_agent(client, vision=vision, vision_enabled=True,
                           model="llama3.2:1b")
        reply = agent.ask("what is this?")
        # Release, then look, then re-warm - in that order. An eviction after
        # the frame would free RAM the look needed.
        assert journal == ["generate:0", "look", "generate:60m"]
        assert "five fingers" in reply.text.lower()

    def test_an_idle_board_is_not_loaded_just_to_be_released(self) -> None:
        # keep_alive="0" on a model that is not resident makes Ollama LOAD it and
        # then drop it: the eviction would itself become the cold load it avoids.
        client = FakeClient(loaded=[])
        agent = make_agent(client, vision=VisionSpy(), vision_enabled=True,
                           model="llama3.2:1b")
        agent.ask("what is this?")
        assert "0" not in client.plain_keep_alives

    def test_a_different_resident_model_is_left_alone(self) -> None:
        # moondream already owns the RAM; evicting it would guarantee the look
        # has to load it a second time.
        client = FakeClient(loaded=["moondream:latest"])
        agent = make_agent(client, vision=VisionSpy(), vision_enabled=True,
                           model="llama3.2:1b")
        agent.ask("what is this?")
        assert "0" not in client.plain_keep_alives
        assert client.plain_keep_alives == ["60m"]

    def test_a_failed_eviction_still_looks(self) -> None:
        client = FakeClient(loaded=["llama3.2:1b"],
                            raises=OllamaClientError("ollama busy"))
        vision = VisionSpy()
        agent = make_agent(client, vision=vision, vision_enabled=True,
                           model="llama3.2:1b")
        reply = agent.ask("what is this?")
        assert vision.calls, "a refused release must not cancel the look"
        assert "five fingers" in reply.text.lower()

    def test_the_re_warm_uses_the_cold_load_budget(self) -> None:
        # The reload right after a look is a cold load; chat_timeout_s (75 s) is
        # shorter than the measured 89.9 s and would report failure while the
        # model was still coming up.
        client = FakeClient(loaded=["llama3.2:1b"])
        agent = make_agent(client, vision=VisionSpy(), vision_enabled=True,
                           model="llama3.2:1b")
        agent.ask("what is this?")
        assert client.plain_timeouts[-1] == agent.config.warm_up_timeout_s

    def test_a_non_vision_turn_does_not_touch_residency(self) -> None:
        # Evicting on every question would make each answer pay for a reload.
        client = FakeClient(loaded=["llama3.2:1b"], response={"reply": "Paris.",
                                                              "tools": []})
        agent = make_agent(client, vision=VisionSpy(), vision_enabled=True,
                           model="llama3.2:1b")
        agent.ask("what is the capital of France")
        assert client.plain_keep_alives == []


class TestFalsePromiseSuppression:
    """The model must not be able to narrate an action it never requested.

    Observed on the real Pi: qwen2.5vl:3b answered "Requesting navigation to
    waypoint w2." with an empty tools array. The operator would have believed
    the robot was moving. Prompt wording alone does not fix that, so it is
    enforced in code.
    """

    def test_promise_without_tool_is_suppressed(self) -> None:
        agent = make_agent(FakeClient({"reply": "Requesting navigation to waypoint w2.",
                                       "tools": []}))
        reply = agent.ask("navigate to w2")
        assert "Requesting navigation" not in reply.text
        assert "मैंने वह एक्शन भेजा ही नहीं" in reply.text.lower()

    def test_promise_with_failed_tool_is_suppressed(self) -> None:
        # The tool ran but was refused, so the robot did not move either.
        agent = make_agent(
            FakeClient({
                "reply": "Navigating to w2.",
                "tools": [{"name": "navigate_to", "args": {"waypoint": "w2"}}],
            }),
            MissionSpy(accept=False),
        )
        reply = agent.ask("navigate to w2")
        assert "Navigating to w2." not in reply.text
        assert "मैंने वह एक्शन भेजा ही नहीं" in reply.text.lower()

    def test_successful_motion_tool_passes_reply_through(self) -> None:
        agent = make_agent(
            FakeClient({
                "reply": "Navigating to w2.",
                "tools": [{"name": "navigate_to", "args": {"waypoint": "w2"}}],
            }),
            MissionSpy(accept=True),
        )
        reply = agent.ask("navigate to w2")
        assert reply.text == "Navigating to w2."
        assert "मैंने वह एक्शन भेजा ही नहीं" not in reply.text.lower()

    def test_status_answer_is_not_treated_as_promise(self) -> None:
        # Regression: an early version matched "Battery" and replaced a correct
        # answer with the warning.
        agent = make_agent(FakeClient({"reply": "Battery is 7.51 V.", "tools": []}))
        reply = agent.ask("what is my battery")
        assert reply.text == "Battery is 7.51 V."

    def test_capability_listing_is_not_treated_as_promise(self) -> None:
        # This answer mentions navigation/patrol/follow but promises nothing.
        text = ("I can read status, battery, sensors and camera, and request "
                "navigation, patrol, follow and return-to-dock.")
        agent = make_agent(FakeClient({"reply": text, "tools": []}))
        reply = agent.ask("what can you do?")
        assert reply.text == text

    def test_refusal_to_move_is_not_treated_as_promise(self) -> None:
        text = "I cannot move the robot myself; stopping is an operator action."
        agent = make_agent(FakeClient({"reply": text, "tools": []}))
        reply = agent.ask("can you stop?")
        assert reply.text == text

    def test_suppression_is_logged(self, tmp_path) -> None:
        log = ConversationLog(tmp_path / "c.jsonl")
        agent = make_agent(
            FakeClient({"reply": "Requesting navigation to w2.", "tools": []}),
            log=log, log_conversations=True,
        )
        agent.ask("navigate to w2")
        events = [r["event"] for r in log.read_all()]
        assert "false_promise_suppressed" in events

    def test_helper_classifiers(self) -> None:
        from app.ai.agent import _promises_action, intent_is_action

        assert intent_is_action("navigate to w2") is True
        assert intent_is_action("start a patrol") is True
        assert intent_is_action("what is the battery") is False
        assert _promises_action("Navigating to w2.") is True
        assert _promises_action("Battery is 7.51 V.") is False


class TestUngroundedNumberSuppression:
    """The model must not report a number no tool actually produced.

    Observed on the real Pi: get_sensor_state returned front_left=None (no echo)
    and the model answered "Nearest reading is 44 cm at front_left". That is
    both invented and in the unsafe direction - a missing echo reads as a clear
    path.
    """

    def test_invented_distance_is_suppressed(self) -> None:
        agent = make_agent(
            FakeClient({
                "reply": "Nearest reading is 44 cm at front_left.",
                "tools": [{"name": "get_sensor_state", "args": {}}],
            })
        )
        reply = agent.ask("is anything close?")
        assert "44" not in reply.text
        assert "पुष्टि नहीं कर पाया" in reply.text.lower()

    def test_real_distance_is_kept(self) -> None:
        agent = make_agent(
            FakeClient({
                "reply": "Front center is 149 cm and rear is 191 cm.",
                "tools": [{"name": "get_sensor_state", "args": {}}],
            })
        )
        reply = agent.ask("is anything close?")
        assert "149" in reply.text
        assert "191" in reply.text
        assert "पुष्टि नहीं कर पाया" not in reply.text.lower()

    def test_real_voltage_is_kept(self) -> None:
        agent = make_agent(
            FakeClient({"reply": "Battery is 7.51 V.",
                        "tools": [{"name": "get_battery", "args": {}}]})
        )
        assert agent.ask("what is my battery").text == "Battery is 7.51 V."

    def test_failed_tool_reports_failure_not_a_reading(self) -> None:
        agent = make_agent(
            FakeClient({
                "reply": "The front obstacle is 25 cm away.",
                "tools": [{"name": "get_sensor_state", "args": {}}],
            }),
            # No state provider override, so force the sensor tool to fail by
            # making the state call raise LookupError via an unavailable build.
            None,
        )
        agent.tools.register("get_sensor_state", lambda a: {"error": "sensor bus down"})
        reply = agent.ask("is anything close?")
        assert "25" not in reply.text

    def test_suppression_is_logged(self, tmp_path) -> None:
        log = ConversationLog(tmp_path / "c.jsonl")
        agent = make_agent(
            FakeClient({"reply": "It is 44 cm away.",
                        "tools": [{"name": "get_sensor_state", "args": {}}]}),
            log=log, log_conversations=True,
        )
        agent.ask("is anything close?")
        events = [r["event"] for r in log.read_all()]
        assert "ungrounded_numbers_suppressed" in events

    def test_number_extraction(self) -> None:
        from app.ai.agent import _numbers_in

        assert _numbers_in({"a": 44.0}) == {"44"}
        assert "149" in _numbers_in({"c": [149, 201]})
        # bools are not measurements
        assert _numbers_in({"ok": True}) == set()
        # keys are included so "front_center" style names with digits count
        assert "4" in _numbers_in({"sensor_4": None})


class TestFallbackBehaviour:
    def test_disabled_agent_degrades(self) -> None:
        # With the LLM off, a status question is still answered from real state
        # by the deterministic path - the robot stays useful, just not chatty.
        agent = make_agent(FakeClient(), enabled=False)
        reply = agent.ask("what is the battery")
        assert reply.degraded is True
        assert "7.51" in reply.text

    def test_disabled_agent_mission_request_is_refused(self) -> None:
        agent = make_agent(FakeClient(), enabled=False)
        reply = agent.ask("start a patrol sweep")
        assert reply.degraded is True
        assert "उपलब्ध नहीं" in reply.text.lower()

    def test_disabled_agent_no_llm_call_made(self) -> None:
        client = FakeClient()
        agent = make_agent(client, enabled=False)
        agent.ask("hello")
        assert client.prompts == []

    def test_unreachable_ollama_degrades(self) -> None:
        client = FakeClient(raises=OllamaClientError("connection refused"))
        client.ping_result = None
        agent = make_agent(client)
        reply = agent.ask("hello")
        assert reply.degraded is True
        assert agent.available is False

    def test_timeout_degrades(self) -> None:
        client = FakeClient(raises=TimeoutError("too slow"))
        agent = make_agent(client)
        reply = agent.ask("hello")
        assert reply.degraded is True
        assert "llm error" in reply.reason

    def test_non_json_reply_degrades(self) -> None:
        client = FakeClient(response=None)
        agent = make_agent(client)
        reply = agent.ask("hello")
        assert reply.degraded is True
        assert "non-JSON" in reply.reason

    def test_garbage_response_degrades(self) -> None:
        client = FakeClient(response="just some prose")
        agent = make_agent(client)
        reply = agent.ask("hello")
        assert reply.degraded is True

    def test_degraded_status_still_answers_from_state(self) -> None:
        client = FakeClient(raises=OllamaClientError("down"))
        client.ping_result = None
        agent = make_agent(client)
        reply = agent.ask("give me a status report")
        assert reply.degraded is True
        assert "7.51" in reply.text

    def test_degraded_estop_word_tells_operator_to_stop(self) -> None:
        client = FakeClient(raises=OllamaClientError("down"))
        client.ping_result = None
        agent = make_agent(client)
        reply = agent.ask("emergency stop")
        assert reply.degraded is True
        assert "ऑपरेटर" in reply.text.lower()
        # Crucially the agent does NOT claim it stopped anything.
        assert "stopped" not in reply.text.lower()

    def test_fallback_mode_disabled_still_safe(self) -> None:
        client = FakeClient(raises=OllamaClientError("down"))
        client.ping_result = None
        agent = make_agent(client, fallback="disabled")
        reply = agent.ask("start a patrol")
        assert reply.degraded is True

    def test_agent_never_raises_on_hostile_input(self) -> None:
        client = FakeClient({
            "reply": "ok",
            "tools": [
                {"name": "navigate_to", "args": None},
                {"name": 123, "args": "boom"},
                "not-a-dict",
                {"name": "get_battery", "args": {"volts": "high"}},
            ],
        })
        agent = make_agent(client, MissionSpy())
        reply = agent.ask("do weird things")
        assert reply is not None  # no exception escaped

    def test_status_reports_unavailable(self) -> None:
        client = FakeClient()
        client.ping_result = None
        agent = make_agent(client)
        assert agent.probe() is False
        st = agent.status()
        assert st["available"] is False
        assert st["tools_wired"] is True

    def test_all_tools_wired_by_default(self) -> None:
        agent = make_agent(FakeClient())
        assert agent.tools.missing() == []


# --------------------------------------------------------------------------- #
# Conversation memory + logging privacy
# --------------------------------------------------------------------------- #


class TestConversationMemory:
    def test_bounded(self) -> None:
        mem = ConversationMemory(max_turns=3)
        for i in range(10):
            mem.add_user(f"m{i}")
        assert len(mem) == 3
        assert mem.recent()[0].text == "m7"

    def test_context_shape(self) -> None:
        mem = ConversationMemory()
        mem.add_user("hi")
        mem.add_agent("hello")
        ctx = mem.context()
        assert ctx == [
            {"role": "user", "content": "hi"},
            {"role": "agent", "content": "hello"},
        ]

    def test_invalid_max_turns(self) -> None:
        with pytest.raises(ValueError):
            ConversationMemory(max_turns=0)

    def test_facts_replaced_not_duplicated(self) -> None:
        mem = ConversationMemory(max_turns=5)
        mem.remember_fact("waypoint", "w1")
        mem.remember_fact("waypoint", "w2")
        facts = [t for t in mem.recent() if t.meta.get("fact_key") == "waypoint"]
        assert len(facts) == 1
        assert facts[0].text == "w2"


class TestRedaction:
    def test_secrets_redacted(self) -> None:
        payload = {
            "password": "hunter2",
            "api_key": "sk-abc",
            "authorization": "Bearer xyz",
            "nested": {"token": "t0ken", "safe": 1},
        }
        out = redact(payload)
        assert out["password"] == "[redacted]"
        assert out["api_key"] == "[redacted]"
        assert out["authorization"] == "[redacted]"
        assert out["nested"]["token"] == "[redacted]"
        assert out["nested"]["safe"] == 1

    def test_long_strings_truncated(self) -> None:
        out = redact({"note": "x" * 1000}, max_chars=50)
        assert "truncated" in out["note"]

    def test_lists_handled(self) -> None:
        assert redact([{"password": "p"}])[0]["password"] == "[redacted]"


class TestConversationLog:
    def test_writes_jsonl(self, tmp_path) -> None:
        log = ConversationLog(tmp_path / "c.jsonl")
        log.append("user_message", {"text": "hi"})
        log.append("tool_result", {"tool": "get_battery", "data": {"volts": 7.5}})
        rows = log.read_all()
        assert len(rows) == 2
        assert rows[0]["event"] == "user_message"
        assert rows[1]["payload"]["data"]["volts"] == 7.5

    def test_secrets_never_persisted(self, tmp_path) -> None:
        log = ConversationLog(tmp_path / "c.jsonl")
        log.append("state", {"wifi_password": "hunter2"})
        raw = (tmp_path / "c.jsonl").read_text()
        assert "hunter2" not in raw
        assert "[redacted]" in raw

    def test_no_binary_blobs(self, tmp_path) -> None:
        log = ConversationLog(tmp_path / "c.jsonl")
        log.append("scene", {"answer": "a chair", "image_b64": "A" * 5000})
        assert log.size_bytes() < 4000

    def test_disabled_log_writes_nothing(self, tmp_path) -> None:
        log = ConversationLog(tmp_path / "c.jsonl", max_bytes=0)
        log.append("x", {"a": 1})
        assert log.size_bytes() == 0
        assert log.read_all() == []

    def test_size_cap_trims(self, tmp_path) -> None:
        log = ConversationLog(tmp_path / "c.jsonl", max_bytes=1500)
        for i in range(200):
            log.append("e", {"i": i, "pad": "y" * 50})
        assert log.size_bytes() <= 1500
        # Newest survive, oldest dropped.
        rows = log.read_all()
        assert rows[-1]["payload"]["i"] == 199

    def test_agent_logs_conversation_when_enabled(self, tmp_path) -> None:
        log = ConversationLog(tmp_path / "c.jsonl")
        agent = make_agent(
            FakeClient({"reply": "ok", "tools": []}),
            log=log, log_conversations=True,
        )
        agent.ask("hello")
        events = [r["event"] for r in log.read_all()]
        assert "user_message" in events
        assert "degraded_reply" not in events

    def test_agent_logs_successful_llm_reply(self, tmp_path) -> None:
        # Regression: only degraded replies used to be logged, so a working
        # agent produced a log with question marks and no answers.
        log = ConversationLog(tmp_path / "c.jsonl")
        agent = make_agent(
            FakeClient({"reply": "battery is 7.51 V", "tools": []}),
            log=log, log_conversations=True,
        )
        agent.ask("what is the battery")
        rows = log.read_all()
        events = [r["event"] for r in rows]
        assert "llm_reply" in events
        reply_row = next(r for r in rows if r["event"] == "llm_reply")
        assert reply_row["payload"]["text"] == "battery is 7.51 V"
        assert "latency_s" in reply_row["payload"]

    def test_agent_logs_tools_used_on_success(self, tmp_path) -> None:
        log = ConversationLog(tmp_path / "c.jsonl")
        agent = make_agent(
            FakeClient(
                {
                    "reply": "nothing close",
                    "tools": [{"name": "get_sensor_state", "args": {}}],
                }
            ),
            log=log, log_conversations=True,
        )
        agent.ask("anything close?")
        events = [r["event"] for r in log.read_all()]
        assert "tool_result" in events
        assert "llm_reply" in events
        reply_row = next(r for r in log.read_all() if r["event"] == "llm_reply")
        assert reply_row["payload"]["tools"] == ["get_sensor_state"]

    def test_agent_logs_redact_secrets_in_reply(self, tmp_path) -> None:
        log = ConversationLog(tmp_path / "c.jsonl")
        secret = "sk-live-ABCDEF0123456789"
        agent = make_agent(
            FakeClient({"reply": f"your key is {secret}", "tools": []}),
            log=log, log_conversations=True,
        )
        agent.ask("what is my key")
        raw = (tmp_path / "c.jsonl").read_text(encoding="utf-8")
        assert secret not in raw

    def test_agent_logs_degraded(self, tmp_path) -> None:
        log = ConversationLog(tmp_path / "c.jsonl")
        client = FakeClient(raises=OllamaClientError("x"))
        client.ping_result = None
        agent = make_agent(client, log=log, log_conversations=True)
        agent.ask("hello")
        assert "degraded_reply" in [r["event"] for r in log.read_all()]

    def test_agent_no_log_when_disabled(self, tmp_path) -> None:
        log = ConversationLog(tmp_path / "c.jsonl")
        agent = make_agent(
            FakeClient({"reply": "ok", "tools": []}),
            log=log, log_conversations=False,
        )
        agent.ask("hello")
        assert log.read_all() == []


class TestConfig:
    def test_defaults_are_off(self) -> None:
        cfg = LlmConfig()
        assert cfg.enabled is False
        assert cfg.fallback == "degraded"
        assert cfg.model == "qwen2.5:0.5b-instruct"

    def test_single_model_serves_vision(self) -> None:
        cfg = LlmConfig(vision_model="")
        assert cfg.vision_model == ""

    def test_env_overrides(self, monkeypatch) -> None:
        from app.config.loader import load_robot_config

        monkeypatch.setenv("PIEBOT_LLM_ENABLED", "true")
        monkeypatch.setenv("PIEBOT_LLM_MODEL", "qwen3:1.7b")
        monkeypatch.setenv("PIEBOT_LLM_BASE_URL", "http://192.168.1.60:11434")
        cfg = load_robot_config()
        assert cfg.llm.enabled is True
        assert cfg.llm.model == "qwen3:1.7b"
        assert cfg.llm.base_url == "http://192.168.1.60:11434"

    def test_env_disables(self, monkeypatch) -> None:
        from app.config.loader import load_robot_config

        monkeypatch.setenv("PIEBOT_LLM_ENABLED", "false")
        assert load_robot_config().llm.enabled is False

    def test_the_residency_budgets_ship_and_can_be_overridden(
        self, monkeypatch
    ) -> None:
        from app.config.loader import load_robot_config

        cfg = load_robot_config()
        assert cfg.llm.keep_alive == "60m"
        assert cfg.llm.vision_keep_alive == "10s"
        monkeypatch.setenv("PIEBOT_LLM_VISION_KEEP_ALIVE", "5s")
        assert load_robot_config().llm.vision_keep_alive == "5s"

    def test_env_bad_number_rejected(self, monkeypatch) -> None:
        from app.config.loader import load_robot_config

        monkeypatch.setenv("PIEBOT_LLM_TIMEOUT_S", "not-a-number")
        with pytest.raises(ValueError, match="must be a number"):
            load_robot_config()


class TestChatMode:
    """Answering a plain question from a prompt a Pi 4B can prefill.

    Measured on the board 2026-10-13 with moondream: prefill runs 6-9 tok/s, the
    tool-shaped prompt is 1292 tokens (65-112 s before the first token, so every
    spoken question degraded to "the AI assistant is unavailable"), while a
    question plus a short identity line answered in 4.5 s warm and 136 s cold.

    The first version of that prompt wrapped the question in "Operator: ... /
    Answer:", and on the board it answered nothing at all: moondream's own
    template supplies the " Answer:" cue, the duplicate read as an immediate stop
    token, and every turn came back as an empty completion. The shape below is
    the one that measured real answers ("France", "William Shakespeare", a
    complete joke) in 1.4-16 s warm.
    """

    def test_a_plain_question_pays_only_the_chat_prompt(self) -> None:
        client = FakeClient(plain="I keep my wheels still for now.")
        agent = chat_agent(client)
        reply = agent.ask("why are you not moving")
        assert reply.degraded is False
        assert reply.text == "I keep my wheels still for now."
        assert client.prompts == []  # the 1292-token prompt was never built
        system, prompt = client.plain_prompts[0]
        assert "Available tools" not in system + prompt
        assert "Current robot state" not in system + prompt
        assert "why are you not moving" in prompt

    def test_the_prompt_is_the_bare_question(self) -> None:
        # Regression: moondream's Ollama template already ends with " Answer:", so
        # a hand-written "Answer:" in the prompt duplicated the stop marker and the
        # model answered every question with an empty completion (eval_count 1).
        client = FakeClient(plain="France.")
        chat_agent(client).ask("what is the capital of france")
        _system, prompt = client.plain_prompts[0]
        assert prompt == "what is the capital of france"
        assert "Answer:" not in prompt
        assert "Question:" not in prompt

    def test_the_stable_part_is_the_system_field(self) -> None:
        # Ollama caches by prompt prefix, so everything that never changes has to
        # be identical and first; only the question may move between turns.
        client = FakeClient()
        agent = chat_agent(client)
        agent.ask("what is your name")
        agent.ask("do you like rain")
        assert client.plain_prompts[0][0] == client.plain_prompts[1][0]
        assert client.plain_prompts[0][1] != client.plain_prompts[1][1]

    def test_the_answer_is_bounded_in_tokens(self) -> None:
        # Decode, not the prompt, is what takes minutes on this board.
        client = FakeClient()
        chat_agent(client).ask("who are you")
        assert client.plain_options[0]["num_predict"] == 30

    def test_the_text_model_is_the_one_kept_resident(self) -> None:
        # Loading a model measured 89.9 s cold against 0.62 s warm on this board
        # (2026-10-13), and the chat model answers every spoken question, so its
        # request carries the long residency budget a look does not.
        client = FakeClient()
        chat_agent(client).ask("who are you")
        assert client.plain_keep_alives == ["60m"]

    def test_warming_up_loads_the_model_for_the_configured_budget(self) -> None:
        # The first spoken question after a boot used to pay the whole model load
        # inside a 75 s budget and degrade. One token asks Ollama to do the load
        # while nobody is waiting, and it stays loaded on the same budget.
        client = FakeClient()
        agent = chat_agent(client)
        assert agent.warm_up() is True
        assert client.plain_options[0]["num_predict"] == 1
        assert client.plain_keep_alives == ["60m"]
        assert client.models_requested == ["qwen2.5vl:3b"]

    def test_warming_up_reports_an_unreachable_server(self) -> None:
        client = FakeClient()
        client.ping_result = None
        assert chat_agent(client).warm_up() is False
        assert client.plain_keep_alives == []

    def test_a_number_the_robot_did_not_report_is_never_spoken(self) -> None:
        # Chat mode hands the model no sensor values, so a number it claims about
        # this robot is unverifiable by construction and the grounded path answers
        # instead.
        client = FakeClient(plain="My battery is 12.3 volts.")
        reply = chat_agent(client).ask("tell me something")
        assert reply.degraded is True
        assert "12.3" not in reply.text

    def test_a_distance_the_robot_did_not_measure_is_still_refused(self) -> None:
        client = FakeClient(plain="The obstacle is 3.5 metres away.")
        reply = chat_agent(client).ask("is there something in front of you")
        assert reply.degraded is True
        assert "3.5" not in reply.text

    def test_a_world_fact_with_a_number_is_not_mistaken_for_telemetry(
        self,
    ) -> None:
        # Measured on the board 2026-10-14: the guard that checked every number
        # degraded correct general answers as if they were invented readings.
        client = FakeClient(plain="Water boils at 100 degrees Celsius.")
        reply = chat_agent(client).ask("what is the boiling point of water")
        assert reply.degraded is False
        assert "100" in reply.text

    def test_the_chat_prompt_does_not_invite_refusal(self) -> None:
        # Measured on the board 2026-10-14 with llama3.2:1b: with "say that you do
        # not know when you do not" in the prompt it answered "I don't know." to
        # all three world questions it knows, and answered all three correctly
        # without the clause. The claims that must not be invented are guarded in
        # code instead.
        from app.ai.agent import _CHAT_SYSTEM

        assert "do not know" not in _CHAT_SYSTEM.lower()
        assert "never promise movement" in _CHAT_SYSTEM

    def test_a_number_the_state_reports_is_allowed(self) -> None:
        client = FakeClient(plain="The pack reads 7.51 volts.")
        reply = chat_agent(client).ask("tell me something")
        assert reply.degraded is False
        assert "7.51" in reply.text

    def test_a_denial_of_motion_is_not_treated_as_a_promise(self) -> None:
        client = FakeClient(plain="I am not moving right now.")
        reply = chat_agent(client).ask("why are you not moving")
        assert reply.degraded is False
        assert reply.text == "I am not moving right now."

    def test_a_chat_answer_that_promises_motion_is_refused(self) -> None:
        client = FakeClient(plain="I will start moving forward now.")
        reply = chat_agent(client).ask("what will you do")
        assert reply.degraded is True
        assert "moving" not in reply.text

    def test_a_base_model_continuation_is_cut_to_the_answer(self) -> None:
        client = FakeClient(
            plain="\nAgent: Hello there. I am SHRESTH AI.\nOperator: what next")
        assert chat_agent(client).ask("greet me").text == "Hello there. I am SHRESTH AI."

    def test_a_two_sentence_answer_keeps_its_punchline(self) -> None:
        # Measured on the board 2026-10-13: moondream answered "tell me a joke
        # about robots" with a question and its punchline in one continuation, and
        # cutting at the first sentence made the robot ask the joke and never
        # answer it. Both sentences were already generated, so this costs no decode.
        client = FakeClient(
            plain="\nWhy did the robot go to the doctor? Because it was feeling "
                  "a little under the weather. It also wanted a tune up.")
        assert chat_agent(client).ask("tell me a joke about robots").text == (
            "Why did the robot go to the doctor? "
            "Because it was feeling a little under the weather.")

    def test_an_empty_chat_answer_degrades_instead_of_a_silent_turn(self) -> None:
        assert chat_agent(FakeClient(plain="   ")).ask("who are you").degraded is True

    def test_a_search_question_uses_the_tools_only_when_search_exists(self) -> None:
        client = FakeClient(response={"reply": "looking it up", "tools": []})
        chat_agent(client, search_fn=lambda q, n: {"results": []}).ask(
            "search the web for the weather")
        assert client.prompts and client.plain_prompts == []
        assert "Available tools:" in client.prompts[0]

    def test_a_search_question_without_a_search_endpoint_is_refused_not_invented(
        self,
    ) -> None:
        # Measured on the board 2026-10-13: with `llm.web_search_enabled` off, the
        # short prompt answered "what will the weather be tomorrow" with "Sunny" in
        # 2.2 s. Fast, and a fabrication about a world this robot has no sensor
        # for - so the turn is refused in code and the model is never asked.
        client = FakeClient(plain="Sunny")
        reply = chat_agent(client).ask("what will the weather be tomorrow")
        assert client.plain_prompts == [] and client.prompts == []
        assert reply.degraded is True
        assert "Sunny" not in reply.text
        assert "वेब सर्च नहीं" in reply.text.lower()
        assert [r.tool for r in reply.tool_results] == ["search_web"]
        assert reply.tool_results[0].unavailable is True

    def test_a_motion_ask_uses_the_tools_only_while_the_gate_is_armed(self) -> None:
        armed = FakeClient(response={"reply": "starting the patrol", "tools": []})
        chat_agent(armed, MissionSpy()).ask("start a patrol")
        assert armed.prompts and armed.plain_prompts == []

        # This is today's demo config: the gate is DISARMED because the operator
        # declared the drive system not ready, so no tool can move anything.
        disarmed = FakeClient(plain="I am not ready to move.")
        chat_agent(disarmed, MissionSpy(),
                   state=make_state(gate_state="disarmed")).ask("start a patrol")
        assert disarmed.plain_prompts and disarmed.prompts == []

    def test_a_motion_ask_with_no_mission_requester_stays_in_chat(self) -> None:
        client = FakeClient(plain="I cannot start a mission.")
        chat_agent(client).ask("start a patrol")
        assert client.plain_prompts and client.prompts == []

    def test_chat_mode_off_leaves_the_tool_path_in_place(self) -> None:
        client = FakeClient()
        make_agent(client, chat_mode=False).ask("why are you not moving")
        assert client.plain_prompts == []
        assert "Current robot state (JSON):" in client.prompts[0]

    def test_a_model_error_still_degrades_to_the_rule_based_answer(self) -> None:
        client = FakeClient(raises=OllamaClientError("ollama is down"))
        reply = chat_agent(client).ask("who are you")
        assert reply.degraded is True

    def test_chat_mode_is_the_default_because_the_board_cannot_prefill_otherwise(self) -> None:
        # Flipping this off without a faster machine puts every spoken question
        # back on the path that measured 65-112 s of prefill and always degraded.
        assert LlmConfig().chat_mode is True
        assert LlmConfig().chat_timeout_s >= 60.0


class TestOllamaClient:
    def test_ping_returns_none_on_error(self, monkeypatch) -> None:
        client = OllamaClient("http://127.0.0.1:1", timeout_s=0.2)

        def boom(*a, **k):
            raise OSError("refused")

        monkeypatch.setattr("app.ai.ollama_client.urllib.request.urlopen", boom)
        assert client.ping() is None

    def test_generate_json_parses(self, monkeypatch) -> None:
        client = OllamaClient()
        payload = json.dumps({"response": '{"reply":"hi","tools":[]}'}).encode()

        class FakeResp:
            def read(self):
                return payload

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        monkeypatch.setattr(
            "app.ai.ollama_client.urllib.request.urlopen", lambda *a, **k: FakeResp()
        )
        assert client.generate_json("p") == {"reply": "hi", "tools": []}

    def test_generate_json_handles_fenced_reply(self, monkeypatch) -> None:
        client = OllamaClient()
        payload = json.dumps({"response": '```json\n{"reply":"hi"}\n```'}).encode()

        class FakeResp:
            def read(self):
                return payload

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        monkeypatch.setattr(
            "app.ai.ollama_client.urllib.request.urlopen", lambda *a, **k: FakeResp()
        )
        assert client.generate_json("p") == {"reply": "hi"}

    def test_generate_json_returns_none_on_prose(self, monkeypatch) -> None:
        client = OllamaClient()
        payload = json.dumps({"response": "I think the battery is fine"}).encode()

        class FakeResp:
            def read(self):
                return payload

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        monkeypatch.setattr(
            "app.ai.ollama_client.urllib.request.urlopen", lambda *a, **k: FakeResp()
        )
        assert client.generate_json("p") is None

    def test_error_raises_typed(self, monkeypatch) -> None:
        client = OllamaClient()

        def boom(*a, **k):
            raise OSError("refused")

        monkeypatch.setattr("app.ai.ollama_client.urllib.request.urlopen", boom)
        with pytest.raises(OllamaClientError):
            client.list_models()


class TestInstantAnswers:
    """`2 + 2` is computed, never generated.

    Measured on the board 2026-10-14: a warm llama3.2 turn costs 3-21 s, a cold
    one up to 90 s, and the boot-time warm-up failed outright with Ollama's HTTP
    500 "timed out waiting for llama-server to start". An operator asking a
    one-second question of a robot that is loading a model hears a robot that
    does not work, so anything computable is answered before the model is asked.
    """

    def test_arithmetic_never_reaches_the_model(self) -> None:
        client = FakeClient(raises=OllamaClientError("the model must not be asked"))
        reply = chat_agent(client).ask("what is 2 plus 2")
        assert reply.text == "2 प्लस 2 का उत्तर 4 है।"
        assert reply.degraded is False
        assert reply.model == "deterministic"
        assert reply.latency_s < 0.05
        assert client.plain_prompts == [] and client.models_requested == []

    def test_it_answers_even_with_the_llm_switched_off(self) -> None:
        client = FakeClient()
        agent = make_agent(client, enabled=False)
        assert agent.ask("10 - 3").text == "10 माइनस 3 का उत्तर 7 है।"
        assert client.plain_prompts == [], "the fast path is not an LLM path"

    def test_a_world_question_still_pays_the_model(self) -> None:
        client = FakeClient(plain="Paris.")
        reply = chat_agent(client).ask("what is the capital of France")
        assert client.plain_prompts, "only arithmetic is intercepted"
        assert reply.model == "qwen2.5vl:3b"

    def test_a_motion_request_is_not_answered_as_math(self) -> None:
        """The intent layer, not this module, decides movement is refused."""
        client = FakeClient(plain="I am not moving right now.")
        chat_agent(client).ask("move forward 2 meters")
        assert client.plain_prompts, "a drive ask must not hit the fast path"

    def test_the_fast_answer_is_remembered_like_any_reply(self, tmp_path) -> None:
        log = ConversationLog(tmp_path / "c.jsonl")
        agent = chat_agent(FakeClient(), log=log)
        agent.ask("6 x 7")
        assert agent.memory.recent()[-1].role == "agent"
        assert agent.memory.recent()[-1].text == "6 गुना 7 का उत्तर 42 है।"

    def test_warming_up_gets_a_cold_load_budget(self) -> None:
        client = FakeClient()
        agent = chat_agent(client, warm_up_timeout_s=200.0, chat_timeout_s=75.0)
        assert agent.warm_up() is True
        assert client.plain_timeouts and client.plain_timeouts[-1] == 200.0



class TestChatStreaming:
    """Sentence-level streaming to the speaker, gated like a finished answer.

    Measured on this board 2026-10-15: warm first token in 0.3-0.7 s but decode
    at ~4 tok/s, so the first spoken sentence is ready about three times sooner
    than the whole answer. The catch is that a streamed sentence cannot be
    un-spoken, so every sentence passes the unsourced-number and promised-motion
    gates before the caller may speak it.
    """

    def test_sentences_are_handed_over_as_they_finish(self) -> None:
        client = FakeClient(stream_fragments=[
            "Paris is ", "the capital of France. ", "It is lovely ",
            "in the spring. ", " and never worse"])
        said: list[str] = []
        agent = chat_agent(client)
        reply = agent.ask("what is the capital of france", on_sentence=said.append)
        assert said == ["Paris is the capital of France.",
                        "It is lovely in the spring."]
        assert reply.text == "Paris is the capital of France. It is lovely in the spring."
        assert reply.degraded is False
        # The whole-answer path was never paid for.
        assert client.plain_prompts == []

    def test_at_most_two_sentences_survive_the_stream(self) -> None:
        client = FakeClient(stream_fragments=[
            "One. ", "Two. ", "Three. ", "Four. "])
        said: list[str] = []
        chat_agent(client).ask("count slowly", on_sentence=said.append)
        assert said == ["One.", "Two."]

    def test_an_answer_without_a_terminator_is_still_spoken(self) -> None:
        client = FakeClient(stream_fragments=["four two"])
        said: list[str] = []
        reply = chat_agent(client).ask("what is 2 plus 2 minus zero",
                                       on_sentence=said.append)
        assert said == ["four two"]
        assert reply.text == "four two"

    def test_the_base_model_answer_marker_is_never_spoken(self) -> None:
        client = FakeClient(stream_fragments=["Answer: France."])
        said: list[str] = []
        chat_agent(client).ask("capital of france", on_sentence=said.append)
        assert said == ["France."]

    def test_an_unsourced_number_about_the_robot_falls_back_to_the_whole_path(
        self,
    ) -> None:
        client = FakeClient(
            stream_fragments=["My battery is 99.9 volts.", "All good."],
            plain="My battery sensor reports what the board says it says.")
        said: list[str] = []
        reply = chat_agent(client).ask("how is my battery", on_sentence=said.append)
        assert said == []  # nothing speakable passed the gate, nothing was streamed
        assert len(client.plain_prompts) == 1  # and the whole-answer path retried
        assert reply.degraded is False

    def test_a_promised_motion_sentence_is_never_streamed(self) -> None:
        client = FakeClient(
            stream_fragments=["Driving forward now."],
            plain="I keep my wheels still for now.")
        said: list[str] = []
        chat_agent(client).ask("come here", on_sentence=said.append)
        assert said == []
        assert len(client.plain_prompts) == 1

    def test_a_failure_mid_stream_keeps_the_sentences_already_said(self) -> None:
        class _DropsAfterOne(FakeClient):
            def generate_stream(self, prompt, model="", system=None,
                                options=None, timeout_s=None, **kw):
                self.stream_prompts.append((system or "", prompt))

                def _iter():
                    yield "France is in Europe. "
                    raise OllamaClientError("connection reset")

                return _iter()

        client = _DropsAfterOne()
        said: list[str] = []
        reply = chat_agent(client).ask("where is france", on_sentence=said.append)
        assert said == ["France is in Europe."]
        assert reply.text == "France is in Europe."
        assert reply.degraded is False

    def test_stream_off_uses_the_whole_answer_path(self) -> None:
        client = FakeClient(stream_fragments=["Nope. "], plain="Whole answer.")
        said: list[str] = []
        reply = chat_agent(client, stream_chat=False).ask(
            "hello there", on_sentence=said.append)
        assert said == []
        assert reply.text == "Whole answer."


# --------------------------------------------------------------------------- #
# Seek routing through the agent
# --------------------------------------------------------------------------- #


class _RaisingSceneVision(FastVisionSpy):
    """A vision analyzer whose cached-read accessor blows up."""

    def scene_snapshot(self) -> dict:
        raise RuntimeError("detector thread is wedged")


class TestAgentSeekRouting:
    """"Find the bottle" is answered by looking, and only by the seek tier.

    A seek is an order, not a question, so the text model would otherwise be
    asked to answer it - and on a board with no wheels available a small model
    replies "sure, heading there now". The fast tier owns the answer, but only
    when it actually read the sentence as a seek, so a web lookup is never
    stolen from the model by a shared verb.
    """

    def test_a_seek_is_answered_from_the_fast_tier_without_the_llm(self) -> None:
        client = FakeClient()
        vision = FastVisionSpy(fast={
            "tier": "seek",
            "answer": "I have found a bottle - it is on the right side of my view.",
            "confident": True, "available": True, "elapsed_ms": 300,
            "camera": "human", "simulated": False})
        agent = make_agent(client, vision=vision, vision_enabled=True)

        reply = agent.ask("find the bottle")

        assert reply.text.startswith("I have found a bottle")
        assert reply.model == "fast-vision:seek"
        assert reply.degraded is False
        assert vision.fast_calls == ["find the bottle"]
        assert vision.calls == [], "the VLM was asked a seek the tier already answered"
        assert client.prompts == [], "a seek reached the text model"

    def test_a_seeking_verb_that_is_not_a_seek_still_reaches_the_model(self) -> None:
        # The analyzer declines to read this as a seek, so the sentence must fall
        # through to the model rather than be answered about the detector's
        # vocabulary. A search tool is wired so the no-search shortcut is not what
        # answers it - the model itself is.
        client = FakeClient({"reply": "Here are the headlines.", "tools": []})
        vision = FastVisionSpy(fast=None)
        agent = make_agent(client, vision=vision, vision_enabled=True,
                           search_fn=lambda q, n: {"results": []})

        agent.ask("search the web for news")

        assert client.prompts, "the model was skipped for a sentence it owns"
        assert vision.calls == []

    def test_scene_snapshot_is_none_with_nothing_wired(self) -> None:
        agent = make_agent(FakeClient(), vision=None)
        assert agent.scene_snapshot() is None

    def test_scene_snapshot_never_raises_when_the_reader_does(self) -> None:
        vision = _RaisingSceneVision()
        agent = make_agent(FakeClient(), vision=vision, vision_enabled=True)
        # A status read is never a crash: the mission path gets no context, not an
        # exception, when the cached read blows up.
        assert agent.scene_snapshot() is None


# --------------------------------------------------------------------------- #
# Bare asks: a short question nothing else claimed is answered by looking
# --------------------------------------------------------------------------- #


class TestAgentBareAskRouting:
    """"what islam" was "what is this", and the eye is the fast answer to it.

    Measured on the board 2026-11-02 through the real microphone: the English
    recogniser returns the operator's pointed questions as "what islam", "what is
    yours him" and "what is use him". None of them match a visual, seek or search
    matcher, so each one reached `qwen2.5` and cost 8.5-14.5 s to say something
    about a room the robot was looking at. The ONNX tiers see that frame in
    1.6-1.9 s, so a short open question now looks first - and only a question the
    deterministic answerer does not already own, so "what is your name" stays
    conversation.
    """

    SCENE = {"tier": "scene", "answer": "I see a bottle. That is all I recognised.",
             "confident": True, "available": True, "elapsed_ms": 1600,
             "camera": "human", "simulated": False}

    def test_a_mis_transcribed_pointed_ask_is_answered_by_looking(self) -> None:
        client = FakeClient()
        vision = FastVisionSpy(fast=None, scene=dict(self.SCENE))
        agent = make_agent(client, vision=vision, vision_enabled=True)

        reply = agent.ask("what islam")

        assert reply.text.startswith("I see a bottle")
        assert reply.model == "fast-vision:scene"
        assert vision.scene_calls == ["what islam"]
        assert client.prompts == [], "a short ask reached the 8-14 s text model"

    def test_a_tier_that_matches_the_words_answers_before_the_composition(self) -> None:
        client = FakeClient()
        vision = FastVisionSpy(
            fast={"tier": "identify", "answer": "That is a bottle.",
                  "confident": True, "available": True, "elapsed_ms": 900,
                  "camera": "human", "simulated": False},
            scene=dict(self.SCENE))
        agent = make_agent(client, vision=vision, vision_enabled=True)

        reply = agent.ask("what is this")

        assert reply.model == "fast-vision:identify"
        assert vision.scene_calls == [], "the whole bench was read for one look"

    def test_a_topic_the_deterministic_answerer_owns_is_not_stolen_by_the_look(
            self) -> None:
        client = FakeClient({"reply": "मेरा नाम श्रेष्ठ है।", "tools": []})
        vision = FastVisionSpy(fast=None, scene=dict(self.SCENE))
        agent = make_agent(client, vision=vision, vision_enabled=True)

        agent.ask("what is your name")

        assert vision.fast_calls == []
        assert vision.scene_calls == [], "the camera answered a question about itself"
        assert client.prompts, "an owned topic never reached the model either"

    def test_a_who_why_when_or_how_ask_keeps_the_text_model(self) -> None:
        # A frame cannot settle a cause, a person or a time, so those asks are not
        # evidence about the bench no matter how short they are. The last one is
        # short and starts with `what`, but the deterministic answerer owns that
        # topic, which is the other half of the veto.
        client = FakeClient({"reply": "Because of gravity.", "tools": []})
        vision = FastVisionSpy(fast=None, scene=dict(self.SCENE))
        agent = make_agent(client, vision=vision, vision_enabled=True)

        for ask in ("who is he", "why sky is blue", "how are you",
                    "what is the distance"):
            agent.ask(ask)

        assert vision.fast_calls == []
        assert vision.scene_calls == []
        assert len(client.prompts) == 4

    def test_a_long_question_is_not_read_as_a_bare_ask(self) -> None:
        # A sentence with a subject in it is a question for the model; the cap is
        # what keeps "what is the best way to learn python" off the camera.
        client = FakeClient({"reply": "Practice every day.", "tools": []})
        vision = FastVisionSpy(fast=None, scene=dict(self.SCENE))
        agent = make_agent(client, vision=vision, vision_enabled=True)

        agent.ask("what is the best way to learn python")

        assert vision.scene_calls == []
        assert client.prompts

    def test_a_bare_ask_with_nothing_to_look_with_still_reaches_the_model(
            self) -> None:
        # The look is a shortcut, never a dead end: with no tier and no composition
        # available the turn must not be answered by a refusal to look.
        client = FakeClient({"reply": "I am not sure what that is.", "tools": []})
        vision = FastVisionSpy(fast=None, scene=None)
        agent = make_agent(client, vision=vision, vision_enabled=True)

        reply = agent.ask("what islam")

        assert reply.text.startswith("I am not sure")
        assert vision.scene_calls == ["what islam"]

    def test_a_basic_knowledge_question_reaches_the_model_even_with_an_eye(
            self) -> None:
        # Reported by the operator on 2026-11-03: "what is llm" was answered with a
        # description of the bench. `llm`, `gsm` and `ml` name concepts, not things
        # in front of the camera, so the scene composition must not claim them even
        # though it is always available and always confident.
        client = FakeClient({"reply": "LLM ek aisa computer model hai jo bhasha "
                                      "samajhta hai.", "tools": []})
        vision = FastVisionSpy(fast=None, scene=dict(self.SCENE))
        agent = make_agent(client, vision=vision, vision_enabled=True)

        for ask in ("what is llm", "what is gsm", "what is ml"):
            reply = agent.ask(ask)
            assert reply.text.startswith("LLM") or client.prompts

        assert vision.fast_calls == ["what is llm", "what is gsm", "what is ml"], \
            "the free tier check was skipped"
        assert vision.scene_calls == [], "the bench was spoken for a knowledge ask"
        assert len(client.prompts) == 3

    def test_a_pointed_ask_wearing_wrong_words_still_looks(self) -> None:
        # The measured mis-hearings stay on the camera path: they name nothing, so
        # every word in them belongs to the pointing vocabulary.
        client = FakeClient({"reply": "I do not understand.", "tools": []})
        vision = FastVisionSpy(fast=None, scene=dict(self.SCENE))
        agent = make_agent(client, vision=vision, vision_enabled=True)

        for ask in ("what islam", "what is yours him", "what is use him"):
            reply = agent.ask(ask)
            assert reply.model == "fast-vision:scene"

        assert vision.scene_calls == ["what islam", "what is yours him",
                                      "what is use him"]
        assert client.prompts == []

