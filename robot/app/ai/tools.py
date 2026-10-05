"""Tool schemas for the Phase 6 AI agent.

Every tool is declared with a strict JSON-Schema-ish `ToolSpec` and is executed
through `ToolRegistry.execute()`, which validates the arguments BEFORE running
the handler. Two categories exist and the distinction is a safety boundary, not
a naming convention:

  * READ tools   - return robot/perception state. Side-effect free.
  * MOTION tools - *request* a mission/navigation action. They return a request
                   record; they never return motor duty values and never touch
                   GPIO or the wire. The request is executed by the deterministic
                   chain (MissionPlanner -> NavigationEngine -> MotorService ->
                   SafetyGate -> ESP32), which can still refuse it.

There is deliberately no tool that can:
  - set a duty value, velocity, or acceleration
  - arm/disarm the safety gate or clear an E-stop latch
  - write a raw frame
  - bypass the mission planner

E-stop is intentionally NOT an agent tool. Stopping is a deterministic
operator/safety path (`MotorService.stop`, `SafetyGate.request_estop`) that
works with the LLM completely absent. AGENTS.md requires the robot never depend
on the model for emergency stopping, so a model that is hung, slow, or wrong
cannot be the thing that decides whether the robot can stop.

Validation is strict on purpose: unknown tool names, unknown keys, missing
required keys, wrong types, and out-of-range numbers are all rejected before any
handler runs. A hallucinated argument can never reach a subsystem.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger("robot.ai.tools")

# Sentinel used to signal a structural problem (not a domain rejection).
class ToolValidationError(ValueError):
    """Arguments failed schema validation. The handler never ran."""


class ToolNotFoundError(LookupError):
    """Unknown tool name requested by the model."""


@dataclass(frozen=True)
class ToolSpec:
    """One tool: name, purpose, strict argument schema."""

    name: str
    description: str
    properties: dict[str, dict[str, Any]] = field(default_factory=dict)
    required: tuple[str, ...] = ()
    motion: bool = False
    mutates: bool = False  # changes robot/mission state

    def schema(self) -> dict[str, Any]:
        """Tool definition as advertised to the model."""
        return {
            "name": self.name,
            "description": self.description,
            "motion": self.motion,
            "parameters": {
                "type": "object",
                "properties": self.properties,
                "required": list(self.required),
                "additionalProperties": False,
            },
        }

    # -- validation --------------------------------------------------------- #

    def validate(self, args: Any) -> dict[str, Any]:
        """Return normalised args or raise `ToolValidationError`.

        Rejects: non-dict input, unknown keys, missing required, wrong types,
        and out-of-range numbers. Strings are stripped; ints coerce only from
        integral values so a model cannot smuggle 91.7 into a duty-shaped field.
        """
        if args is None:
            args = {}
        if not isinstance(args, dict):
            raise ToolValidationError(f"{self.name}: arguments must be an object")

        unknown = set(args) - set(self.properties)
        if unknown:
            raise ToolValidationError(
                f"{self.name}: unknown argument(s) {sorted(unknown)}; "
                f"allowed {sorted(self.properties)}"
            )

        missing = [k for k in self.required if k not in args]
        if missing:
            raise ToolValidationError(f"{self.name}: missing required {missing}")

        out: dict[str, Any] = {}
        for key, spec in self.properties.items():
            if key not in args:
                continue
            out[key] = _coerce(self.name, key, args[key], spec)
        return out

    @property
    def needs_no_args(self) -> bool:
        return not self.required


def _coerce(tool: str, key: str, value: Any, spec: dict[str, Any]) -> Any:
    kind = spec.get("type", "string")
    where = f"{tool}.{key}"

    if kind == "string":
        if not isinstance(value, str):
            raise ToolValidationError(f"{where}: expected string, got {type(value).__name__}")
        value = value.strip()
        enum = spec.get("enum")
        if enum is not None and value not in enum:
            raise ToolValidationError(f"{where}: {value!r} not in {list(enum)}")
        return value

    if kind == "integer":
        # bool is an int subclass in Python; reject it explicitly.
        if isinstance(value, bool) or not isinstance(value, int):
            raise ToolValidationError(
                f"{where}: expected integer, got {type(value).__name__}"
            )
        return _range_check(where, value, spec)

    if kind == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ToolValidationError(
                f"{where}: expected number, got {type(value).__name__}"
            )
        return _range_check(where, float(value), spec)

    if kind == "boolean":
        if not isinstance(value, bool):
            raise ToolValidationError(
                f"{where}: expected boolean, got {type(value).__name__}"
            )
        return value

    if kind == "string_list":
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise ToolValidationError(f"{where}: expected list of strings")
        return [v.strip() for v in value]

    raise ToolValidationError(f"{where}: unsupported schema type {kind!r}")  # pragma: no cover


def _range_check(where: str, value: Any, spec: dict[str, Any]) -> Any:
    lo, hi = spec.get("minimum"), spec.get("maximum")
    if lo is not None and value < lo:
        raise ToolValidationError(f"{where}: {value} below minimum {lo}")
    if hi is not None and value > hi:
        raise ToolValidationError(f"{where}: {value} above maximum {hi}")
    return value


def _p(description: str, **extra: Any) -> dict[str, Any]:
    """Shorthand for a property spec."""
    return {"type": "string", "description": description, **extra}


# --------------------------------------------------------------------------- #
# Tool catalogue
# --------------------------------------------------------------------------- #

# `mission` values are the names MissionPlanner.SUPPORTED_MISSIONS accepts, so a
# model cannot request a mission the planner would reject.
_MISSION_ENUM = ["patrol", "security", "follow-me", "row-inventory", "search", "return-to-dock"]

TOOL_SPECS: tuple[ToolSpec, ...] = (
    # ---- read-only state ------------------------------------------------- #
    ToolSpec(
        name="get_robot_status",
        description="Current robot lifecycle state, mode, and whether an E-stop is latched.",
        properties={},
    ),
    ToolSpec(
        name="get_battery",
        description="Battery voltage and whether it is above the configured safe threshold.",
        properties={},
    ),
    ToolSpec(
        name="get_sensor_state",
        description=(
            "Ultrasonic clearances in cm for front_left, front_center, front_right "
            "and rear. null means no echo / unknown, never 'clear'."
        ),
        properties={},
    ),
    ToolSpec(
        name="get_camera_state",
        description=(
            "Camera health: whether it is enabled, frames captured/failed, fps, "
            "and whether the source is simulated."
        ),
        properties={},
    ),
    ToolSpec(
        name="get_mission_state",
        description="Active mission id/type/status, retry count, and recent mission history.",
        properties={},
    ),
    # ---- mission lifecycle (mutating, but NOT motion) --------------------- #
    ToolSpec(
        name="create_mission",
        description=(
            "Create and start a mission from the supported catalogue. The mission "
            "is executed by the deterministic planner and remains subject to the "
            "safety gate."
        ),
        properties={
            "mission": _p("Mission type.", enum=_MISSION_ENUM),
            "note": _p("Short human note describing the goal."),
        },
        required=("mission",),
        mutates=True,
    ),
    ToolSpec(
        name="pause_mission",
        description="Pause the active mission. The robot holds position and stays safe.",
        properties={},
        mutates=True,
    ),
    ToolSpec(
        name="resume_mission",
        description="Resume a previously paused mission.",
        properties={},
        mutates=True,
    ),
    ToolSpec(
        name="cancel_mission",
        description="Cancel the active mission and command a full stop.",
        properties={"reason": _p("Why the mission is being cancelled.")},
        mutates=True,
    ),
    # ---- motion requests -------------------------------------------------- #
    # These return a REQUEST. Execution goes through the deterministic chain and
    # may be refused by the safety gate. None of them accept speed/duty.
    ToolSpec(
        name="navigate_to",
        description=(
            "Request navigation to a known waypoint label. Returns a request id; "
            "the safety gate has final say on whether motion happens."
        ),
        properties={
            "waypoint": _p(
                "Waypoint label from the known set.",
                enum=["w1", "w2", "w3", "row-a", "row-b", "dock"],
            ),
        },
        required=("waypoint",),
        motion=True,
        mutates=True,
    ),
    ToolSpec(
        name="start_patrol",
        description="Request a patrol mission over the configured waypoint loop.",
        properties={
            "laps": {
                "type": "integer",
                "description": "Number of laps.",
                "minimum": 1,
                "maximum": 10,
            },
        },
        motion=True,
        mutates=True,
    ),
    ToolSpec(
        name="return_to_dock",
        description="Request return to the dock waypoint.",
        properties={},
        motion=True,
        mutates=True,
    ),
    ToolSpec(
        name="follow_person",
        description=(
            "Request person-following. Requires a working person detector; if "
            "vision is unavailable this returns a clear 'unavailable' result "
            "rather than pretending to see anyone."
        ),
        properties={},
        motion=True,
        mutates=True,
    ),
    # ---- perception / information ----------------------------------------- #
    ToolSpec(
        name="analyze_scene",
        description=(
            "Describe what the camera currently sees. Requires vision enabled; "
            "returns a 'vision_unavailable' result when it is not."
        ),
        properties={
            "question": _p("Optional specific question about the scene."),
        },
        motion=False,
    ),
    ToolSpec(
        name="search_web",
        description=(
            "Search the web for information. Requires an operator-configured search "
            "endpoint; returns 'search_unavailable' when none is set. Never "
            "affects robot motion."
        ),
        properties={
            "query": _p("Search query."),
            "max_results": {
                "type": "integer",
                "description": "Max results.",
                "minimum": 1,
                "maximum": 10,
            },
        },
        required=("query",),
    ),
)

TOOLS_BY_NAME: dict[str, ToolSpec] = {t.name: t for t in TOOL_SPECS}

MOTION_TOOLS: frozenset[str] = frozenset(t.name for t in TOOL_SPECS if t.motion)


@dataclass
class ToolResult:
    """Uniform result envelope handed back to the model."""

    tool: str
    ok: bool
    data: dict[str, Any] = field(default_factory=dict)
    error: str = ""
    # True when the tool could not run for an environmental reason (no vision,
    # no search endpoint). The model is told to say so plainly instead of
    # inventing a result.
    unavailable: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "tool": self.tool,
            "ok": self.ok,
            "data": self.data,
            "error": self.error,
            "unavailable": self.unavailable,
        }


class ToolRegistry:
    """Holds handlers and executes them ONLY after schema validation.

    `execute()` is the single entry point the agent uses. It:
      1. resolves the spec (unknown name -> `ToolNotFoundError`)
      2. validates arguments (bad args -> `ToolValidationError`, handler not run)
      3. calls the handler
      4. returns a `ToolResult`, converting any handler exception into a failed
         result rather than propagating into the runtime tick loop.

    Handlers are plain callables returning dicts. They receive validated args
    only. There is deliberately no way to register a raw-frame or direct-motor
    tool: `register()` refuses specs flagged as bypassing the planner.
    """

    def __init__(self) -> None:
        self._handlers: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {}

    @property
    def names(self) -> list[str]:
        return sorted(TOOLS_BY_NAME)

    def specs(self) -> list[dict[str, Any]]:
        return [TOOL_SPECS_BY_NAME[n].schema() for n in self.names]

    def schema_prompt(self) -> str:
        """Compact schema text for the system prompt."""
        lines = []
        for name in self.names:
            spec = TOOL_SPECS_BY_NAME[name]
            params = ", ".join(
                f"{k}:{v.get('type', 'string')}" for k, v in spec.properties.items()
            )
            lines.append(f"- {name}({params}) {spec.description}")
        return "\n".join(lines)

    def register(self, name: str, handler: Callable[[dict[str, Any]], dict[str, Any]]) -> None:
        if name not in TOOLS_BY_NAME:
            raise ToolNotFoundError(f"cannot register unknown tool {name!r}")
        self._handlers[name] = handler

    def has(self, name: str) -> bool:
        return name in self._handlers

    def missing(self) -> list[str]:
        return [n for n in self.names if n not in self._handlers]

    def execute(self, name: str, args: Any) -> ToolResult:
        spec = TOOLS_BY_NAME.get(name)
        if spec is None:
            return ToolResult(tool=name, ok=False, error=f"unknown tool {name!r}")
        try:
            clean = spec.validate(args)
        except ToolValidationError as exc:
            logger.warning("tool %s rejected by schema: %s", name, exc)
            return ToolResult(tool=name, ok=False, error=f"invalid arguments: {exc}")

        handler = self._handlers.get(name)
        if handler is None:
            return ToolResult(
                tool=name,
                ok=False,
                error=f"tool {name!r} is not wired up in this build",
                unavailable=True,
            )
        try:
            data = handler(clean)
        except LookupError as exc:
            # The tool exists but this build/environment cannot run it (no
            # camera, no search endpoint, no mission requester). The model is
            # told `unavailable` so it reports the gap instead of inventing a
            # result.
            logger.info("tool %s unavailable: %s", name, exc)
            return ToolResult(tool=name, ok=False, error=str(exc), unavailable=True)
        except Exception as exc:  # noqa: BLE001 - a tool must never kill the tick loop
            logger.exception("tool %s raised", name)
            return ToolResult(tool=name, ok=False, error=f"{type(exc).__name__}: {exc}")
        if not isinstance(data, dict):
            return ToolResult(tool=name, ok=False, error="handler returned a non-dict")
        # A handler that ran without raising is not the same as the request
        # succeeding. Delegated subsystems (mission planner, navigation) answer
        # with {"ok": false, "reason": ...} when they refuse - a closed gate, an
        # E-stop, an unreachable waypoint. Reporting those as ok=true would let
        # the agent tell the operator the robot is moving when it never left the
        # dock, so an explicit refusal is surfaced as a failed result.
        if data.get("ok") is False:
            return ToolResult(
                tool=name,
                ok=False,
                error=str(data.get("reason") or data.get("error") or "request refused"),
                data=data,
            )
        return ToolResult(tool=name, ok=True, data=data)

    def execute_motion(self, name: str, args: Any) -> ToolResult:
        """Execute a motion tool, refusing non-motion names.

        The agent calls this for anything in `MOTION_TOOLS` so a model cannot
        relabel a state query as movement to slip past the motion bookkeeping.
        """
        if name not in MOTION_TOOLS:
            return ToolResult(
                tool=name, ok=False, error=f"{name!r} is not a motion tool"
            )
        return self.execute(name, args)


TOOL_SPECS_BY_NAME = TOOLS_BY_NAME  # readable alias used by schema_prompt


__all__ = [
    "MOTION_TOOLS",
    "TOOLS_BY_NAME",
    "TOOL_SPECS",
    "ToolNotFoundError",
    "ToolRegistry",
    "ToolResult",
    "ToolSpec",
    "ToolValidationError",
]
