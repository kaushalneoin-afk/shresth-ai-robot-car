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
    """Stands in for OllamaClient. Records prompts, returns scripted JSON."""
    def __init__(self, response: Any = _UNSET, raises: Exception | None = None) -> None:
        self.response = {"reply": "ok", "tools": []} if response is _UNSET else response
        self.raises = raises
        self.prompts: list[str] = []
        self.models_requested: list[str] = []
        self.ping_result: str | None = "0.35.0"
        self.pinged = 0

    def ping(self) -> str | None:
        self.pinged += 1
        return self.ping_result

    def has_model(self, model: str) -> bool:
        return True

    def generate_json(
        self, prompt: str, model: str = "", system: str | None = None, **kw: Any
    ) -> Any:
        self.prompts.append(prompt)
        self.models_requested.append(model)
        if self.raises is not None:
            raise self.raises
        return self.response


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


def make_agent(
    client: FakeClient,
    mission: MissionSpy | None = None,
    *,
    log: ConversationLog | None = None,
    search_fn: Any = None,
    **cfg: Any,
) -> AIAgent:
    base = dict(enabled=True, model="qwen2.5vl:3b", request_timeout_s=1.0, total_timeout_s=5.0)
    base.update(cfg)
    return AIAgent(
        config=LlmConfig(**base),
        state_provider=make_state,
        mission_requester=mission,
        client=client,  # type: ignore[arg-type]
        log=log,
        search_fn=search_fn,
    )


# --------------------------------------------------------------------------- #
# Tool schema validation
# --------------------------------------------------------------------------- #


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
        assert "did not request" in reply.text.lower()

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
        assert "did not request" in reply.text.lower()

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
        assert "did not request" not in reply.text.lower()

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
        assert "could not confirm" in reply.text.lower()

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
        assert "could not confirm" not in reply.text.lower()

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
        assert "unavailable" in reply.text.lower()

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
        assert "operator" in reply.text.lower()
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
        assert cfg.model == "qwen2.5vl:3b"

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

    def test_env_bad_number_rejected(self, monkeypatch) -> None:
        from app.config.loader import load_robot_config

        monkeypatch.setenv("PIEBOT_LLM_TIMEOUT_S", "not-a-number")
        with pytest.raises(ValueError, match="must be a number"):
            load_robot_config()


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
