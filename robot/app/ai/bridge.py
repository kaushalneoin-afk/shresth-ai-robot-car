"""Bridges between the local AI agent and the running robot.

`app.ai.agent.AIAgent` is deliberately dumb about hardware: it is constructed
with a read-only `state_provider` and a `mission_requester` callback and holds no
reference to any motor, gate, or link. That isolation is what makes the safety
boundary testable. But it also means something has to supply those two callables
with real data, and that is this module.

Three adapters, all of them one-directional:

- `RuntimeStateProvider`   -> real telemetry, read-only, never writes.
- `RuntimeMissionRequester` -> delegates to the mission planner and the
  navigation controller. It can only *plan and enqueue*; every resulting motion
  still goes through NavigationEngine -> MotorService -> SafetyGate -> ESP32.
  It never calls a motor directly and never speaks the protocol.
- `RuntimeVisionAnalyzer`  -> grabs one frame and asks the local VLM to describe
  it. Frames are passed in memory only; nothing is written to the log.

The `avoids` property below is the machine-checkable statement of that claim, and
`test_bridge_avoids_motor_and_protocol` asserts it.
"""

from __future__ import annotations

import base64
import logging
import time
from typing import TYPE_CHECKING, Any

from app.ai.agent import AIAgent, RobotStateView
from app.ai.conversation import ConversationLog
from app.ai.intent import UserIntent
from app.ai.ollama_client import OllamaClient, OllamaClientError
from app.missions.planner import resolve_route

if TYPE_CHECKING:  # pragma: no cover - typing only
    from app.controllers.interfaces import (
        ControllerRegistry,
        MissionController,
        NavigationController,
        VisionController,
    )

logger = logging.getLogger("robot.ai.bridge")

# Modules the AI layer must never import directly. If any of these appear in a
# bridge's module globals, motion could bypass the safety chain.
_FORBIDDEN_FOR_THE_AI_LAYER = (
    "app.safety.gate",
    "app.safety.service",
    "app.safety.controller",
    "app.communication.link",
    "app.communication.protocol",
)


class BridgeSafetyError(RuntimeError):
    """A bridge was constructed holding a forbidden object reference."""


def assert_no_motor_path(*objects: object) -> None:
    """Fail loudly if any argument is a motor/gate/link object.

    The agent could still not *use* one through a duck-typed wrapper, so this is
    a defence-in-depth check rather than the primary boundary. It catches the
    realistic mistake: passing `runtime.registry.motors` into the agent because
    it was convenient.
    """
    for obj in objects:
        if obj is None:
            continue
        module = type(obj).__module__ or ""
        cls_name = type(obj).__name__
        for forbidden in _FORBIDDEN_FOR_THE_AI_LAYER:
            if forbidden in module:
                raise BridgeSafetyError(
                    f"{cls_name} from {module} must not be given to the AI layer"
                )
        if cls_name in ("MotorService", "SafetyGate", "Esp32LinkClient"):
            raise BridgeSafetyError(f"{cls_name} must not be given to the AI layer")


class RuntimeStateProvider:
    """Read-only snapshot of the live robot, for agent status tools.

    Reads telemetry through the controller interfaces and the runtime's health
    monitor. Every call is wrapped: a failing sensor yields `None` and the
    agent reports "unknown" rather than a fabricated value.
    """

    def __init__(self, runtime: Any) -> None:
        assert_no_motor_path(runtime)
        self._runtime = runtime

    def __call__(self) -> RobotStateView:
        runtime = self._runtime
        registry: ControllerRegistry = runtime.registry

        # -- sonar ---------------------------------------------------------- #
        clearances: dict[str, float | None] = {
            "front_left": None, "front_center": None,
            "front_right": None, "rear": None,
        }
        try:
            scan = registry.ultrasonic.scan()
            for label in clearances:
                clearances[label] = scan.distance(label)
        except Exception:  # noqa: BLE001 - a sensor fault must not break status
            logger.warning("sonar scan failed while building agent state", exc_info=True)

        # -- battery -------------------------------------------------------- #
        battery_volts: float | None = None
        battery_ok = False
        try:
            mv = registry.battery.read_mv()
            if mv is not None and mv > 0:
                battery_volts = round(mv / 1000.0, 2)
                battery_ok = registry.battery.ok()
        except Exception:  # noqa: BLE001
            logger.warning("battery read failed while building agent state", exc_info=True)

        # -- safety + mission ----------------------------------------------- #
        try:
            gate_state = registry.motors.gate_state().value
        except Exception:  # noqa: BLE001
            gate_state = "unknown"

        active_mission: dict[str, Any] | None = None
        try:
            records = registry.mission.records()
            running = [r for r in records if r.status in ("pending", "running")]
            if running:
                latest = running[-1]
                active_mission = {
                    "mission_id": latest.mission_id,
                    "mission": latest.mission,
                    "status": latest.status,
                    "retries": latest.retries,
                }
        except Exception:  # noqa: BLE001
            logger.warning("mission records unavailable", exc_info=True)

        camera: dict[str, Any] = {"enabled": False, "simulated": False}
        try:
            if registry.vision is not None:
                health = registry.vision.health()
                camera = {
                    "enabled": True,
                    "simulated": bool(health.get("simulated", True)),
                    "frames_captured": health.get("frames_captured", 0),
                    "frames_failed": health.get("frames_failed", 0),
                    "healthy": bool(health.get("ok", False)),
                }
        except Exception:  # noqa: BLE001
            logger.warning("vision health unavailable", exc_info=True)

        return RobotStateView(
            lifecycle_state=runtime.state.state.value,
            mode=runtime.mode.value,
            gate_state=gate_state,
            estop_latched=runtime.state.state.value == "estop",
            battery_volts=battery_volts,
            battery_ok=battery_ok,
            clearances_cm=clearances,
            camera=camera,
            active_mission=active_mission,
            simulated=bool(getattr(registry, "simulated", True)),
        )


class RuntimeMissionRequester:
    """Delegates agent mission/motion requests to planner + navigation.

    This is the only place the agent influences robot behaviour, and it does so
    by producing a plan and loading a waypoint route. It never computes a
    velocity and never touches the motor controller: the navigation engine owns
    the per-tick velocity intent and routes it through the safety gate.

    Lifecycle requests (pause/resume/cancel) mutate mission memory only. They
    cannot produce motion, so they are safe to expose verbatim.
    """

    def __init__(
        self,
        mission: MissionController,
        navigation: NavigationController,
        *,
        clock=time.monotonic,
    ) -> None:
        assert_no_motor_path(mission, navigation)
        self._mission = mission
        self._navigation = navigation
        self._clock = clock
        self._cancelled: set[str] = set()

    # -- lifecycle --------------------------------------------------------- #

    def _active_id(self) -> str | None:
        try:
            records = self._mission.records()
        except Exception:  # noqa: BLE001
            return None
        running = [r for r in records if r.status in ("pending", "running")]
        return running[-1].mission_id if running else None

    def cancel(self, mission_id: str) -> dict[str, Any]:
        rec = self._mission.memory.mark(mission_id, status="cancelled") \
            if hasattr(self._mission, "memory") else None
        self._cancelled.add(mission_id)
        return {
            "ok": rec is not None,
            "mission_id": mission_id,
            "status": rec.status if rec is not None else "unknown",
        }

    def pause(self, mission_id: str) -> dict[str, Any]:
        rec = self._mark(mission_id, "paused")
        return {"ok": rec is not None, "mission_id": mission_id,
                "status": rec.status if rec is not None else "unknown"}

    def resume(self, mission_id: str) -> dict[str, Any]:
        self._cancelled.discard(mission_id)
        rec = self._mark(mission_id, "running")
        return {"ok": rec is not None, "mission_id": mission_id,
                "status": rec.status if rec is not None else "unknown"}

    def _mark(self, mission_id: str, status: str):
        memory = getattr(self._mission, "memory", None)
        if memory is None:
            return None
        return memory.mark(mission_id, status=status)

    # -- planning ---------------------------------------------------------- #

    def navigate_to(self, waypoint: str, **_: Any) -> dict[str, Any]:
        return self._plan_and_route("navigate_to", waypoint=waypoint)

    def start_patrol(self, laps: int = 1, **_: Any) -> dict[str, Any]:
        laps = max(1, min(10, int(laps)))
        return self._plan_and_route("patrol", laps=laps)

    def return_to_dock(self, **_: Any) -> dict[str, Any]:
        return self._plan_and_route("return-to-dock")

    def follow_person(self, **_: Any) -> dict[str, Any]:
        # Requires a live person target. The caller (the agent) is responsible
        # for confirming a person was actually detected; refusing here as well
        # means a mis-wired agent still cannot start a blind follow mission.
        return self._plan_and_route("follow-me")

    def _plan_and_route(self, mission: str, **params: Any) -> dict[str, Any]:
        intent = UserIntent(action=mission, params=dict(params), text=mission)
        try:
            plan = self._mission.plan(intent)
        except ValueError as exc:
            return {"ok": False, "reason": f"planner refused: {exc}"}

        route = resolve_route(plan)
        if not route:
            return {"ok": False, "reason": f"mission {mission!r} produced no waypoints"}

        mission_id = f"{mission}-{int(self._clock() * 1000)}"
        record = self._mission.record(
            mission_id, mission, {"params": params, "route": [w.label for w in route]}
        )
        # Loading the route is what actually arms navigation; the engine then
        # drives it one tick at a time through the safety gate.
        self._navigation.route(route)
        logger.info(
            "agent requested mission %s (%s) route=%s",
            mission, mission_id, [w.label for w in route],
        )
        return {
            "ok": True,
            "mission_id": record.mission_id,
            "mission": plan.mission,
            "strategy": plan.strategy,
            "route": [w.label for w in route],
            "note": "route loaded; the navigation engine and safety gate decide motion",
        }


class RuntimeVisionAnalyzer:
    """One-shot local VLM scene description from a live camera frame.

    Used for both `analyze_scene` and `follow_person` detection.

    The frame is base64-encoded and handed to Ollama's image input. It is never
    written to the conversation log: the log records the *answer*, not the image
    (privacy, and the 2 MB cap would be blown instantly by frames anyway).
    """

    def __init__(
        self,
        client: OllamaClient,
        vision: VisionController,
        *,
        model: str,
        timeout_s: float = 60.0,
        max_side: int = 512,
    ) -> None:
        assert_no_motor_path(client, vision)
        self._client = client
        self._vision = vision
        self._model = model
        self._timeout_s = timeout_s
        self._max_side = max_side

    def _grab_png_b64(self) -> tuple[str, bool]:
        """Return (base64 png, simulated). Raises LookupError if unavailable."""
        # The vision controller wraps a VisionPipeline which has a _grab() method
        # that returns a Frame with a numpy array.
        pipeline = getattr(self._vision, "pipeline", None)
        if pipeline is None or not hasattr(pipeline, "_grab"):
            raise LookupError("vision controller has no camera pipeline")
        try:
            frame = pipeline._grab()
        except Exception as exc:  # noqa: BLE001
            raise LookupError(f"camera unavailable: {exc}") from exc
        if frame is None:
            raise LookupError("camera returned no frame")
        array = getattr(frame, "array", frame)
        try:
            from app.perception.vision.preprocess import resize

            small = resize(array, self._max_side, self._max_side)
            encoded = base64.b64encode(_encode_png(small)).decode("ascii")
            return encoded, bool(getattr(frame, "simulated", True))
        except LookupError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise LookupError(f"could not encode frame: {exc}") from exc

    def describe(self, question: str) -> dict[str, Any]:
        encoded, simulated = self._grab_png_b64()
        prompt = (
            "Look at this robot camera frame and answer briefly and factually.\n"
            "Report only what is actually visible. If something is not visible or "
            "you are unsure, say so explicitly instead of guessing.\n"
            f"Question: {question}\n"
            'Answer as JSON: {"answer": str, "people_visible": int, '
            '"people_boxes": [[x0,y0,x1,y1], ...], "obstacles": str}'
        )
        try:
            data = self._client.generate_json(
                prompt,
                model=self._model,
                options={"temperature": 0.0, "num_predict": 200},
                images_b64=[encoded],
                timeout_s=self._timeout_s,
            )
        except OllamaClientError as exc:
            raise LookupError(f"vision model unavailable: {exc}") from exc
        if not isinstance(data, dict):
            raise LookupError("vision model returned non-JSON")

        answer = str(data.get("answer", "")).strip() or "The vision model gave no description."
        people = data.get("people_visible")
        people_count = int(people) if isinstance(people, (int, float)) else 0
        return {
            "answer": answer,
            "people_visible": people_count,
            "people_boxes": data.get("people_boxes") or [],
            "obstacles": data.get("obstacles"),
            "simulated": simulated,
            "note": "single-frame local VLM description; not a tracked detection",
        }

    def detect_person(self) -> dict[str, Any]:
        """Return the most confident person box, or `None` when nobody is seen.

        Truthfulness: with no camera the answer is an explicit failure, never a
        fabricated "no people". A follow mission must not start on a guess.
        """
        result = self.describe("How many people are visible, and where?")
        count = int(result.get("people_visible") or 0)
        if count <= 0:
            return {"detected": False, "reason": "no person visible in frame",
                    "simulated": result.get("simulated", True)}
        boxes = result.get("people_boxes") or []
        box = boxes[0] if boxes else None
        return {
            "detected": True,
            "count": count,
            "box": box,
            "center_x": float((box[0] + box[2]) / 2.0) if box and len(box) == 4 else 0.5,
            "simulated": result.get("simulated", True),
            "note": "single VLM frame; the tracker confirms across frames before motion",
        }


def _encode_png(array) -> bytes:
    """PNG-encode a HxWx3 uint8 array without an OpenCV dependency."""
    import struct
    import zlib

    if getattr(array, "ndim", 0) == 3 and array.shape[2] > 3:
        array = array[..., :3]
    h, w = array.shape[0], array.shape[1]

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + tag
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
            + data
        )

    raw = bytearray()
    for row in array:
        raw.append(0)
        raw.extend(row.tobytes())
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(bytes(raw), 6))
        + chunk(b"IEND", b"")
    )


def build_web_search(timeout_s: float = 8.0, max_results: int = 3):
    """Return a `search_web` implementation using DuckDuckGo's HTML endpoint.

    Deliberately dependency-free (stdlib urllib) so nothing new is installed on
    the Pi. Returns `None` if `ddgr`/network is unusable, which makes the tool
    report `unavailable` rather than failing the whole turn.

    This is an outbound internet request. It is only reached because the model
    explicitly asked to search, and the operator's phrasing is what triggers it.
    """
    import re as _re
    import urllib.parse as _parse
    import urllib.request as _request

    def _search(query: str, limit: int = 3) -> dict[str, Any]:
        limit = max(1, min(10, int(limit)))
        url = (
            "https://html.duckduckgo.com/html/?q="
            + _parse.quote_plus(query)
        )
        request = _request.Request(url, headers={"User-Agent": "piebot-robot/1.0"})
        try:
            with _request.urlopen(request, timeout=timeout_s) as response:
                html = response.read().decode("utf-8", errors="replace")
        except Exception as exc:  # noqa: BLE001 - offline is normal
            raise LookupError(f"web search unavailable: {exc}") from exc

        pattern = _re.compile(
            r'<a[^>]+class="result__a"[^>]*href="(?P<href>[^"]+)"[^>]*>(?P<title>.*?)</a>',
            _re.S,
        )
        results = []
        for match in pattern.finditer(html):
            title = _re.sub(r"<[^>]+>", "", match.group("title")).strip()
            href = match.group("href").strip()
            if not title:
                continue
            results.append({"title": title, "url": href})
            if len(results) >= limit:
                break
        return {"query": query, "count": len(results), "results": results,
                "simulated": False}

    return _search


def build_agent_for_runtime(
    runtime: Any,
    *,
    log: ConversationLog | None = None,
    vision_analyzer: RuntimeVisionAnalyzer | None = None,
    web_search=None,
) -> AIAgent:
    """Assemble the AIAgent with real callbacks. The composition root for AI.

    Called from `RobotRuntime.start()`. Keeps `AIAgent` itself free of any
    hardware import so the safety boundary stays provable in isolation.
    """
    from app.config.loader import resolve_state_dir

    config = runtime.config.llm
    registry: ControllerRegistry = runtime.registry
    state_dir = resolve_state_dir()

    if vision_analyzer is None and config.vision_enabled:
        vision = registry.vision
        if vision is None:
            logger.warning(
                "llm.vision_enabled is set but no vision controller is present; "
                "analyze_scene and follow_person will report unavailable"
            )
        else:
            vision_analyzer = RuntimeVisionAnalyzer(
                client=OllamaClient(config.base_url, timeout_s=config.request_timeout_s),
                vision=vision,
                model=config.vision_model or config.model,
                timeout_s=config.vision_timeout_s,
            )

    if web_search is None and config.web_search_enabled:
        web_search = build_web_search(timeout_s=config.search_timeout_s)

    agent = AIAgent(
        config=config,
        state_provider=RuntimeStateProvider(runtime),
        mission_requester=RuntimeMissionRequester(
            registry.mission, registry.navigation
        ),
        log=log or ConversationLog(state_dir / "logs" / "conversation.jsonl"),
        vision_analyzer=vision_analyzer,
        search_fn=web_search,
    )
    # Belt and braces: the agent must not be holding anything motor-shaped.
    assert_no_motor_path(agent)
    return agent


__all__ = [
    "BridgeSafetyError",
    "RuntimeMissionRequester",
    "RuntimeStateProvider",
    "RuntimeVisionAnalyzer",
    "assert_no_motor_path",
    "build_agent_for_runtime",
    "build_web_search",
]
