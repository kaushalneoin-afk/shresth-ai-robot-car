"""Phase 6 AI agent: local Ollama, advisory only.

The agent answers questions about the robot and REQUESTS missions/navigation.
It is deliberately not a controller. The chain for any movement is unchanged and
still mandatory (AGENTS.md rule 1):

    user text
      -> AIAgent.ask()                    (this module; local LLM, no motors)
      -> tool call e.g. navigate_to        (validated by app.ai.tools)
      -> UserIntent                        (app.ai.intent, deterministic)
      -> MissionPlanner                    (app.missions.planner)
      -> NavigationEngine                  (app.navigation.engine)
      -> MotorService.request()            (app.safety.service)
      -> DeterministicMotionController.compute()
      -> SafetyGate.filter()               (app.safety.gate)
      -> Esp32LinkClient.send_motor()      (app.communication.link)
      -> ESP32 -> L298N

What this module CANNOT do, by construction:
  * produce or pass a motor duty, velocity, or PWM value
  * call `MotorService.request`/`emergency_stop`, `SafetyGate`, or a link
  * arm/disarm the gate or clear an E-stop latch
  * block the runtime tick loop indefinitely

The agent holds no reference to a link, a gate, or a motor service. Handlers are
bound to read-only state providers plus a *mission request callback*, so the
worst case is "a mission was requested" - which the planner, engine, and gate can
all still refuse. E-stop is not exposed as a tool at all: stopping is a
deterministic path that must work with the LLM absent (AGENTS.md rule 1).

Failure behaviour is the point of the fallback: if Ollama is missing, slow, or
returns garbage, `ask()` returns a degraded answer produced by the deterministic
rule layer, and the robot keeps working for manual/bench/safety operation.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from app.ai.conversation import ConversationLog, ConversationMemory, redact
from app.ai.intent import DEFAULT_INTENT_PROCESSOR, IntentProcessor, UserIntent
from app.ai.ollama_client import OllamaClient, OllamaClientError
from app.ai.tools import MOTION_TOOLS, ToolRegistry, ToolResult
from app.config.models import LlmConfig

logger = logging.getLogger("robot.ai.agent")

SYSTEM_PROMPT = """You are the onboard assistant for a small mobile robot.

You have NO ability to control motors directly. You can only read state and
request actions; every motion goes through a deterministic controller and a
safety gate that can refuse it. Never claim you moved the robot unless a tool
returned ok=true.

Rules:
- Use a tool for anything about the real robot. Do not guess sensor values.
- If a tool reports unavailable=true, say plainly that it is unavailable. Never
  invent battery levels, people, or scene contents.
- Stopping the robot is handled by the operator, not by you.
- Answer in one or two short sentences unless asked for detail.
- Respond with a single JSON object: {"reply": str, "tools": [ {name, args}, ... ]}

CRITICAL: asking the robot to DO something is not the same as describing one.
If the operator asks you to navigate, patrol, follow, return to dock, or start
or change a mission, you MUST include the matching tool call in "tools".
Never reply "requesting ..." or "I will ..." on your own - that is a false
promise to the operator. Only report an action as done or underway when the
tool result confirms it.

Examples:

Operator: "what is your battery?"
{"reply": "Battery is 7.51 V.", "tools": [{"name": "get_battery", "args": {}}]}

Operator: "is anything close?"
{"reply": "Nearest reading is 44 cm at front_left.",
 "tools": [{"name": "get_sensor_state", "args": {}}]}

Operator: "navigate to w2"
{"reply": "Navigating to w2.",
 "tools": [{"name": "navigate_to", "args": {"waypoint": "w2"}}]}

Operator: "start a 3 lap patrol"
{"reply": "Starting a 3 lap patrol.",
 "tools": [{"name": "start_patrol", "args": {"laps": 3}}]}

Operator: "what can you do?"
{"reply": "I can read status, battery, sensors and camera, and request "
          "navigation, patrol, follow and return-to-dock.", "tools": []}
"""

# Phrasing that signals the assistant is narrating an action it may not have
# performed. Matched case-insensitively anywhere in the reply.
_PROMISE_RE = re.compile(
    r"\b("
    r"navigat\w*|patrol\w*|returning|heading|driving|moving|"
    r"i(?:'ll| will| am|'m)\s+(?:now|start\w*|go|do|run|send|request\w*)|"
    r"requesting|queued|initiat\w*|dispatch\w*|executing|"
    r"starting|setting\s+course"
    r")\b",
    re.I,
)

# Operator phrasings that ask for the robot to DO something rather than report.
_ACTION_REQUEST_RE = re.compile(
    r"\b("
    r"navigate|go\s+to|head\s+to|drive\s+to|move\s+to|"
    r"patrol|follow|return\s+to(\s+the)?\s+dock|go\s+home|"
    r"start|begin|resume|create|resume|"
    r"waypoint"
    r")\b",
    re.I,
)


def _promises_action(text: str) -> bool:
    """True if `text` claims or narrates performing an action."""
    return bool(_PROMISE_RE.search(text))


def intent_is_action(text: str) -> bool:
    """True if the operator asked for the robot to do something."""
    return bool(_ACTION_REQUEST_RE.search(text))


_NUMBER_RE = re.compile(r"\d+(?:\.\d+)?")

# Values the robot legitimately quotes that are not sensor readings, so the
# grounding check does not flag them as invented measurements.
_ALLOWED_NON_MEASUREMENTS = {"1", "2", "3", "4"}


def _numbers_in(data: Any) -> set[str]:
    """Every numeric literal appearing anywhere in tool/state data."""
    out: set[str] = set()

    def walk(node: Any) -> None:
        if isinstance(node, bool):
            return
        if isinstance(node, (int, float)):
            out.add(f"{float(node):g}")
            return
        if isinstance(node, str):
            out.update(_NUMBER_RE.findall(node))
            return
        if isinstance(node, dict):
            for k, v in node.items():
                walk(k)
                walk(v)
            return
        if isinstance(node, (list, tuple, set)):
            for item in node:
                walk(item)

    walk(data)
    return out


@dataclass
class AgentReply:
    """One agent turn. `degraded` means the LLM was unusable and the
    deterministic rule-based path answered instead."""

    text: str
    degraded: bool = False
    reason: str = ""
    tool_results: list[ToolResult] = field(default_factory=list)
    latency_s: float = 0.0
    model: str = ""
    simulated: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "degraded": self.degraded,
            "reason": self.reason,
            "tools": [r.to_dict() for r in self.tool_results],
            "latency_s": round(self.latency_s, 3),
            "model": self.model,
            "simulated": self.simulated,
        }


@dataclass
class RobotStateView:
    """Read-only snapshot handed to handlers and the model.

    Assembled by the runtime from real sources. The agent never queries hardware
    itself; it only sees this.
    """

    lifecycle_state: str = "unknown"
    mode: str = "unknown"
    gate_state: str = "unknown"
    estop_latched: bool = False
    battery_volts: float | None = None
    battery_ok: bool = True
    clearances_cm: dict[str, float | None] = field(default_factory=dict)
    camera: dict[str, Any] = field(default_factory=dict)
    active_mission: dict[str, Any] | None = None
    history: list[dict[str, Any]] = field(default_factory=list)

    def summary(self) -> dict[str, Any]:
        """Redacted, size-capped dict for the prompt and the log."""
        return redact(
            {
                "lifecycle_state": self.lifecycle_state,
                "mode": self.mode,
                "gate_state": self.gate_state,
                "estop_latched": self.estop_latched,
                "battery_volts": self.battery_volts,
                "battery_ok": self.battery_ok,
                "clearances_cm": self.clearances_cm,
                "camera": self.camera,
                "active_mission": self.active_mission,
            }
        )


# A mission request is handed back to the runtime, which owns the planner.
MissionRequester = Callable[[str, dict[str, Any]], dict[str, Any]]


class AIAgent:
    """Local-LLM agent. `state_provider` supplies RobotStateView on demand."""

    def __init__(
        self,
        config: LlmConfig,
        state_provider: Callable[[], RobotStateView],
        mission_requester: MissionRequester | None = None,
        client: OllamaClient | None = None,
        log: ConversationLog | None = None,
        intent_processor: IntentProcessor | None = None,
        search_fn: Callable[[str, int], dict[str, Any]] | None = None,
        vision_analyzer: Any | None = None,
    ) -> None:
        self.config = config
        self._state = state_provider
        self._request_mission = mission_requester
        self._search = search_fn
        self._vision = vision_analyzer
        self._intents = intent_processor or DEFAULT_INTENT_PROCESSOR
        self._log = log
        self._client = client or OllamaClient(config.base_url, config.request_timeout_s)
        self.memory = ConversationMemory(config.history_turns)
        self.tools = ToolRegistry()
        self._available: bool | None = None
        self._busy = False
        self._wire_tools()

    # -- availability ------------------------------------------------------- #

    @property
    def enabled(self) -> bool:
        return self.config.enabled

    @property
    def available(self) -> bool:
        """Cached reachability probe. None = not probed yet."""
        return bool(self._available)

    def probe(self) -> bool:
        """Check Ollama reachability. Never raises."""
        if not self.config.enabled:
            self._available = False
            return False
        try:
            self._available = self._client.ping() is not None
        except OllamaClientError:
            self._available = False
        return bool(self._available)

    @property
    def busy(self) -> bool:
        return self._busy

    def status(self) -> dict[str, Any]:
        return {
            "enabled": self.config.enabled,
            "available": self.available,
            "model": self.config.model,
            "vision_enabled": self.config.vision_enabled,
            "tools_wired": not self.tools.missing(),
            "missing_tools": self.tools.missing(),
            "turns_in_memory": len(self.memory),
            "busy": self._busy,
        }

    # -- tool wiring -------------------------------------------------------- #

    def _wire_tools(self) -> None:
        """Bind every tool to a read-only provider or the mission requester."""
        t = self.tools

        t.register("get_robot_status", lambda a: {
            "lifecycle_state": (v := self._state()).lifecycle_state,
            "mode": v.mode,
            "gate_state": v.gate_state,
            "estop_latched": v.estop_latched,
        })
        t.register("get_battery", lambda a: {
            "volts": (v := self._state()).battery_volts,
            "ok": v.battery_ok,
            "measured": v.battery_volts is not None,
        })
        t.register("get_sensor_state", lambda a: {
            "clearances_cm": (v := self._state()).clearances_cm,
            "note": "null means no echo received; treat as unknown, not clear",
        })
        t.register("get_camera_state", lambda a: {
            "camera": (v := self._state()).camera or {},
        })
        t.register("get_mission_state", lambda a: {
            "active": (v := self._state()).active_mission,
            "recent": (v := self._state()).history[-5:],
        })

        # Mission lifecycle: these mutate robot state but do NOT emit motion.
        t.register("create_mission", lambda a: self._mission("create", a))
        t.register("pause_mission", lambda a: self._mission("pause", a))
        t.register("resume_mission", lambda a: self._mission("resume", a))
        t.register("cancel_mission", lambda a: self._mission("cancel", a))

        # Motion requests: delegated, never executed here.
        t.register("navigate_to", lambda a: self._motion("navigate_to", a))
        t.register("start_patrol", lambda a: self._motion("start_patrol", a))
        t.register("return_to_dock", lambda a: self._motion("return_to_dock", a))
        t.register("follow_person", lambda a: self._motion("follow_person", a))

        t.register("analyze_scene", self._analyze_scene)
        t.register("search_web", self._search_web)

    def _mission(self, action: str, args: dict[str, Any]) -> dict[str, Any]:
        if self._request_mission is None:
            raise LookupError(
                "no mission requester wired (agent cannot change missions)"
            )
        return self._request_mission(action, args)

    def _motion(self, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        """Turn a validated motion tool into a deterministic intent request.

        The request goes back to the runtime as TEXT/structured intent and is
        re-parsed by `IntentProcessor`. The model never supplies a speed, and
        this function never calls a motor service.
        """
        if self._request_mission is None:
            raise LookupError(
                "no mission requester wired (agent cannot request motion)"
            )
        if tool == "navigate_to":
            intent = UserIntent(
                action="mission", target=str(args["waypoint"]),
                params={"waypoint": args["waypoint"], "source": "ai_agent"},
                text=f"navigate to {args['waypoint']}",
            )
        elif tool == "start_patrol":
            intent = UserIntent(
                action="mission", target="patrol",
                params={"laps": args.get("laps", 1), "source": "ai_agent"},
                text="start a patrol sweep",
            )
        elif tool == "return_to_dock":
            intent = UserIntent(
                action="mission", target="return-to-dock",
                params={"source": "ai_agent"}, text="return to dock",
            )
        else:  # follow_person
            intent = UserIntent(
                action="mission", target="follow-me",
                params={"source": "ai_agent"}, text="follow me",
            )
        return self._request_mission("plan", {"intent": intent, "tool": tool})

    def _analyze_scene(self, args: dict[str, Any]) -> dict[str, Any]:
        if not self.config.vision_enabled:
            raise LookupError("vision is disabled; enable llm.vision_enabled and run vision")
        if self._vision is None:
            raise LookupError(
                "no vision analyzer attached (needs a camera and the vision pipeline)"
            )
        question = str(args.get("question") or "What do you see in front of the robot?")
        result = self._vision.describe(question)
        # Frames are never persisted; only this description reaches the log.
        return dict(result)

    def _confirm_person(self) -> dict[str, Any]:
        """Shared gate for follow_person: a person must actually be detected."""
        if self._vision is None:
            raise LookupError("no vision analyzer attached; cannot confirm a person")
        detection = self._vision.detect_person()
        if not detection.get("detected"):
            raise LookupError(
                str(detection.get("reason") or "no person detected; follow not started")
            )
        return detection

    def _search_web(self, args: dict[str, Any]) -> dict[str, Any]:
        if self._search is None:
            raise LookupError("no web search endpoint configured")
        return self._search(args["query"], int(args.get("max_results", 3)))

    # -- main entry --------------------------------------------------------- #

    def ask(self, text: str) -> AgentReply:
        """Answer `text`. Never raises; degrades to the rule-based path."""
        started = time.monotonic()
        self.memory.add_user(text)
        if self.config.log_conversations and self._log is not None:
            self._log.append("user_message", {"text": text})

        if not self.config.enabled:
            return self._degrade(text, "llm disabled in config", started)

        self._busy = True
        try:
            reply = self._ask_llm(text, started)
        except (OllamaClientError, TimeoutError, OSError) as exc:
            self._available = False
            logger.warning("llm unavailable (%s); degrading", exc)
            reply = self._degrade(text, f"llm error: {exc}", started)
        except Exception:  # noqa: BLE001 - an agent fault must not stop the robot
            logger.exception("agent failure; degrading")
            reply = self._degrade(text, "agent error", started)
        finally:
            self._busy = False
        return reply

    def _ask_llm(self, text: str, started: float) -> AgentReply:
        if not self.available and not self.probe():
            return self._degrade(text, "ollama unreachable", started)

        prompt = self._build_prompt(text)
        budget = self.config.total_timeout_s
        remaining = budget - (time.monotonic() - started)
        if remaining <= 0.5:
            return self._degrade(text, "total timeout budget exhausted", started)

        data = self._client.generate_json(
            prompt,
            model=self.config.model,
            system=SYSTEM_PROMPT,
            # A Pi 4 CPU-only: keep the answer short and the context small.
            options={"temperature": 0.1, "num_predict": 320},
        )
        if not isinstance(data, dict):
            return self._degrade(text, "model returned non-JSON", started)

        reply_text = str(data.get("reply", "")).strip()
        tool_calls = data.get("tools") or []
        if not isinstance(tool_calls, list):
            tool_calls = []

        results: list[ToolResult] = []
        # Bounded round trips: a model cannot loop forever asking for tools.
        for _ in range(max(1, self.config.max_tool_rounds)):
            if not tool_calls:
                break
            batch = tool_calls
            tool_calls = []
            for call in batch:
                if not isinstance(call, dict):
                    continue
                name = str(call.get("name", ""))
                args = call.get("args", {})
                if name in MOTION_TOOLS:
                    res = self.tools.execute_motion(name, args)
                else:
                    res = self.tools.execute(name, args)
                results.append(res)
                if self.config.log_conversations and self._log is not None:
                    self._log.append("tool_result", res.to_dict())
                if res.ok and not res.unavailable:
                    # Feed the outcome back so the model can finalise its answer.
                    tool_calls = []

        if results and not reply_text:
            reply_text = self._summarize_results(results)
        if not reply_text:
            return self._degrade(text, "model produced no answer", started, results)

        reply_text = self._no_false_promise(text, reply_text, results, started)
        reply_text = self._ground_in_tool_data(text, reply_text, results)

        self.memory.add_agent(reply_text, tools=[r.tool for r in results])
        if self.config.log_conversations and self._log is not None:
            # Log the success path too, so the log is a complete record of what
            # the assistant said and which tools it used. Without this the log
            # only shows degraded replies, which makes a working agent look
            # broken during incident review.
            self._log.append(
                "llm_reply",
                {
                    "text": reply_text,
                    "tools": [r.tool for r in results],
                    "latency_s": round(time.monotonic() - started, 2),
                },
            )
        return AgentReply(
            text=reply_text,
            degraded=False,
            tool_results=results,
            latency_s=time.monotonic() - started,
            model=self.config.model,
        )

    def _no_false_promise(
        self,
        asked: str,
        reply_text: str,
        results: list[ToolResult],
        started: float,
    ) -> str:
        """Catch "requesting X" replies that no tool call backs up.

        The prompt tells the model to emit a tool call whenever the operator asks
        for an action, but a 3B model on a Pi will sometimes just narrate the
        intent ("Requesting navigation to waypoint w2") and return no tools at
        all. That is a false promise: the operator believes the robot is moving
        and nothing happened.

        Prompt wording is not a safety property, so this is enforced
        deterministically instead. If the operator asked for an action, the model
        promised an action, and no motion tool actually succeeded, the promise is
        stripped and the operator is told plainly that nothing was requested.
        """
        if not intent_is_action(asked) or not _promises_action(reply_text):
            return reply_text
        motion_ok = any(r.ok and not r.unavailable for r in results if r.tool in MOTION_TOOLS)
        if motion_ok:
            return reply_text

        notice = (
            "I did not request that action. The assistant said it would, but no "
            "navigation tool call was accepted, so nothing was sent to the "
            "controller. Please use the deterministic mission controls."
        )
        logger.warning("suppressed unsupported action promise: %r", reply_text[:120])
        if self.config.log_conversations and self._log is not None:
            self._log.append(
                "false_promise_suppressed",
                {"asked": asked, "claimed": reply_text, "tools": [r.tool for r in results]},
            )
        self.memory.add_agent(notice, tools=[r.tool for r in results])
        return notice

    def _ground_in_tool_data(
        self,
        asked: str,
        reply_text: str,
        results: list[ToolResult],
    ) -> str:
        """Block numbers that no tool actually reported.

        Observed on the real Pi: `get_sensor_state` returned front_left=None
        ("no echo received") and the model answered "Nearest reading is 44 cm at
        front_left". 44 appeared nowhere in any tool result - it was invented,
        and in the unsafe direction, because a missing echo reads as a clear
        path.

        The prompt says not to guess, but a 3B model will anyway, so every
        numeric literal in the reply must be traceable to tool data or the state
        snapshot. Unsourced numbers are replaced with the raw tool output. If a
        tool failed or was unavailable the answer becomes a plain statement of
        that instead of a measurement.
        """
        if not _NUMBER_RE.search(reply_text):
            return reply_text

        grounded = _numbers_in([r.data for r in results if r.ok]) | _numbers_in(
            self._state().summary()
        )
        claimed = set(_NUMBER_RE.findall(reply_text))
        invented = {
            n
            for n in claimed - grounded
            if n not in _ALLOWED_NON_MEASUREMENTS
        }
        if not invented:
            return reply_text

        logger.warning(
            "suppressed ungrounded numbers %s in reply: %r",
            sorted(invented),
            reply_text[:120],
        )
        if self.config.log_conversations and self._log is not None:
            self._log.append(
                "ungrounded_numbers_suppressed",
                {"asked": asked, "claimed": reply_text, "invented": sorted(invented)},
            )

        bad = [r for r in results if not r.ok]
        if bad:
            parts = []
            for r in bad:
                if r.unavailable:
                    parts.append(f"{r.tool} is unavailable ({r.error})")
                else:
                    parts.append(f"{r.tool} failed: {r.error}")
            notice = (
                "I could not verify that reading. "
                + "; ".join(parts)
                + ". No measurement is being reported."
            )
        else:
            notice = (
                "I could not confirm that measurement against the sensor data, "
                "so I am not reporting a number. Raw readings: "
                + self._summarize_results(results)
            )
        self.memory.add_agent(notice, tools=[r.tool for r in results])
        return notice

    def _build_prompt(self, text: str) -> str:
        view = self._state().summary()
        lines = [
            "Current robot state (JSON):",
            str(view),
            "",
            "Available tools:",
            self.tools.schema_prompt(),
        ]
        hist = self.memory.context(limit=self.config.history_turns)
        if hist:
            lines += ["", "Recent conversation:"]
            lines += [f"{h['role']}: {h['content']}" for h in hist]
        lines += ["", f"Operator says: {text}", "", "Respond with the JSON object."]
        return "\n".join(lines)

    @staticmethod
    def _summarize_results(results: list[ToolResult]) -> str:
        parts = []
        for r in results:
            if r.unavailable:
                parts.append(f"{r.tool} is unavailable ({r.error})")
            elif r.ok:
                parts.append(f"{r.tool}: {r.data}")
            else:
                parts.append(f"{r.tool} failed: {r.error}")
        return "; ".join(parts)

    def _degrade(
        self, text: str, reason: str, started: float, results: list[ToolResult] | None = None
    ) -> AgentReply:
        """Deterministic fallback: the robot stays usable with no LLM.

        The rule-based `IntentProcessor` still understands e-stop/stop/status
        phrasing, so a spoken or typed safety word keeps working even with the
        model down. That is deliberate: it is the same class of guarantee as the
        hardware e-stop - available without the LLM.
        """
        intent = self._intents.parse(text)
        if intent.action in {"estop", "stop"}:
            # NOTE: this only *reports* that a stop was requested. It does not
            # stop anything - the deterministic safety path owns stopping. The
            # agent has no motor access to do so.
            reply = (
                "I can't stop the robot myself - stopping is an operator action "
                "through the safety layer. Use the physical or console stop now."
            )
        elif intent.action == "query":
            view = self._state().summary()
            reply = (
                f"Status: {view['lifecycle_state']}, battery "
                f"{view['battery_volts']} V, gate {view['gate_state']}, "
                f"e-stop latched: {view['estop_latched']}."
            )
        elif intent.action == "mission":
            reply = (
                "The AI assistant is unavailable, so I can't start missions by "
                "voice right now. Deterministic bench and manual control still work."
            )
        else:
            reply = (
                "The AI assistant is unavailable right now. Basic operation, "
                "manual control, and safety functions are unaffected."
            )
        self.memory.add_agent(reply, degraded=True, reason=reason)
        if self.config.log_conversations and self._log is not None:
            self._log.append("degraded_reply", {"text": reply, "reason": reason})
        return AgentReply(
            text=reply,
            degraded=True,
            reason=reason,
            tool_results=results or [],
            latency_s=time.monotonic() - started,
        )


__all__ = ["AIAgent", "AgentReply", "RobotStateView", "SYSTEM_PROMPT"]
