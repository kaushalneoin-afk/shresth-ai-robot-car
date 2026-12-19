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
      -> ESP32 -> BTS7960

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

from app.ai.answer import say_gate, say_state
from app.ai.conversation import ConversationLog, ConversationMemory, redact
from app.ai.instant import instant_answer
from app.ai.intent import DEFAULT_INTENT_PROCESSOR, IntentProcessor, UserIntent
from app.ai.ollama_client import OllamaClient, OllamaClientError
from app.ai.tools import MOTION_TOOLS, ToolRegistry, ToolResult
from app.config.models import LlmConfig
from app.hardware.base import SONAR_NO_TARGET_CM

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
- Write the value of "reply" in natural spoken Hindi, in Devanagari script,
  every time. This holds when the operator writes in English: the answer still
  goes back in Hindi. Keep a product name, a waypoint name or a technical term
  in its original form only where no Hindi word would be understood.
- Respond with a single JSON object: {"reply": str, "tools": [ {name, args}, ... ]}

CRITICAL: asking the robot to DO something is not the same as describing one.
If the operator asks you to navigate, patrol, follow, return to dock, or start
or change a mission, you MUST include the matching tool call in "tools".
Never reply "requesting ..." or "I will ..." on your own - that is a false
promise to the operator. Only report an action as done or underway when the
tool result confirms it.

Examples:

Operator: "what is your battery?"
{"reply": "बैटरी 7.51 वोल्ट है।", "tools": [{"name": "get_battery", "args": {}}]}

Operator: "is anything close?"
{"reply": "सबसे नज़दीकी रीडिंग front_left में 44 सेंटीमीटर है।",
 "tools": [{"name": "get_sensor_state", "args": {}}]}

Operator: "navigate to w2"
{"reply": "w2 जा रहा हूँ।",
 "tools": [{"name": "navigate_to", "args": {"waypoint": "w2"}}]}

Operator: "start a 3 lap patrol"
{"reply": "3 लैप पेट्रोल शुरू कर रहा हूँ।",
 "tools": [{"name": "start_patrol", "args": {"laps": 3}}]}

Operator: "what can you do?"
{"reply": "मैं स्थिति, बैटरी, सेंसर और कैमरा पढ़ सकता हूँ, और नेविगेशन, "
          "पेट्रोल, फ़ॉलो और डॉक पर लौटने का अनुरोध कर सकता हूँ।", "tools": []}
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


# Questions only a camera can answer. A 3B model on a Pi 4 rarely emits the
# `analyze_scene` tool call these need, so the ask is recognised deterministically
# and the robot looks whether or not the model cooperates.
#
# The verbs are deliberately not triggers on their own: "look on the bright
# side", "watch a movie" and "what is python" are conversation, and the old
# bare-verb list sent them through a 100 s vision pass that could not answer
# them. A perception verb routes to the camera only inside a question frame
# ("what do you see", "can you look") or toward something in the frame
# ("look at this"). A look must also cover the plain spatial ask - "what is
# in front of you?" names no verb at all.
_VISUAL_QUESTION_RE = re.compile(
    r"\b(finger|fingers|thumb|thumbs|hand|holding|gesture|colour|color)\b"
    r"|\b(what|who|which|how\s+many|is\s+there|are\s+there|describe)\b[^.?]*\b"
    r"(this|that|these|those|it|picture|photo|scene|in\s+front)\b"
    r"|\bwhat\s+(this|that|it)\b"
    r"|\b(do|can|could|will|what|how)\b[^.?]{0,25}?\b(see|saw|seeing|"
    r"look|looking|watch|view)\b"
    r"|\b(look|see|watch|view)\b[^.?]*\b(this|that|these|those|it)\b"
    # An object named in the question is a look even without a perception verb:
    # "what objects are here" and "how many people are there" ask about the frame,
    # and the detector answers them in a few hundred milliseconds.
    r"|\b(what|which|how\s+many|are|is|do\s+you\s+see|can\s+you\s+see)\b[^.?]*\b(objects?|things?|items?"
    r"|people|persons?|man|woman|bottle|box|pen|knife|mobile|phone|keys?|cup|mug|chair|table|laptop)\b"
    # A tally names the thing in the plural ("how many cups"), and "count the
    # bottles" names it with no question word at all. The singular list above
    # missed both, so a count question used to leave the camera for the text
    # model - the one place a number can be invented.
    r"|\b(how\s+many|count|number\s+of)\b[^.?]*\b(objects?|things?|items?|people|"
    r"persons?|bottles?|cups?|mugs?|books?|phones?|chairs?|tables?|laptops?|"
    r"dogs?|cats?)\b"
    # "Where is the bottle?" asks for a position in the view. Narrowed to a
    # determiner after the verb so "where are we going" stays conversation.
    r"|\bwhere(?:'s| is| are| was| were)\s+(?:the|a|an|my|your|this|that)\b",
    re.I,
)

# "Find the bottle." is an order, not a question, so nothing above matches it and
# `intent_is_action` calls it an action - which on a build whose drive system is
# not ready is handed to the text model, and a 3B model answers "sure, heading
# there now" about a robot with no wheels available. The look is the honest reply
# here: either the thing is in view and the detector can say where, or it is not
# and the robot says so. Gated on the tier confirming it read the sentence as a
# seek, so "search the web for news" is not stolen from the model by a verb.
#
# Anchored at the front of the sentence on purpose. "you will find that running is
# fun" contains the same verb and is not a request for a camera, and an answer
# about the detector's vocabulary there would be a non sequitur spoken aloud.
_SEEK_ASK_RE = re.compile(
    r"^\s*(?:(?:please|kindly|now|then|and|can\s+you|could\s+you|will\s+you|"
    r"would\s+you|go\s+ahead)\s+)*"
    r"(?:find|finds|locate|locating|spot|spots|seek|seeking|search|searches|"
    r"searching|look\s+for)\b(?!\s+out\b)",
    re.I,
)

# A short open question the deterministic answerer did not claim. Measured on the
# board 2026-11-02 through the real microphone: "what is this" arrives from the
# English recogniser as "what islam", "what is yours him", "what is use him" - each
# one misses every matcher above, and each one then costs 8.5-14.5 s of `qwen2.5`
# and an answer about nothing in the room, while the ONNX tiers that can see the
# object on the bench reply in 1.6-1.9 s. A robot with an eye that is asked a short
# question it cannot classify should look before it theorises.
#
# Only `what`/`which`/`where` are triggers. `who`, `why` and `when` ask about
# people, causes and times, which no frame can settle, so those keep the text model.
# Capped at four words, because a longer sentence carries the subject the model
# needs.
_BARE_ASK_RE = re.compile(
    r"^\s*(?:what|which|where)(?:'s| is| was)?\b(?:\s+\S+){0,3}\s*[?.!]*\s*$",
    re.I,
)
# The veto: any word the deterministic answerer already owns keeps the question off
# the camera, so "what is your name" stays conversation even if it reaches here.
_BARE_ASK_TOPICS = frozenset((
    "name", "battery", "charge", "charged", "power", "voltage", "sensor",
    "sensors", "sonar", "obstacle", "distance", "clearance", "status", "health",
    "report", "diagnostic", "diagnostics", "time", "date", "day", "today",
    "weather", "patrol", "mission", "sweep", "abilities", "capabilities",
    "help", "camera", "picture", "photo",
))


def _is_bare_ask(text: str) -> bool:
    """True for a short what/which/where question that owns no known topic word."""
    if not _BARE_ASK_RE.match(text):
        return False
    return not any(word in _BARE_ASK_TOPICS
                   for word in re.findall(r"[a-z]+", text.lower()))


# A tier refuses a question it cannot measure, so trying one costs nothing when
# `resolve_tier` finds no claim. The scene composition is the opposite: it always
# has something to say about the bench. Left ungated it answered "what is llm",
# "what is gsm" and "what is ml" with a list of what the camera saw (reported by
# the operator 2026-11-03, measured in the routing 2026-11-02) - the exact failure
# this routing was written to remove. So a composition is only ever asked a
# question that points at the scene: every word in it must be a demonstrative, a
# stop word, or one of the board's measured mis-hearings of "what is this".
_SCENE_POINTING_WORDS = frozenset((
    "what", "whats", "which", "where", "is", "are", "was", "the", "a", "an",
    "this", "that", "these", "those", "it", "one", "thing", "things", "stuff",
    "scene", "view", "here", "there", "around", "front", "see", "seeing", "look",
    "looks", "you", "do", "does", "your", "my", "me", "in", "on", "of", "to",
    # Measured transcripts of "what is this" from the shipped English model. They
    # name nothing, so they are a pointed ask wearing the wrong words.
    "islam", "yours", "him", "use",
))


def _points_at_scene(text: str) -> bool:
    """True when nothing in the question names a subject a frame cannot hold."""
    words = re.findall(r"[a-z']+", text.lower())
    return bool(words) and all(word in _SCENE_POINTING_WORDS for word in words)


# The prompt a plain question gets answered from. `SYSTEM_PROMPT` above is 550
# tokens on its own and the tool schema adds another ~450, and prefill - not
# decode - is what a Pi 4B pays for: measured on the board with moondream, a
# 1292-token prompt needed 65-112 s before the first token, so the tool-shaped
# turn can never answer inside any budget an operator would wait through, and it
# made every spoken question fall back to "the AI assistant is unavailable".
#
# This block is byte-stable so Ollama's prefix cache does the work after the
# first turn: the same measurement showed a 593-token prompt prefilling in 0.5 s
# once cached versus 112 s cold, and a warm chat turn answering in 4.5 s total.
# History is deliberately absent - moondream is a base model, and a transcript
# in front of the question made it complete the dialogue instead of answering it.
_CHAT_SYSTEM = (
    "You are SHRESTH AI, a small robot on wheels. Answer the operator in one "
    "short spoken sentence of plain words, written in natural Hindi using the "
    "Devanagari script, even when the operator writes in English. Never state a "
    "figure about this robot's own battery, sensors or status, and never promise "
    "movement - its drive system is not ready."
)
# Two measurements decided this wording on the board, both through the production
# chat path with `llama3.2:1b`:
#   2026-10-14, 2026-10-13 - the earlier version said "Say that you do not know
#     rather than guessing", which was the right instruction for moondream (a base
#     completion model that answered "who wrote the play Hamlet?" with "A) Yes")
#     and a licence to refuse for an instruction model: asked three world
#     questions it knew, it answered "I don't know." to all three with the clause
#     and got all three right (Hamlet, Python, why the sky is blue) without it.
#   A prompt with no system block at all also answered, but rambled for the whole
#     budget and took 26 s instead of 7-15 s, so the one-sentence instruction is
#     kept.
# What the model says about the outside world is therefore no longer policed by
# prose. The claims that an operator could act on are still policed by code: a
# number about this robot's own state that the state never reported degrades the
# turn (`_TELEMETRY_CLAIM_RE` in `_ask_llm_chat`), and so does a sentence that
# promises movement (`_chat_promises_motion`).

# The two kinds of ask that can justify a tool round trip, and so still pay for
# the full prompt. Whether either of them actually does is decided by
# `AIAgent._needs_tool_round_trip`, because "paying" on this board is 65-142 s of
# prefill. Camera questions were already answered by `_answer_by_looking` and
# status asks by the deterministic planner before the turn reaches here.
_SEARCH_WORTHY_RE = re.compile(
    r"\b(search|look up|find online|on the internet|weather|news|score)\b",
    re.I,
)
_MOTION_WORTHY_RE = re.compile(
    r"\b(patrol|navigate|waypoint|return to dock|start the mission)\b",
    re.I,
)


_NEGATION_RE = re.compile(
    r"\b(not|never|no\b|cannot|can't|won't|unable|refus\w*|still)\b", re.I)

_NUMBER_RE = re.compile(r"\d+(?:\.\d+)?")

# A sentence that claims a quantity of this robot's own. Only these are checked
# against the real state, because only these have a source the board can consult
# - and a wrong one is what an operator would act on.
_TELEMETRY_CLAIM_RE = re.compile(
    r"\b(batter\w*|volts?|charge|amps?|watts?|sensor\w*|sonar|ultrasonic|"
    r"obstacle\w*|distance|speed|velocity|uptime|duty|rpm|signal|wifi|network)\b",
    re.I,
)

# Values the robot legitimately quotes that are not sensor readings, so the
# grounding check does not flag them as invented measurements.
_ALLOWED_NON_MEASUREMENTS = {"1", "2", "3", "4"}

# Sentence splitting for the streamed chat answer. The marker strip mirrors
# `_spoken_answer`: a base model answering in completion style opens with
# "Answer:" or similar, and that prefix must never be spoken.
_ANSWER_MARKER_RE = re.compile(
    r"^(answer|agent|assistant|operator|shresth(?:\s+ai)?)\s*[:=-]\s*", re.I)
# A sentence ends at punctuation only when whitespace or the end follows, so
# "8.4 volts" is not a sentence boundary.
_SENTENCE_END_RE = re.compile(r"[.!?](?=\s|$)")
_STREAM_MAX_SENTENCES = 2
_STREAM_MAX_CHARS = 200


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
    # A newer question arrived and this turn was abandoned on purpose. It is
    # not a failure and must not be spoken: the operator is already being
    # answered by the turn that replaced it.
    cancelled: bool = False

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
    # Defaults to True: an unlabelled snapshot must read as simulated, never as
    # verified hardware.
    simulated: bool = True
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
                "simulated": self.simulated,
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

    def detector_facts(self) -> dict[str, Any]:
        """Fast-tier detector facts, or the reason there are none.

        Reading this must never load a model: the status prober calls it every
        few seconds and an ONNX session built on that cadence would be a leak.
        """
        probe = getattr(self._vision, "detector_status", None)
        if probe is None:
            return {"enabled": False, "configured": False, "loaded": False,
                    "warmed": False,
                    "error": ("" if self._vision is None
                              else "this build has no fast vision tiers")}
        return dict(probe())

    def warm_up_detector(self) -> dict[str, Any]:
        """Move the one-time detector cost off the first spoken question."""
        probe = getattr(self._vision, "warm_up_detector", None)
        if probe is None:
            return self.detector_facts()
        return dict(probe())

    def status(self) -> dict[str, Any]:
        return {
            "enabled": self.config.enabled,
            "available": self.available,
            "model": self.config.model,
            "vision_enabled": self.config.vision_enabled,
            "detector": self.detector_facts(),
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
            # Both halves of the sonar's silence mean different things and the
            # model must not merge them: an open face is safe to drive towards,
            # a face that has never answered is not.
            "note": (f"null means this face has never echoed - unknown, refuse it; "
                     f"{SONAR_NO_TARGET_CM:.0f} means the beam found no target "
                     "within its range - the way is clear"),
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
        question = str(args.get("question") or "What do you see in front of the robot?")
        if not self.config.vision_enabled:
            # The model is off, not the eyes. The tiers can still answer, and the
            # answer is labelled as a list of recognitions rather than a
            # description.
            composed = self._compose_scene(question)
            if composed is not None:
                return dict(composed)
            raise LookupError(
                "the vision model is switched off (llm.vision_enabled is false) and "
                "the deterministic fast tiers cannot look; nothing can answer here"
            )
        if self._vision is None:
            raise LookupError(
                "no vision analyzer attached (needs a camera and the vision pipeline)"
            )
        result = self._vision.describe(
            question, max_tokens=self.config.vision_max_tokens)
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

    def warm_up(self) -> bool:
        """Put the text model in RAM before anybody is waiting on an answer.

        Measured on the board 2026-10-13: the same question cost 89.9 s cold and
        0.62 s warm, and `chat_timeout_s` is 75 s - so the first spoken question
        after a boot or an idle spell is guaranteed to time out and degrade. One
        token of a throwaway prompt is the cheapest way to make Ollama load the
        model, and it is loaded with the configured residency budget so it stays.

        Returns whether the model answered; a False is not a fault, it only means
        the next turn will pay the load itself.
        """
        if not self.available and not self.probe():
            return False
        try:
            self._client.generate(
                "hi",
                model=self.config.model,
                options={"num_predict": 1, "num_ctx": int(self.config.num_ctx)},
                timeout_s=self.config.warm_up_timeout_s,
                keep_alive=self.config.keep_alive,
            )
        except OllamaClientError as exc:
            logger.warning("model warm-up failed for %s: %s", self.config.model, exc)
            return False
        logger.info("model %s loaded (warm-up)", self.config.model)
        return True

    def _release_text_model(self) -> None:
        """Hand the text model's RAM back before a look.

        Two 1.3-1.5 GB models do not fit in this board's 3.8 GB, so exactly one
        can be resident. Measured on the board 2026-10-14: a look asked while
        llama3.2:1b was resident did not finish in 360 s - twice, with
        MemAvailable pinned near 1.14 GB the whole time - while the same request
        shape answered in 34-49 s on 2026-10-13 when moondream was the only model
        loaded. Releasing the text model is the difference between a look that
        answers and one that times out. The cost is that the next spoken question
        pays the reload, and `_rearm_text_model` starts paying it immediately.
        """
        loaded = self._client.loaded_models()
        if not any(name.startswith(self.config.model) for name in loaded):
            # Nothing to release. Asking would load it just to unload it.
            return
        try:
            self._client.generate(
                "hi",
                model=self.config.model,
                options={"num_predict": 1, "num_ctx": int(self.config.num_ctx)},
                timeout_s=self.config.chat_timeout_s,
                keep_alive="0",
            )
            logger.info("released %s for the duration of a look", self.config.model)
        except (OllamaClientError, OSError) as exc:
            # A failed release is not a reason to refuse the look: the vision
            # request simply shares the RAM as it always did.
            logger.warning("could not release %s before a look: %s",
                           self.config.model, exc)

    def _rearm_text_model(self) -> None:
        """Start loading the text model back the moment a look is over.

        Runs on the AI worker thread, which is never the control loop. Doing it
        here rather than at the next question means the operator's next ask meets
        a model that is already part-way up instead of starting the load then.
        """
        if not self.config.enabled:
            return
        self.warm_up()

    def ask(self, text: str,
            on_sentence: Callable[[str], None] | None = None,
            should_stop: Callable[[], bool] | None = None) -> AgentReply:
        """Answer `text`. Never raises; degrades to the rule-based path.

        `on_sentence`, when given, receives each finished sentence of a chat
        answer as it streams, before the turn is over - the voice path speaks it
        while the rest is still decoding. Sentences are gated by the same
        checks as a finished answer, so a streamed sentence is as safe as a
        spoken-whole one; the tool round trip is not streamed because its
        answer is a JSON envelope, not prose.

        `should_stop`, when given, is polled between sentences and between the
        model's own chunks. The voice path passes one so a question asked while
        this turn is still thinking replaces it instead of queueing behind it.
        A stopped turn returns `cancelled=True` and is never spoken.
        """
        started = time.monotonic()
        if should_stop is not None and should_stop():
            return self._cancelled_reply(started)
        self.memory.add_user(text)
        if self.config.log_conversations and self._log is not None:
            self._log.append("user_message", {"text": text})

        # Computed, not modelled: this runs before `enabled` is consulted because
        # it needs no model at all, so "2 + 2" answers in microseconds even while
        # Ollama is loading, degraded, or switched off for the drive-system
        # freeze. Answers here are exact by construction - anything this module
        # cannot fully resolve returns None and falls through to the LLM.
        instant = instant_answer(text)
        if instant is not None:
            logger.info("route=deterministic model=none ask=%r", text[:60])
            return self._instant_reply(instant, started)

        if not self.config.enabled:
            return self._degrade(text, "llm disabled in config", started)

        if _VISUAL_QUESTION_RE.search(text) and not intent_is_action(text):
            looked = self._answer_by_looking(text, started)
            if looked is not None:
                return looked

        if _SEEK_ASK_RE.search(text):
            # A seek is answered by looking, but only when the tier itself read the
            # sentence that way: it owns the vocabulary and the noun test, so a
            # "search the web for news" falls through to the model instead of being
            # answered about the detector's class list. Unlike a visual *question*,
            # a sentence the tier declines still has to reach the text model - this
            # one may be a request for a mission, and refusing to plan is the
            # caller's decision, not this branch's.
            fast = self._look_fast(text)
            if fast is not None and str(fast.get("tier") or "") == "seek":
                return self._fast_reply(text, fast, started)

        if _SEARCH_WORTHY_RE.search(text) and self._search is None:
            # Live data has no source on this robot, so the honest answer is the
            # one the deterministic planner also gives: say it cannot look it up.
            # Measured on the board 2026-10-13: with the search endpoint disabled,
            # the short prompt answered "what will the weather be tomorrow" with
            # "Sunny" in 2.2 s - a confident invention about a world the robot has
            # no sensor for. Speed is not the win here; refusing to invent is.
            return self._no_search(text, started)

        if _is_bare_ask(text) and not intent_is_action(text):
            # Look before theorising, but only when the look can be had for less
            # than a second and a half: the tier is tried first, then a single
            # composed scene read. A tier that has no claim costs nothing, so it is
            # asked of every short ask; the composition answers whatever it is
            # asked, so it only answers a question that points at the bench. If
            # neither can answer, the question falls through to the text model
            # unchanged, because an unanswered "what is python" is better answered
            # wrong slowly than answered about the bench.
            fast = self._look_fast(text)
            if fast is None and _points_at_scene(text):
                fast = self._compose_scene(text)
            if fast is not None:
                return self._fast_reply(text, fast, started)

        self._busy = True
        try:
            if should_stop is not None and should_stop():
                return self._cancelled_reply(started)
            # Tell the operator the model is thinking before the slow LLM turn,
            # so silence is never read as a broken robot.
            if on_sentence is not None:
                on_sentence("मैं सोच रहा हूँ।")
            if self.config.chat_mode and not self._needs_tool_round_trip(text):
                reply = self._ask_llm_chat(text, started, on_sentence=on_sentence,
                                           should_stop=should_stop)
            else:
                reply = self._ask_llm(text, started)
            if should_stop is not None and should_stop():
                return self._cancelled_reply(started)
            logger.info("route=text model=%s degraded=%s latency_s=%.2f",
                        self.config.model, reply.degraded,
                        time.monotonic() - started)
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

    def scene_snapshot(self) -> dict | None:
        """The last structured look, for mission and status readers. Sees nothing.

        A patrol is answered from what has already been computed, never from a
        fresh inference: 640px detection is ~767 ms on this board and the same
        milliseconds are what make a spoken status feel laggy (AGENTS.md rule 1
        keeps anything model-shaped out of the motor chain entirely). `None` means
        nobody has asked the robot to look yet, which is read as no visual context
        and never as a clear route.
        """
        reader = getattr(self._vision, "scene_snapshot", None)
        if reader is None:
            return None
        try:
            return reader()
        except Exception as exc:  # noqa: BLE001 - a status read is never a crash
            logger.warning("scene snapshot read failed: %s", exc)
            return None

    def _look_fast(self, asked: str) -> dict | None:
        """Try the deterministic vision tiers; None means the VLM must answer.

        A tier that is not available (no detector configured, no frame at all)
        falls through, because the VLM path is still the working implementation
        and stays reachable until the fast tiers pass the bench tests. A tier that
        IS available but refuses - "I cannot see a hand" - is a finished answer:
        paying five minutes of Moondream for it would be slower, not more true.
        """
        describe_fast = getattr(self._vision, "describe_fast", None)
        if describe_fast is None:
            return None
        try:
            result = describe_fast(asked)
        except Exception as exc:  # noqa: BLE001 - a tier fault must not eat the turn
            logger.warning("fast vision tier raised %s; using the vision model",
                           type(exc).__name__)
            return None
        if not isinstance(result, dict) or not result.get("available"):
            if isinstance(result, dict):
                logger.info("route=vision tier=%s unavailable (%s)",
                            result.get("tier"), result.get("reason"))
            return None
        return result

    def _compose_scene(self, asked: str) -> dict | None:
        """Ask every bounded tier about one frame, for an open-ended look.

        None means the composition could not look at all, which is reported as a
        failed look rather than answered by a model that cannot see.
        """
        describe_scene = getattr(self._vision, "describe_scene", None)
        if describe_scene is None:
            return None
        try:
            result = describe_scene(asked)
        except Exception as exc:  # noqa: BLE001 - a tier fault must not eat the turn
            logger.warning("scene composition raised %s; reporting no view",
                           type(exc).__name__)
            return None
        if not isinstance(result, dict) or not result.get("available"):
            return None
        return result

    def _fast_reply(self, asked: str, fast: dict, started: float) -> AgentReply:
        """Speak what a deterministic tier concluded, with its evidence attached."""
        answer = str(fast.get("answer") or "").strip()
        if not answer:
            return self._no_view(str(fast.get("reason") or "the fast tier said nothing"),
                                 started)
        if fast.get("simulated"):
            answer = f"{answer}. That came from a simulated frame, not a real view."
        confident = bool(fast.get("confident", True))
        tool = ToolResult(tool="analyze_scene", ok=True, data=fast)
        detail = fast.get("detail") or {}
        # The eye is named because "I cannot see a hand" is only checkable when the
        # log says which camera was asked: measured live 2026-11-23, a finger
        # question refused from the bench eye while the hand was up by the face.
        logger.info("route=fast-vision tier=%s eye=%s confident=%s ms=%s ask=%r"
                    " said=%r evidence=%s/%s bar=%s why=%s",
                    fast.get("tier"), fast.get("role") or "-", confident,
                    fast.get("elapsed_ms"), asked[:60],
                    answer[:70], detail.get("label") or "-", detail.get("score") or "-",
                    detail.get("bar") or "-", detail.get("reason") or "-")
        self.memory.add_agent(answer, degraded=not confident,
                              tools=[tool.tool])
        if self.config.log_conversations and self._log is not None:
            self._log.append("fast_vision_reply", {
                "text": answer, "tier": fast.get("tier"),
                "confident": confident, "elapsed_ms": fast.get("elapsed_ms")})
        return AgentReply(
            text=answer,
            degraded=not confident,
            reason="" if confident else f"{fast.get('tier')} tier was not confident",
            tool_results=[tool],
            latency_s=time.monotonic() - started,
            model=f"fast-vision:{fast.get('tier')}",
        )

    def _answer_by_looking(self, asked: str, started: float) -> AgentReply | None:
        """Answer a visual question by looking, without consulting the text model.

        `analyze_scene` is the right tool for "what is this" or "how many
        fingers", but a 3B model on a Pi 4 usually replies with prose and no tool
        call, so such a question never reached a camera. This path recognises the
        ask deterministically, grabs a frame, and speaks what the vision model
        actually reported.

        Returns None only when there is nothing wired to look with, so the turn
        still falls through to the text model. A failed look is spoken as a failed
        look: the robot never describes a frame it did not receive.
        """
        if self._vision is None:
            return None
        fast = self._look_fast(asked)
        if fast is not None:
            return self._fast_reply(asked, fast, started)
        if not self.config.vision_enabled:
            # The bounded tiers could not answer. Before giving up, ask them all
            # at once: an open "what do you see?" is answerable as a labelled list
            # of recognitions, which is honest as long as it says that is what it
            # is. If even that cannot look, the turn ends here - the text model
            # has no camera: measured on this Pi 2026-10-16 it replied "I am in
            # front of you." to "what objects are in front of me?" and "the object
            # in front of you is white" with the frame never read. Falling through
            # to it invented a description.
            composed = self._compose_scene(asked)
            if composed is not None:
                return self._fast_reply(asked, composed, started)
            return self._no_view(
                "मेरे तेज़ विज़न टियर जवाब नहीं दे पाए और इस बिल्ड में विज़न "
                "मॉडल बंद है", started)
        logger.info("route=vision model=%s ask=%r",
                    self.config.vision_model or self.config.model, asked[:60])
        self._busy = True
        self._release_text_model()
        try:
            result = dict(self._vision.describe(
                asked, max_tokens=self.config.vision_max_tokens))
        except LookupError as exc:
            return self._no_view(str(exc), started)
        except Exception as exc:  # noqa: BLE001 - a vision fault must not stop the turn
            logger.exception("vision lookup failed")
            return self._no_view(f"विज़न पास फेल हुआ ({type(exc).__name__})", started)
        finally:
            self._busy = False
            self._rearm_text_model()

        answer = str(result.get("answer") or "").strip()
        if not answer:
            return self._no_view("the vision model returned no description", started)
        if result.get("simulated"):
            answer = f"{answer}. That came from a simulated frame, not a real view."
        tool = ToolResult(tool="analyze_scene", ok=True, data=result)
        results = [tool]
        reply_text = self._ground_in_tool_data(asked, answer, results)
        self.memory.add_agent(reply_text, tools=[tool.tool])
        if self.config.log_conversations and self._log is not None:
            # The frame itself is never logged - only this sentence about it.
            self._log.append(
                "vision_reply",
                {"text": reply_text, "camera": result.get("camera"),
                 "simulated": bool(result.get("simulated")),
                 "latency_s": round(time.monotonic() - started, 2)},
            )
        return AgentReply(
            text=reply_text,
            degraded=False,
            tool_results=results,
            latency_s=time.monotonic() - started,
            model=self.config.vision_model or self.config.model,
            simulated=bool(result.get("simulated")),
        )

    def _no_view(self, reason: str, started: float) -> AgentReply:
        """Report a failed look with the camera's own reason, and no invention."""
        notice = f"मैं देखने की कोशिश किया, लेकिन देख नहीं पाया: {reason}."
        self.memory.add_agent(notice, degraded=True, reason=reason)
        if self.config.log_conversations and self._log is not None:
            self._log.append("vision_failure", {"reason": reason})
        return AgentReply(
            text=notice,
            degraded=True,
            reason=reason,
            tool_results=[ToolResult(tool="analyze_scene", ok=False,
                                     error=reason, unavailable=True)],
            latency_s=time.monotonic() - started,
        )

    def _instant_reply(self, answer: str, started: float) -> AgentReply:
        """Record an answer that was computed rather than generated."""
        self.memory.add_agent(answer)
        if self.config.log_conversations and self._log is not None:
            self._log.append("instant_reply", {
                "text": answer,
                "latency_s": round(time.monotonic() - started, 3)})
        return AgentReply(
            text=answer,
            degraded=False,
            tool_results=[],
            latency_s=time.monotonic() - started,
            model="deterministic",
        )

    def _no_search(self, asked: str, started: float) -> AgentReply:
        """Say the robot cannot look that up, instead of inventing an answer.

        `llm.web_search_enabled` is off on this build and the box has no feed for
        weather, news or scores, so there is nothing to answer from. Measured on
        the board 2026-10-13, moondream replied to "what will the weather be
        tomorrow" with "Sunny" - the same failure as `_no_view` describes for the
        camera, and the same rule applies: a question the robot has no sensor for
        gets a refusal, never a guess.
        """
        reason = "इस रोबोट पर वेब सर्च एंडपॉइंट कॉन्फ़िगर नहीं है"
        notice = ("मेरे पास वह खोजने का कोई तरीका नहीं - इस रोबोट में वेब सर्च "
                  "नहीं है, इसलिए मैं मौसम, खबर या स्कोर नहीं देख सकता। मुझसे मेरी "
                  "बैटरी, सेंसर, कैमरा या स्थिति के बारे में पूछिए।")
        self.memory.add_agent(notice, degraded=True, reason=reason)
        if self.config.log_conversations and self._log is not None:
            self._log.append("search_failure", {"reason": reason, "text": asked})
        return AgentReply(
            text=notice,
            degraded=True,
            reason=reason,
            tool_results=[ToolResult(tool="search_web", ok=False,
                                     error=reason, unavailable=True)],
            latency_s=time.monotonic() - started,
        )

    def _needs_tool_round_trip(self, text: str) -> bool:
        """True only when a tool call could actually change the answer.

        Routing here costs the 1292-token tool prompt - 65-142 s of prefill
        measured on this board 2026-10-13 - so it has to buy something. Two things
        can: a web search, which needs `llm.web_search_enabled` (default off, and
        without it `search_web` only raises "no web search endpoint configured"),
        and motion, which needs an armed gate. While the operator has declared the
        drive system not ready the gate is DISARMED and the runtime refuses the
        mission before the agent is ever consulted, so sending a patrol request to
        the tool prompt spends two minutes of prefill to arrive at a refusal the
        deterministic planner gives in milliseconds.
        """
        if _SEARCH_WORTHY_RE.search(text):
            return self._search is not None
        if _MOTION_WORTHY_RE.search(text):
            return (self._request_mission is not None
                    and self._state().gate_state == "armed")
        return False

    def _ask_llm_chat(self, text: str, started: float,
                      on_sentence: Callable[[str], None] | None = None,
                      should_stop: Callable[[], bool] | None = None) -> AgentReply:
        """Answer a plain question from a prompt this board can actually prefill.

        No tools, no state dump, no history - the whole point is a short, stable
        prefix. Measured on the Pi with moondream: this shape answered in 4.5 s
        warm, while the tool-shaped 1292-token prompt needed 65-112 s of prefill
        and never finished inside a wait an operator would accept.

        The model is given no sensor numbers, so a number it claims about this
        robot is unverifiable by construction: those turns go back to the
        deterministic path, which answers from the real state instead of
        repeating a guess.
        """
        if not self.available and not self.probe():
            return self._degrade(text, "ollama unreachable", started)

        if on_sentence is not None and self.config.stream_chat:
            streamed = self._ask_llm_chat_stream(text, started, on_sentence,
                                                 should_stop=should_stop)
            if streamed is not None:
                return streamed
            # Nothing speakable came out of the stream; fall through to the
            # whole-answer path, which reports the failure properly.
        if should_stop is not None and should_stop():
            return self._cancelled_reply(started)

        answer = self._client.generate(
            # The question only, never a hand-written "Answer:" wrapper. Measured
            # on the board 2026-10-13 with moondream, whose Ollama template
            #   {{ if .Prompt }} Question: {{ .Prompt }}\n\n{{ end }} Answer: {{ .Response }}\n
            # already writes that marker: a prompt ending in "Answer:" made the
            # first sampled token the stop token (eval_count 1, empty response)
            # for every question. The bare question is also what an instruction
            # model needs - its own chat template does the wrapping.
            text,
            model=self.config.model,
            system=_CHAT_SYSTEM,
            options={"temperature": 0.0,
                     "num_predict": int(self.config.chat_max_tokens),
                     "num_ctx": int(self.config.num_ctx)},
            timeout_s=self.config.chat_timeout_s,
            keep_alive=self.config.keep_alive,
        )
        spoken = self._spoken_answer(str(answer or ""))
        if not spoken:
            return self._degrade(text, "chat model returned no answer", started)

        # Only a number claimed about this robot can be checked against this
        # robot's state, and only such a number was ever the fabrication risk:
        # the board has no feed for the outside world. Measured on the board
        # 2026-10-14, the version of this guard that inspected every number
        # degraded correct world facts along with invented telemetry, so the
        # check is scoped to sentences that claim a robot quantity.
        invented = set()
        if _TELEMETRY_CLAIM_RE.search(spoken):
            invented = {
                n for n in _NUMBER_RE.findall(spoken)
                if n not in _numbers_in(self._state().summary())
                and n not in _ALLOWED_NON_MEASUREMENTS
            }
        if invented:
            logger.warning(
                "chat answer volunteered unsourced numbers %s: %r",
                sorted(invented), spoken[:120])
            return self._degrade(
                text, "chat answer contained an unsourced number", started)
        if self._chat_promises_motion(spoken):
            # A sentence that claims the robot will move is not a style problem:
            # the drive system is not ready and the operator would act on it.
            return self._degrade(text, "chat answer promised an action", started)

        self.memory.add_agent(spoken)
        if self.config.log_conversations and self._log is not None:
            self._log.append("chat_reply", {
                "text": spoken,
                "latency_s": round(time.monotonic() - started, 2)})
        return AgentReply(
            text=spoken,
            degraded=False,
            tool_results=[],
            latency_s=time.monotonic() - started,
            model=self.config.model,
            simulated=False,
        )

    def _ask_llm_chat_stream(self, text: str, started: float,
                             on_sentence: Callable[[str], None],
                             should_stop: Callable[[], bool] | None = None,
                             ) -> AgentReply | None:
        """Stream a chat answer, handing over each finished safe sentence.

        Measured on this board 2026-10-15: warm TTFT is 0.3-0.7 s but decode
        runs at only ~4 tok/s, so waiting for the whole answer costs 3-10 s
        where its first spoken sentence is ready about three times sooner.
        Every sentence passes the same two gates the finished answer passes -
        no unsourced numbers about this robot, no promised motion - before the
        caller may speak it. A sentence that fails its gate is dropped and the
        rest of the generation abandoned; sentences already spoken passed their
        own gates, so the reply becomes exactly what was said. Returns None
        when nothing speakable came out, so the whole-answer path can report
        the failure properly. An error after at least one spoken sentence is
        treated as the end of the answer, never as a take-back.
        """
        spoken: list[str] = []
        buffer = ""
        chars = 0
        give_up = False
        gen = self._client.generate_stream(
            text,
            model=self.config.model,
            system=_CHAT_SYSTEM,
            options={"temperature": 0.0,
                     "num_predict": int(self.config.chat_max_tokens),
                     "num_ctx": int(self.config.num_ctx)},
            timeout_s=self.config.chat_timeout_s,
            keep_alive=self.config.keep_alive,
        )
        try:
            for fragment in gen:
                # A question asked mid-answer replaces this one. Break out now
                # rather than decode the rest: the newest question is the only
                # one the operator is still waiting for.
                if should_stop is not None and should_stop():
                    return self._cancelled_reply(started)
                buffer += fragment
                while len(spoken) < _STREAM_MAX_SENTENCES and chars < _STREAM_MAX_CHARS:
                    match = _SENTENCE_END_RE.search(buffer)
                    if match is None:
                        break
                    sentence = buffer[:match.end()].strip()
                    buffer = buffer[match.end():].lstrip()
                    if not spoken:
                        sentence = _ANSWER_MARKER_RE.sub("", sentence).strip()
                    if not sentence:
                        continue
                    if not self._sentence_gate_ok(sentence):
                        give_up = True
                        break
                    sentence = sentence[:_STREAM_MAX_CHARS - chars]
                    spoken.append(sentence)
                    chars += len(sentence)
                    on_sentence(sentence)
                if give_up or chars >= _STREAM_MAX_CHARS \
                        or len(spoken) >= _STREAM_MAX_SENTENCES:
                    break
            # Generation ended with no sentence terminator: speak what arrived,
            # exactly as `_spoken_answer` would have.
            if not give_up and len(spoken) < _STREAM_MAX_SENTENCES and chars < _STREAM_MAX_CHARS:
                tail = buffer.strip()
                if not spoken:
                    tail = _ANSWER_MARKER_RE.sub("", tail).strip()
                if tail and self._sentence_gate_ok(tail):
                    tail = tail[:_STREAM_MAX_CHARS - chars]
                    spoken.append(tail)
                    on_sentence(tail)
        except OllamaClientError as exc:
            if not spoken:
                raise
            logger.warning("stream ended early after %d sentence(s): %s",
                           len(spoken), exc)
        finally:
            gen.close()

        if not spoken:
            return None
        answer = " ".join(spoken)
        if give_up:
            logger.warning("dropped a streamed sentence that failed its gate")
        self.memory.add_agent(answer)
        if self.config.log_conversations and self._log is not None:
            self._log.append("chat_reply", {
                "text": answer, "streamed": True,
                "latency_s": round(time.monotonic() - started, 2)})
        return AgentReply(
            text=answer,
            degraded=False,
            tool_results=[],
            latency_s=time.monotonic() - started,
            model=self.config.model,
            simulated=False,
        )

    def _sentence_gate_ok(self, sentence: str) -> bool:
        """One not-yet-spoken sentence checked with the whole-answer gates."""
        if _TELEMETRY_CLAIM_RE.search(sentence):
            invented = {
                n for n in _NUMBER_RE.findall(sentence)
                if n not in _numbers_in(self._state().summary())
                and n not in _ALLOWED_NON_MEASUREMENTS
            }
            if invented:
                logger.warning("streamed sentence claimed unsourced numbers %s: %r",
                               sorted(invented), sentence[:120])
                return False
        if self._chat_promises_motion(sentence):
            logger.warning("streamed sentence promised motion: %r", sentence[:120])
            return False
        return True

    @staticmethod
    def _chat_promises_motion(sentence: str) -> bool:
        """True for a claim that the robot is about to move; a denial is not one.

        `_promises_action` only looks for the verb, so it also matches "I am not
        moving right now" - which is the truthful answer to the most likely
        question at this demo, and refusing it would throw away the reply.
        """
        if not _PROMISE_RE.search(sentence):
            return False
        return not _NEGATION_RE.search(sentence)

    @staticmethod
    def _spoken_answer(raw: str) -> str:
        """One speakable line out of a base model's continuation.

        moondream is not an instruction model: measured on the Pi it sometimes
        answers as `Agent: ...`, keeps talking past the first sentence, or
        starts with a newline. Cutting here is cheaper than trusting a model that
        was not asked to stop.

        Two sentences is the cap because the generation is already capped at
        `chat_max_tokens`: on the board the joke turn produced "Why did the robot
        go to the doctor? Because it was feeling a little under the weather." and
        cutting at the first sentence made the robot ask a question out loud and
        never answer it. Speech length is the only thing that changes - the model
        had produced both by then, so there is no extra decode to wait for.
        """
        text = raw.strip()
        for line in text.splitlines():
            candidate = line.strip()
            candidate = re.sub(r"^(answer|agent|assistant|operator|shresth(?:\s+ai)?)\s*[:=-]\s*",
                               "", candidate, flags=re.I).strip()
            if not candidate:
                continue
            kept = re.split(r"(?<=[.!?])\s", candidate)[:2]
            return " ".join(kept).strip()[:200]
        return ""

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
            # A Pi 4 CPU-only: keep the answer short and the context small - both
            # are RAM and latency, not style choices.
            options={"temperature": 0.1,
                     "num_predict": int(self.config.reply_max_tokens),
                     "num_ctx": int(self.config.num_ctx)},
            keep_alive=self.config.keep_alive,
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
            "मैंने वह एक्शन भेजा ही नहीं। असिस्टेंट ने करने का वादा किया, लेकिन "
            "कोई नेविगेशन टूल कॉल स्वीकार नहीं हुआ, इसलिए कंट्रोलर तक कुछ नहीं "
            "पहुँचा। कृपया डिटर्मिनिस्टिक मिशन कंट्रोल इस्तेमाल कीजिए।"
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
                    parts.append(f"{r.tool} उपलब्ध नहीं है ({r.error})")
                else:
                    parts.append(f"{r.tool} फेल हुआ: {r.error}")
            notice = (
                "मैं वह रीडिंग जाँच नहीं पाया। "
                + "; ".join(parts)
                + "। कोई मापन रिपोर्ट नहीं किया जा रहा।"
            )
        else:
            notice = (
                "सेंसर डेटा से मिलाकर मैं वह मापन पुष्टि नहीं कर पाया, इसलिए "
                "कोई संख्या नहीं बता रहा। कच्ची रीडिंग: "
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
                parts.append(f"{r.tool} उपलब्ध नहीं है ({r.error})")
            elif r.ok:
                parts.append(f"{r.tool}: {r.data}")
            else:
                parts.append(f"{r.tool} फेल हुआ: {r.error}")
        return "; ".join(parts)

    def _cancelled_reply(self, started: float) -> AgentReply:
        """The turn was replaced by a newer question; say nothing about it.

        Not degraded and not an error: the caller must neither speak this nor
        ask the operator to repeat, because the replacing turn owns the turn.
        """
        return AgentReply(
            text="",
            degraded=False,
            reason="superseded",
            latency_s=time.monotonic() - started,
            model=self.config.model,
            cancelled=True,
        )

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
                "मैं खुद रोबोट को रोक नहीं सकता - रोकना एक ऑपरेटर एक्शन है जो "
                "सेफ्टी लेयर से होता है। अभी फिजिकल या कंसोल स्टॉप दबाइए।"
            )
        elif intent.action == "query":
            view = self._state().summary()
            reply = (
                f"स्थिति: {say_state(view['lifecycle_state'])}, "
                f"बैटरी {view['battery_volts']} वोल्ट, "
                f"सेफ्टी गेट {say_gate(view['gate_state'])}, "
                f"ई-स्टॉप लैच: {view['estop_latched']}।"
            )
        elif intent.action == "mission":
            reply = (
                "AI असिस्टेंट उपलब्ध नहीं है, इसलिए मैं अभी आवाज़ से मिशन शुरू "
                "नहीं कर सकता। डिटर्मिनिस्टिक बेंच और मैन्युअल कंट्रोल ठीक चलेंगे।"
            )
        else:
            reply = (
                "AI असिस्टेंट अभी उपलब्ध नहीं है। बेसिक ऑपरेशन, मैन्युअल कंट्रोल "
                "और सेफ्टी फंक्शन प्रभावित नहीं हुए हैं।"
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
