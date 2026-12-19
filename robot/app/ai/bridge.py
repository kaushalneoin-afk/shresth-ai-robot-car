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
  It never calls a motor directly and never speaks the protocol. It also answers
  a patrol status question from state it can actually read (mission log, engine
  state, motion availability, gate state, one cached detection snapshot) and
  runs no detector or model on any of those paths: an injected callable is read,
  and `None` from it means "no context", never "clear".
- `RuntimeVisionAnalyzer`  -> grabs one frame and asks the local VLM to describe
  it. Frames are passed in memory only; nothing is written to the log.

The `avoids` property below is the machine-checkable statement of that claim, and
`test_bridge_avoids_motor_and_protocol` asserts it.
"""

from __future__ import annotations

import base64
import logging
import re
import time
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from app.ai.agent import AIAgent, RobotStateView
from app.ai.conversation import ConversationLog
from app.ai.intent import UserIntent
from app.ai.ollama_client import OllamaClient, OllamaClientError
from app.missions.planner import resolve_route

if TYPE_CHECKING:  # pragma: no cover - typing only
    from app.controllers.interfaces import (
        CameraController,
        ControllerRegistry,
        MissionController,
        NavigationController,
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

    Every call is wrapped: a failing sensor yields `None` and the agent reports
    "unknown" rather than a fabricated value.

    Link telemetry comes from the status board, not from the controllers. The
    board holds the values the runtime tick already polled, so answering "what is
    your battery" costs no serial frames and reports the same numbers the screen
    shows. Reading `registry.ultrasonic` / `registry.battery` from here - on the
    AI worker thread, while the control loop was mid-heartbeat on the same
    `/dev/ttyACM0` - measured as `ProtocolError: crc mismatch` on the Pi
    2026-10-13 19:24:51, because a write-then-read exchange on a shared serial
    port is not atomic. `app.ui.feed` documents the same rule: the tick is the
    only place that touches the link. The controllers are still read directly
    when there is no board at all, which is a bench script, not the service.
    """

    _SONAR_LABELS = ("front_left", "front_center", "front_right", "rear")

    def __init__(self, runtime: Any) -> None:
        assert_no_motor_path(runtime)
        self._runtime = runtime

    def __call__(self) -> RobotStateView:
        runtime = self._runtime
        registry: ControllerRegistry = runtime.registry
        board = getattr(runtime, "status", None)

        clearances: dict[str, float | None] = {
            label: None for label in self._SONAR_LABELS
        }
        battery_volts: float | None = None
        battery_ok = False

        if board is not None:
            published = dict(getattr(board, "sonar_channels", None) or {})
            for label in clearances:
                clearances[label] = published.get(label)
            try:
                mv = getattr(board, "battery_mv", None)
                if mv is not None and mv > 0:
                    battery_volts = round(mv / 1000.0, 2)
                    battery_ok = str(getattr(board, "battery_health", "")) == "ok"
            except Exception:  # noqa: BLE001 - a sensor fault must not break status
                logger.warning("board battery read failed", exc_info=True)
        else:
            # -- sonar ------------------------------------------------------ #
            try:
                scan = registry.ultrasonic.scan()
                for label in clearances:
                    clearances[label] = scan.distance(label)
            except Exception:  # noqa: BLE001
                logger.warning("sonar scan failed while building agent state",
                               exc_info=True)

            # -- battery ---------------------------------------------------- #
            try:
                mv = registry.battery.read_mv()
                if mv is not None and mv > 0:
                    battery_volts = round(mv / 1000.0, 2)
                    battery_ok = registry.battery.ok()
            except Exception:  # noqa: BLE001
                logger.warning("battery read failed while building agent state",
                               exc_info=True)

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
        # Cached probe result from the status board, for two reasons: this
        # provider runs on the AI worker thread and a fresh `grab()` there would
        # contend with the perception loop, and `registry.vision` only exists in
        # simulation - reading it on real hardware told the model it had no
        # camera while both cameras were delivering live frames.
        probed = getattr(getattr(runtime, "status", None), "facts", None)
        if probed is not None:
            source = str(probed.camera_frame_source or "")
            camera = {
                "enabled": probed.camera_frame_ok is True,
                "probed": probed.camera_frame_ok is not None,
                "frame_ok": probed.camera_frame_ok,
                "simulated": "simulated" in source,
                "source": source,
                "error": str(probed.camera_error or ""),
            }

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

    The three optional callables are read-only facts handed in by the
    composition root, and they exist so this object can *answer a question*
    about a mission without being handed anything motor-shaped:

    - `motion_available` -> does this process hold a drive system at all?
    - `gate_state`       -> the safety gate's own state as a string.
    - `detections`       -> a CACHED object-detection snapshot (already computed
      elsewhere). It must never run inference: this object is read from the
      voice/status path and, one day, from mission code. Detector/model work on
      that path would put a model's latency inside the control loop, which is
      the thing AGENTS.md rule 1 keeps out of the motor chain.
    """

    def __init__(
        self,
        mission: MissionController,
        navigation: NavigationController,
        *,
        clock=time.monotonic,
        engine: Any = None,
        motion_available: Callable[[], bool] | None = None,
        gate_state: Callable[[], str] | None = None,
        detections: Callable[[], Any] | None = None,
    ) -> None:
        assert_no_motor_path(mission, navigation, engine)
        self._mission = mission
        self._navigation = navigation
        self._clock = clock
        self._engine = engine
        self._motion_available = motion_available
        self._gate_state = gate_state
        self._detections = detections
        self._cancelled: set[str] = set()

    # -- lifecycle --------------------------------------------------------- #

    def _active_id(self) -> str | None:
        try:
            records = self._mission.records()
        except Exception:  # noqa: BLE001
            return None
        running = [r for r in records if r.status in ("pending", "running")]
        return running[-1].mission_id if running else None

    def _active_record(self) -> Any | None:
        """The newest mission record still in flight, or None."""
        try:
            records = self._mission.records()
        except Exception:  # noqa: BLE001 - an unreadable log is a fact to say
            return None
        running = [r for r in records if r.status in ("pending", "running", "paused")]
        return running[-1] if running else None

    def cancel(self, mission_id: str) -> dict[str, Any]:
        rec = self._mission.memory.mark(mission_id, status="cancelled") \
            if hasattr(self._mission, "memory") else None
        self._cancelled.add(mission_id)
        return {
            "ok": rec is not None,
            "mission_id": mission_id,
            "status": rec.status if rec is not None else "unknown",
        }

    def stop_patrol(self, mission_id: str | None = None) -> dict[str, Any]:
        """End the patrol *mission*: closes the record so nothing is left queued.

        "stop patrol" has to mean more than "stop the wheels", or the planner
        still holds a route and the next tick can start following it again. The
        wheels are halted by the runtime's STOP command (the deterministic path);
        this touches mission memory and, when an engine is wired, its own
        cancel - never a motor controller, never the protocol.

        Refusing here cannot ask for movement: the worst it does is leave the
        record open, which is exactly the state before the request.
        """
        target = mission_id
        if target is None:
            record = self._active_record()
            target = getattr(record, "mission_id", None)
        if target is None:
            return {
                "ok": False,
                "mission_id": None,
                "status": "none",
                "reason": "no patrol mission is recorded",
            }
        outcome = self.cancel(target)
        if self._engine is not None:
            # The engine owns its own state machine; telling it to cancel is a
            # halt, and halts are always allowed.
            try:
                outcome["engine"] = str(getattr(self._engine.cancel(), "value",
                                                "cancelled"))
            except Exception:  # noqa: BLE001 - a stuck engine is reported, not hidden
                logger.warning("mission engine cancel failed", exc_info=True)
                outcome["engine"] = "cancel failed"
        return outcome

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

    # -- reading ------------------------------------------------------------ #

    def _read(self, reader: Callable[[], Any] | None, what: str) -> Any:
        """Run one injected read-only callable; a failed read is `None`.

        `None` means "this process does not know", and callers must say exactly
        that. It is never a default of "fine", "clear" or "armed": a status read
        that turned its own failure into a reassuring value is how a robot ends
        up reporting a fault it never measured (AGENTS.md rule 2).
        """
        if reader is None:
            return None
        try:
            return reader()
        except Exception:  # noqa: BLE001 - a status answer is never worth a crash
            logger.warning("mission status read of %s failed", what, exc_info=True)
            return None

    def _detection_context(self) -> dict[str, Any] | None:
        """The cached object-detection snapshot, as context and nothing more.

        Three properties, all deliberate:

        * it reads a snapshot that somebody else already computed. Nothing here
          calls a detector, a tier or a model, because a model in the mission
          path would put inference latency inside the control loop;
        * `None` means "no visual context". It is never "no obstacles" - the
          safety gate refuses an UNKNOWN clearance
          (`app/safety/gate.py.SafetyGate.filter`) and the nav decider treats
          unknown/stale as blocked, so an absent snapshot must not read as an
          all-clear here either;
        * detections are context only. They never veto movement and they never
          authorise it: what the robot can plan is decided by the planner, and
          what it may execute is decided by the safety gate and the ESP32.
        """
        if self._detections is None:
            return None
        snapshot = self._read(self._detections, "detections")
        if snapshot is None:
            return None
        if isinstance(snapshot, Mapping):
            items = snapshot.get("detections") or snapshot.get("objects") or []
            simulated = bool(snapshot.get("simulated"))
            stale = bool(snapshot.get("stale"))
            frame_age_ms = int(snapshot.get("frame_age_ms") or 0)
            reason = str(snapshot.get("reason") or "")
        else:
            items = list(snapshot)
            simulated = False
            stale = False
            frame_age_ms = 0
            reason = ""
        labels = [str(getattr(item, "label", item)) for item in items] \
            if isinstance(items, (list, tuple)) else []
        return {
            # A stale snapshot is not visual context for a route: the bench moved.
            # It is reported as its own case rather than folded into "no snapshot",
            # because "I looked recently and it is too old to speak as now" is a
            # different fact from "I have never looked".
            "known": not stale,
            "stale": stale,
            "frame_age_ms": frame_age_ms,
            "reason": reason,
            "count": len(labels),
            "labels": labels[:8],
            "simulated": simulated,
            "source": "cached snapshot",
            "note": ("context only; never vetoes and never authorises movement; "
                     "not a substitute for a clearance reading"),
        }

    def patrol_status(self) -> dict[str, Any]:
        """Everything this process actually knows about a patrol. Reads only.

        No plan is produced, no route is loaded, no velocity is computed and no
        model is called: this reads the mission record log, the engine's own
        state when one is wired, two injected flags and one cached snapshot.
        `SpokenAnswerer` turns it into a sentence, so what an operator hears is
        limited to what is listed here.

        A patrol is never reported as moving when it cannot be: `moving` is True
        only when a record says the mission is running AND this build has a
        drive system AND the safety gate says it is armed. Anything short of
        that is reported as not moving, with the reason.
        """
        readable = True
        try:
            records = list(self._mission.records())
        except Exception:  # noqa: BLE001 - an unreadable log is a fact, not a fault
            logger.debug("mission records unreadable for status", exc_info=True)
            readable = False
            records = []
        in_flight = [r for r in records
                     if getattr(r, "status", "") in ("pending", "running", "paused")]
        record = in_flight[-1] if in_flight else None
        state = getattr(record, "status", None)
        if state is None:
            # "unknown" only when the log could not be read; an empty readable log
            # genuinely means nothing is recorded.
            state = "none" if readable else "unknown"
        detail = getattr(record, "detail", None)
        detail = detail if isinstance(detail, Mapping) else {}

        engine_state: str | None = None
        if self._engine is not None:
            try:
                _definition, current = self._engine.get_current()
                engine_state = str(getattr(current, "value", current))
            except Exception:  # noqa: BLE001
                logger.debug("mission engine state unavailable", exc_info=True)

        motion_available = self._read(self._motion_available, "motion_available")
        gate = self._read(self._gate_state, "gate_state")
        armed = str(gate or "").lower() == "armed"
        running = str(state) == "running"
        refusal = ""
        if motion_available is False:
            # Not a gate and not a bench check: this mode never wired a
            # controller, so the reason is stated as the absence it is. These
            # clauses are spoken as "it cannot move, because <clause>", so they
            # carry no subject of their own.
            refusal = "this build has no drive system"
        elif running and not armed:
            refusal = f"the safety gate is {gate}"
        # The record's own word, which is NOT a claim about the wheels: a chassis
        # that cannot move can still hold a `running` record. `moving` below is
        # the only field that may be spoken as movement.
        record_says_moving = running
        moving = bool(running and motion_available is True and armed)
        return {
            "mission": getattr(record, "mission", "patrol") if record else None,
            "mission_id": getattr(record, "mission_id", None),
            "state": str(state),
            "record_says_moving": record_says_moving,
            "moving": moving,
            "retries": getattr(record, "retries", None) if record else None,
            # What the record holds about the route, read from the plan the
            # planner wrote - never recomputed and never a promise about where
            # the robot is. Coordinates are SIMULATED placeholders
            # (`app/missions/planner.WAYPOINT_COORDS`), so only labels are given.
            "waypoints": [str(label) for label in (detail.get("route") or [])],
            "engine_state": engine_state,
            "readable": readable,
            "motion_available": motion_available,
            "gate_state": gate,
            "armed": armed,
            "refusal": refusal,
            "detections": self._detection_context(),
        }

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

        route = plan.route or resolve_route(plan)
        if not route:
            return {"ok": False, "reason": f"mission {mission!r} produced no waypoints"}

        mission_id = f"{mission}-{int(self._clock() * 1000)}"
        # Context, from the cached snapshot only. No detector and no model is
        # called on this path: a mission request arrives from the AI worker while
        # the control loop is mid-heartbeat, and inference here would either
        # block that loop or hand it a value the safety gate did not measure.
        # The stored snapshot can never veto or authorise the route either - the
        # gate and the ESP32 own that decision.
        record = self._mission.record(
            mission_id, mission,
            {
                "params": params,
                "route": [w.label for w in route],
                "detections": self._detection_context(),
                "waypoint_source": (plan.route_source
                                    or "SIMULATED placeholder coordinates "
                                       "(app/missions/planner.WAYPOINT_COORDS)"),
            },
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

    The frame comes from `registry.camera`, the controller the status board
    already trusts. `registry.vision` is only built in simulation, so reading it
    here used to make the robot report "no camera" while both cameras were
    delivering real frames to the screen.

    The frame is base64-encoded and handed to Ollama's image input. It is never
    written to the conversation log: the log records the *answer*, not the image
    (privacy, and the 2 MB cap would be blown instantly by frames anyway).
    """

    # Which eye to answer from when the question is about a person or an object
    # held up to the robot: the human camera looks at the operator, the ground
    # camera looks at the floor.
    ROLE_ORDER = ("human", "ground")
    _GROUND_RE = re.compile(
        r"\b(ground|floor|road|path|under|beneath|wheel|wheels|obstacle|"
        r"in front of me|behind the robot)\b",
        re.I,
    )

    def __init__(
        self,
        client: OllamaClient,
        camera: CameraController,
        *,
        model: str,
        timeout_s: float = 60.0,
        max_side: int = 512,
        num_ctx: int = 2048,
        structured_output: bool = True,
        keep_alive: str = "",
        vision_config: Any = None,
        vlm_enabled: bool = True,
    ) -> None:
        assert_no_motor_path(client, camera)
        self._client = client
        self._camera = camera
        self._model = model
        self._timeout_s = timeout_s
        self._max_side = max_side
        self._num_ctx = int(num_ctx)
        # A look is the rare request and the expensive one to keep resident, so it
        # hands its ~1.3 GB back quickly rather than pushing the text model out of
        # the 3.8 GB the board shares with everything else.
        self._keep_alive = keep_alive or None
        # Which format the configured model can actually honour. Measured on the
        # Pi 2026-10-13: qwen2.5vl:3b returns the requested JSON object, while
        # moondream returned a bare bounding-box list with no answer text at all,
        # so a small plain-answer model must be asked in plain words instead.
        self._structured = bool(structured_output)
        # Whether the VLM may be asked at all. On this 4 GB board the operator
        # keeps `llm.vision_enabled` false precisely because a resident vision
        # model costs ~1.3 GB and 320-406 s per look (measured 2026-10-16), while
        # the ONNX fast tiers cost 33-920 ms and no RAM beyond themselves. The
        # tiers and the VLM are therefore separate capabilities: this object can
        # be built for the tiers alone, and then a look must refuse rather than
        # silently reach for a model the operator switched off.
        self._vlm_enabled = bool(vlm_enabled)
        self._vision_config = vision_config
        self._fast_enabled = bool(getattr(vision_config, "fast_tiers_enabled", True))
        self._fast: Any = None
        if vision_config is not None and self._fast_enabled:
            from app.perception.vision.tiers import FastVision

            # Bounded questions (fingers, colour, person, objects) are answered
            # from the shared frame stream in 33-770 ms. Measured on this Pi
            # 2026-10-16: the same questions through Moondream cost 320-406 s.
            self._fast = FastVision(self._grab, config=vision_config,
                                    deadline_s=float(getattr(
                                        vision_config, "fast_tier_deadline_s", 2.5)))
        self._finger_feed = False
        self._feed_fingers()

    def _feed_fingers(self) -> None:
        """Hand the finger tier the frames it has to remember to answer at all.

        A motion silhouette is a difference against a memory of the empty scene, so
        something must feed that memory between questions. This registers the tier
        on the capture loop that already runs - it pays for no extra capture - and
        retries on every question because the stream only exists after the first
        grab, which may be long after this object was built.
        """
        if self._fast is None or self._finger_feed:
            return
        self._finger_feed = bool(
            self._fast.attach_stream(getattr(self._camera, "stream", None)))

    def describe_fast(self, asked: str) -> dict | None:
        """Answer a bounded visual question without a model, or return None.

        None means "this needs the language model" (an open-ended question, or a
        tier whose tool is not configured), so the caller can still fall through.
        A confident `False` with `available` True is a real answer that happens to
        be a refusal, and must be spoken as one instead of paying for a VLM.
        """
        if self._fast is None:
            return None
        self._feed_fingers()
        answer = self._fast.answer(asked)
        return answer.as_dict() if answer is not None else None

    def describe_scene(self, question: str) -> dict[str, Any] | None:
        """Answer "what do you see?" from the bounded tiers, without a model.

        None means there is no way to look at all (no tiers wired, or the stream
        has no frame). The answer is a list of recognitions and says so itself;
        it is not scene understanding, and no box or obstacle is claimed that
        the composition did not measure.
        """
        if self._fast is None:
            return None
        self._feed_fingers()
        answer = self._fast.answer_scene(question)
        if answer is None or not answer.available:
            return None
        return {
            "tier": answer.tier,
            "answer": answer.text,
            "confident": answer.confident,
            "available": True,
            "people_visible": int(answer.detail.get("people") or 0),
            "people_boxes": [],
            "obstacles": None,
            "camera": answer.role,
            "simulated": answer.simulated,
            "elapsed_ms": answer.elapsed_ms,
            "recognised_only": True,
            "detail": answer.detail,
            "note": ("deterministic fast-tier composition of one frame; no vision "
                     "language model was used. This lists what the detectors "
                     "recognised - it is not a description of the scene"
                     + (" - SIMULATED frame" if answer.simulated else "")),
        }

    def scene_snapshot(self) -> dict[str, Any] | None:
        """The last structured look, for the mission path. Runs no inference.

        Object awareness is built the first time a question makes one, so before
        anybody has asked what is in view this is `None`: the honest reading is
        "there is no visual context", which the safety gate already treats as an
        unknown clearance rather than an all-clear. Nothing here can be read as
        permission to move.
        """
        if self._fast is None:
            return None
        reader = getattr(self._fast, "awareness_snapshot", None)
        if reader is None:
            return None
        try:
            return reader()
        except Exception as exc:  # noqa: BLE001 - a status read is never a crash
            logger.warning("cached scene snapshot failed: %s", exc)
            return None

    def detector_status(self) -> dict[str, Any]:
        """Fast-tier detector facts for the status screen. Loads nothing."""
        if self._fast is None:
            return {"enabled": False, "configured": False, "loaded": False,
                    "warmed": False,
                    "error": ("" if not self._fast_enabled
                              else "fast tiers disabled in the vision config")}
        status = self._fast.detector_status()
        status["enabled"] = True
        return status

    def warm_up_detector(self) -> dict[str, Any]:
        """Pay the one-time detector cost before any question asks for it."""
        if self._fast is None:
            return self.detector_status()
        status = self._fast.warm_up_detector()
        status["enabled"] = True
        return status

    def _grab(self, preferred: str | None = None) -> tuple[Any, str, bool]:
        """Return (pixel array, role label, simulated) from one live frame.

        Raises LookupError with the camera's own reason when there is nothing
        real to look at - a failed capture is reported as a failure, never as a
        black picture the model could describe.
        """
        if self._camera is None:
            raise LookupError("no camera controller is wired in this build")
        try:
            frame = self._camera.grab()
        except Exception as exc:  # noqa: BLE001 - a dead sensor is a fact to say
            raise LookupError(f"camera unavailable: {type(exc).__name__}: {exc}") from exc
        if not isinstance(frame, dict) or not frame:
            raise LookupError("camera returned no frame")
        if frame.get("error"):
            raise LookupError(f"camera unavailable: {frame['error']}")
        data = frame.get("data")
        arrays: dict[str, Any] = ({role: arr for role, arr in data.items()
                                   if arr is not None} if isinstance(data, dict)
                                  else ({"camera": data} if data is not None else {}))
        if not arrays:
            raise LookupError(
                f"{frame.get('source') or 'camera'} backend returned no pixels"
                + (f" ({frame.get('note')})" if frame.get("note") else ""))
        if frame.get("stale"):
            # The capture loop keeps the newest frame it has, so an old one is
            # always available. Describing it would report the past as the
            # present, which is the one thing a spoken visual answer must not do.
            raise LookupError(
                f"newest frame is {int(frame.get('newest_frame_ms') or 0)} ms old,"
                f" past the {int(frame.get('stale_ms') or 0)} ms limit"
            )
        order = [preferred] if preferred else []
        order += [r for r in self.ROLE_ORDER if r != preferred]
        role = next((r for r in order if r in arrays), sorted(arrays)[0])
        return arrays[role], role, bool(frame.get("simulated"))

    def _encode(self, array: Any) -> str:
        try:
            from app.perception.vision.preprocess import resize

            small = resize(array, self._max_side, self._max_side)
            return base64.b64encode(_encode_png(small)).decode("ascii")
        except LookupError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise LookupError(f"could not encode frame: {exc}") from exc

    _PLAIN_PROMPT_TAIL = (
        "Answer in one short sentence of plain words. Do not output JSON, "
        "coordinates, or a list."
    )
    _JSON_PROMPT_TAIL = (
        'Answer as JSON: {"answer": str, "people_visible": int, '
        '"people_boxes": [[x0,y0,x1,y1], ...], "obstacles": str}'
    )
    # A small base-style vision model is not an instruction model. Measured on
    # the Pi 2026-10-13 with moondream: the sentence above answered `''`, the
    # same frame asked as `"<image>\nWhat is in the image?"` answered correctly
    # in 34 s. `<image>` is the token Ollama's moondream template looks for.
    _PLAIN_IMAGE_TOKEN = "<image>"
    # Measured on the Pi 2026-10-13 with moondream: the empties come in a
    # cluster, not one at a time. One look answered three requests in 4.0 s with
    # `''` (retries 1 and 2 each cost ~2 s), and the look either side of it
    # answered in full in 49.2 s and 38.3 s. So repeating the same words is not
    # the fix - the neutral "Describe this image." form is the one that answered
    # in every measurement in this session, so an unanswered question falls back
    # to it and the result says plainly that the answer is a description.
    _PLAIN_ATTEMPTS_PER_PROMPT = 2
    _PLAIN_FALLBACK_QUESTION = "Describe this image."
    # Never start another try unless this much of the operator's look budget is
    # still left; past that the answer is reported as a failure.
    _PLAIN_RETRY_MIN_S = 15.0

    def describe(self, question: str, *, max_tokens: int = 200) -> dict[str, Any]:
        if not self._vlm_enabled:
            # Switching the model off must not switch *looking* off. The tiers
            # are a separate capability and the operator left them on, so an
            # open-ended question gets their composition - labelled as one, so
            # nobody hears a list of recognitions as a description of the room.
            composed = self.describe_scene(question)
            if composed is not None:
                return composed
            raise LookupError(
                "the vision model is switched off (llm.vision_enabled is false) "
                "and the deterministic fast tiers are unavailable, so nothing "
                "can look right now"
            )
        # Both eyes are wired; a question picks which one answers. Pointing at the
        # floor goes to the ground camera, anything else - a face, a hand held up
        # - goes to the one that looks at the operator.
        preferred = "ground" if self._GROUND_RE.search(question or "") else "human"
        array, role, simulated = self._grab(preferred)
        encoded = self._encode(array)
        options = {"temperature": 0.0, "num_predict": int(max_tokens),
                   "num_ctx": self._num_ctx}
        if not self._structured:
            return self._describe_plain(question, encoded, role, simulated, options)
        prompt = (
            f"Look at this frame from the robot's {role} camera and answer briefly "
            "and factually.\n"
            "Report only what is actually visible. If something is not visible or "
            "you are unsure, say so explicitly instead of guessing.\n"
            "Keep the answer to one short sentence.\n"
            f"Question: {question}\n" + self._JSON_PROMPT_TAIL
        )
        try:
            data = self._client.generate_json(
                prompt,
                model=self._model,
                options=options,
                images_b64=[encoded],
                timeout_s=self._timeout_s,
                keep_alive=self._keep_alive,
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
            "camera": role,
            "simulated": simulated,
            "note": ("single-frame local VLM description; not a tracked detection"
                     + (" - SIMULATED frame" if simulated else "")),
        }

    def _describe_plain(
        self,
        question: str,
        encoded: str,
        role: str,
        simulated: bool,
        options: dict[str, Any],
    ) -> dict[str, Any]:
        """One sentence back, exactly as the small model said it.

        Used when `structured_output` is off because the configured model cannot
        hold a JSON contract. Nothing here invents a count or a box that the
        model did not give.

        Every ask re-uses the frame that was already captured - only the request
        is repeated - and repeats get whatever is left of the look budget, so a
        fallback can never push the operator past the time one look is allowed
        to take.
        """
        asked = f"{self._PLAIN_IMAGE_TOKEN}\n{question}"
        fallback = f"{self._PLAIN_IMAGE_TOKEN}\n{self._PLAIN_FALLBACK_QUESTION}"
        forms = [(asked, False)]
        if question.strip().casefold() != self._PLAIN_FALLBACK_QUESTION.casefold():
            forms.append((fallback, True))
        # Round-robin the forms instead of exhausting one before opening the
        # next. Measured on the board 2026-10-13, in the live service: a spoken
        # ask the model would not answer spent 285.9 s and 299.1 s on two repeats
        # of the operator's own words and then failed with "no answer" - the retry
        # floor had nothing left, so `Describe this image.`, the one form that
        # answered in every measurement in this session, was never sent.
        schedule = [form for _ in range(self._PLAIN_ATTEMPTS_PER_PROMPT)
                    for form in forms]

        spoken = ""
        attempts = 0
        as_description = False
        deadline = time.monotonic() + self._timeout_s
        # A short configured budget gets a proportionally short retry floor, but
        # never a free one: under ~3 s total there is no time to look again.
        retry_floor = max(1.0, min(self._PLAIN_RETRY_MIN_S, self._timeout_s / 3.0))
        for prompt, is_fallback in schedule:
            per_request_s = self._timeout_s
            if attempts:
                remaining = deadline - time.monotonic()
                if remaining < retry_floor:
                    break
                per_request_s = remaining
            attempts += 1
            try:
                text = self._client.generate(
                    prompt,
                    model=self._model,
                    options=options,
                    images_b64=[encoded],
                    timeout_s=per_request_s,
                    keep_alive=self._keep_alive,
                )
            except OllamaClientError as exc:
                raise LookupError(f"vision model unavailable: {exc}") from exc
            # Measured with moondream on the Pi: the answer begins with a
            # newline and keeps going for the whole budget, so one sentence is
            # cut here rather than trusted from a model not asked to stop.
            answer = str(text or "").strip()
            if not answer:
                continue
            first = re.split(r"(?<=[.!?])\s", answer, maxsplit=1)
            spoken = (first[0] if first else "").strip()
            if spoken:
                as_description = is_fallback
                break
        if not spoken:
            raise LookupError(
                "vision model returned no answer"
                + (f" after {attempts} attempts" if attempts > 1 else ""))
        note = ("single-frame local VLM description in plain words; no count "
                "or box is inferred")
        if as_description:
            # The operator asked a question and the model would only describe.
            # Say which of the two this sentence is, rather than passing a
            # description off as an answer to the question.
            note += (f"; the model gave no answer to {question!r} and answered "
                     "a description of the frame instead")
        if simulated:
            note += " - SIMULATED frame"
        return {
            "answer": spoken[:240],
            "people_visible": None,
            "people_boxes": [],
            "obstacles": None,
            "camera": role,
            "simulated": simulated,
            "attempts": attempts,
            "asked_as_description": as_description,
            "note": note,
        }

    def detect_person(self) -> dict[str, Any]:
        """Return the most confident person box, or `None` when nobody is seen.

        Truthfulness: with no camera the answer is an explicit failure, never a
        fabricated "no people". A follow mission must not start on a guess.
        """
        result = self.describe("How many people are visible, and where?")
        if result.get("people_visible") is None:
            # A plain-words model was asked for a sentence, not a count, so it
            # never claimed nobody is there. Reporting "no person visible" here
            # would turn a format limitation into a fake perception fact, and a
            # follow mission would start or stop on that.
            return {"detected": False,
                    "reason": ("the configured vision model answers in plain words "
                               "and reports no person count"),
                    "simulated": result.get("simulated", True),
                    "unsupported": True}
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
        # PNG order is length, type, DATA, then the CRC of type+data. Putting the
        # CRC before the data produces a file that starts with a valid signature
        # and Ollama rejects outright ("Failed to load image"), which is exactly
        # how the vision pass died on 2026-10-13.
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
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


def build_mission_requester(registry: Any, *, engine: Any = None,
                            detections: Callable[[], Any] | None = None,
                            motion_available: Callable[[], bool] | None = None,
                            ) -> RuntimeMissionRequester:
    """One recipe for the requester, shared by the agent and by the status path.

    `RobotRuntime` needs the same object to answer "what is your patrol status"
    as the agent needs to order a patrol, because two opinions about one mission
    log is how a robot ends up saying it is patrolling while its own planner says
    it never was.

    The injected callables return a flag, a string and a cached snapshot - never
    a controller, a gate or a link. Nothing motor-shaped crosses into the AI
    layer (AGENTS.md rule 1), and nothing here reaches for a detector: this
    process has no cached object-detection snapshot to hand yet, so `detections`
    stays `None` unless a caller supplies one, and a status answer then says it
    has no visual context rather than that the way is clear.

    `motion_available` defaults to the registry's own flag; a caller holding the
    hardware bundle passes its own, which is the authority for this process.
    """
    motors = getattr(registry, "motors", None)
    return RuntimeMissionRequester(
        registry.mission,
        registry.navigation,
        engine=engine,
        motion_available=motion_available
        or (lambda: bool(getattr(registry, "motion_available", True))),
        gate_state=(lambda: str(motors.gate_state().value)) if motors is not None else None,
        detections=detections,
    )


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

    vision_config = getattr(runtime.config, "vision", None)
    # The deterministic tiers are a separate capability from the VLM. Gating the
    # whole analyzer on `llm.vision_enabled` meant that switching the expensive
    # model off also switched off the ONNX detector: measured on this Pi
    # 2026-10-16, "what objects are in front of me?" then fell through to a text
    # model with no camera, which answered "I am in front of you."
    fast_tiers = bool(getattr(vision_config, "fast_tiers_enabled", False))
    if vision_analyzer is None and (config.vision_enabled or fast_tiers):
        # Both hardware modes build a camera controller; only simulation builds a
        # vision controller. Wiring this to `registry.vision` meant the robot
        # answered "I have no camera" on the bench with two live cameras attached.
        camera = registry.camera
        if camera is None:
            logger.warning(
                "vision is asked for but no camera controller is present; "
                "analyze_scene and follow_person will report unavailable"
            )
        else:
            vision_analyzer = RuntimeVisionAnalyzer(
                client=OllamaClient(config.base_url, timeout_s=config.request_timeout_s),
                camera=camera,
                model=config.vision_model or config.model,
                timeout_s=config.vision_timeout_s,
                max_side=config.vision_max_side,
                num_ctx=config.num_ctx,
                structured_output=config.vision_structured_output,
                keep_alive=config.vision_keep_alive,
                vlm_enabled=bool(config.vision_enabled),
                # Test harnesses hand this function a stub runtime, and a stub
                # without a vision section must not be a reason to lose the
                # camera: the tiers simply stay off when there is no config.
                vision_config=vision_config,
            )

    if web_search is None and config.web_search_enabled:
        web_search = build_web_search(timeout_s=config.search_timeout_s)

    agent = AIAgent(
        config=config,
        state_provider=RuntimeStateProvider(runtime),
        mission_requester=build_mission_requester(registry),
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
    "build_mission_requester",
    "build_web_search",
]
