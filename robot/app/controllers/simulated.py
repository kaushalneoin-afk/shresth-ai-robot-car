"""Simulated controllers for dev/simulation modes.

All values these controllers produce are `simulated` by construction (see
AGENTS.md truthfulness rule). The simulated ESP32 (`SimulatedEsp32`) is the
authoritative motor-ACK source in this mode; the HardwareBundle's
`MockMotorDriver` remains the low-level driver backend for direct-driver tests
and is available on `hardware.motors`.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable

from app.ai.intent import UserIntent
from app.ai.ollama_client import OllamaClient
from app.communication.link import Esp32LinkClient
from app.config.models import RobotConfig, VisionConfig
from app.controllers.interfaces import (
    AIController,
    AudioController,
    BatteryMonitor,
    CameraController,
    DisplayController,
    Esp32Controller,
    MissionController,
    MotorController,
    NavigationController,
    UltrasonicController,
    VisionController,
)
from app.core.command_arbiter import CommandArbiter, CommandPriority
from app.diagnostics.battery import BatteryHealth, BatterySample
from app.diagnostics.health_monitor import HealthReport
from app.hardware.base import BatteryMonitor as BatteryBackend
from app.hardware.base import Camera, UltrasonicArray, UltrasonicScan
from app.missions.memory import MissionMemory, MissionRecord
from app.missions.planner import MissionPlan, MissionPlanner
from app.navigation.engine import NavigationEngine
from app.navigation.models import NavResult, Waypoint
from app.navigation.obstacles import choose_avoid_action
from app.perception.vision.pipeline import VisionPipeline, build_pipeline
from app.safety.models import (
    GateDecision,
    GateState,
    LinearAngular,
    MotorCommand,
    SafetyContext,
)
from app.safety.service import MotorService

logger = logging.getLogger("robot.controllers.sim")

SafetyContextProvider = Callable[[], SafetyContext]


# --------------------------------------------------------------------------- #
# ESP32 (the link the gate talks to)
# --------------------------------------------------------------------------- #


class SimEsp32Controller(Esp32Controller):
    name = "sim-esp32"
    simulated = True

    def __init__(self, link: Esp32LinkClient) -> None:
        self.link = link
        self._last_heartbeat_ok = False

    def start(self) -> None:
        self.link.open()

    def stop(self) -> None:
        self.link.close()

    def ping(self) -> bool:
        return self.link.ping()

    def heartbeat_ok(self) -> bool:
        try:
            self.link.heartbeat()
            self._last_heartbeat_ok = True
        except Exception:  # noqa: BLE001 - heartbeat must never raise to callers
            self._last_heartbeat_ok = False
        return self._last_heartbeat_ok

    def read_battery_mv(self) -> int | None:
        return self.link.read_battery_mv()

    def read_sonar(self) -> dict:
        return self.link.read_sonar()

    def request_estop(self) -> None:
        self.link.request_estop()

    @property
    def last_motor(self) -> tuple[int, int, bool] | None:
        inner = getattr(self.link.link, "last_motor", None)
        return inner


# --------------------------------------------------------------------------- #
# Motors (velocity -> gate -> ESP32)
# --------------------------------------------------------------------------- #


class SimMotorController(MotorController):
    name = "sim-motor"
    simulated = True

    def __init__(
        self,
        config: RobotConfig,
        service: MotorService,
        context_provider: SafetyContextProvider | None = None,
        command_arbiter: CommandArbiter | None = None,
    ) -> None:
        self.config = config
        self.service = service
        self._provider = context_provider
        self._last_decision: GateDecision | None = None
        self.command_arbiter = command_arbiter
        # Command leases: one token per command source, not one token for the
        # whole controller. The same controller serves the operator hold, the
        # patrol stepper and roaming, and a single shared token meant ending
        # the operator's hold also released a lease it never owned (or kept
        # one it should have dropped) - so a source that had stopped driving
        # could still appear to be the authority.
        self._active_command_ids: dict[str, str] = {}

    def set_command_arbiter(self, arbiter: CommandArbiter | None) -> None:
        """Set the command arbiter. All subsequent movement commands route
        through it before reaching the safety gate."""
        self.command_arbiter = arbiter

    def _arbitrate(
        self, target: LinearAngular, source: str, priority: CommandPriority,
    ) -> str | None:
        """Submit one movement command to the arbiter.

        Returns None when the command may proceed (no arbiter configured, or
        the arbiter approved it), otherwise the rejection reason. An approved
        command's lease is remembered under its source so only that source can
        release it.
        """
        if self.command_arbiter is None:
            return None
        decision = self.command_arbiter.submit_command(
            source=source,
            command_type="move",
            priority=priority,
            target=target,
        )
        if not decision.approved:
            return decision.reason
        self._active_command_ids[source] = decision.command_id
        return None

    def _refuse(self, reason: str) -> GateDecision:
        decision = GateDecision(
            approved=False,
            command=MotorCommand.stop(source="command_arbiter"),
            reason=f"command rejected by arbiter: {reason}",
            state=self.service.gate.state,
        )
        self._last_decision = decision
        return decision

    def complete_active_command(self, source: str | None = None) -> None:
        """Release the arbiter lease held for `source` - or for every source
        when None, which is what a full halt means.

        Called when a movement hold ends, an E-stop fires, navigation stops,
        or any other event that releases motor ownership. After this, a new
        command source may acquire the arbiter.
        """
        if source is None:
            leases = list(self._active_command_ids.values())
            self._active_command_ids.clear()
        else:
            lease = self._active_command_ids.pop(source, None)
            leases = [lease] if lease is not None else []
        if self.command_arbiter is None:
            return
        for lease in leases:
            self.command_arbiter.complete_command(lease)

    def start(self) -> None:
        return None

    def set_velocity(
        self, target: LinearAngular, ctx: SafetyContext | None = None, dt: float = 0.1,
        *, source: str = "operator", priority: CommandPriority = CommandPriority.MOVE,
    ) -> GateDecision:
        if ctx is None and self._provider is not None:
            ctx = self._provider()
        ctx = ctx or SafetyContext()
        # Route through CommandArbiter before reaching the safety gate. The
        # command lease stays active while the caller's movement hold runs; it
        # is released by complete_active_command().
        rejection = self._arbitrate(target, source, priority)
        if rejection is not None:
            # Colliding source: do not reach the motor service at all, so a
            # lower-priority intent can never brake or overwrite the owner.
            return self._refuse(rejection)
        decision = self.service.request(target, ctx, dt=dt)
        self._last_decision = decision
        return decision

    def request(
        self, target: LinearAngular, ctx: SafetyContext, dt: float = 0.1,
        *, source: str = "navigation",
        priority: CommandPriority = CommandPriority.NAVIGATION,
    ) -> GateDecision:
        """Route through CommandArbiter before reaching MotorService."""
        rejection = self._arbitrate(target, source, priority)
        if rejection is not None:
            return self._refuse(rejection)
        decision = self.service.request(target, ctx, dt=dt)
        self._last_decision = decision
        return decision

    def stop(self) -> None:
        # A halt is unconditional and releases every lease: a stopped robot
        # has no command authority left to protect.
        self.complete_active_command()
        self.service.stop()

    def emergency_stop(self, source: str, reason: str) -> None:
        self.complete_active_command()
        if self.command_arbiter is not None:
            # Latch the arbiter itself, not just the gate: no movement command
            # may be accepted again until an operator clears the e-stop.
            self.command_arbiter.emergency_stop(f"{source}: {reason}")
        self.service.emergency_stop(source, reason)

    def clear_estop(self, source: str = "operator") -> bool:
        if self.command_arbiter is not None:
            self.command_arbiter.clear_emergency_stop()
        return self.service.clear_estop(source)

    def gate_state(self) -> GateState:
        return self.service.gate.state

    def disarm(self, reason: str) -> None:
        self.service.gate.disarm(reason)

    def last_decision(self) -> GateDecision | None:
        return self._last_decision


# --------------------------------------------------------------------------- #
# Perception controllers
# --------------------------------------------------------------------------- #


class SimUltrasonicController(UltrasonicController):
    name = "sim-ultrasonic"
    simulated = True

    def __init__(self, backend: UltrasonicArray) -> None:
        self.backend = backend

    def start(self) -> None:
        return None

    def stop(self) -> None:
        return None

    def scan(self) -> UltrasonicScan:
        return self.backend.scan()

    def front_clearance_cm(self) -> float | None:
        return self.backend.scan().front_clearance_cm()

    def rear_clearance_cm(self) -> float | None:
        return self.backend.scan().rear_clearance_cm()


class SimBatteryMonitor(BatteryMonitor):
    name = "sim-battery"
    simulated = True

    def __init__(self, backend: BatteryBackend, config: RobotConfig) -> None:
        self.backend = backend
        self.config = config
        self._last: BatterySample | None = None

    def start(self) -> None:
        return None

    def stop(self) -> None:
        return None

    def read_mv(self) -> int | None:
        return self.backend.read_mv()

    def health(self) -> BatteryHealth:
        self._last = BatterySample.classify(
            self.read_mv(),
            self.config.battery.low_voltage_mv,
            self.config.battery.critical_voltage_mv,
            plausible_min_mv=self.config.battery.plausible_min_mv,
            plausible_max_mv=self.config.battery.plausible_max_mv,
        )
        return self._last.health

    def ok(self) -> bool:
        return self.health() is BatteryHealth.OK


class SimCameraController(CameraController):
    name = "sim-camera"
    simulated = True

    def __init__(self, backend: Camera) -> None:
        self.backend = backend

    def start(self) -> None:
        return None

    def stop(self) -> None:
        return None

    def grab(self) -> dict:
        return self.backend.grab()

    def close(self) -> None:
        self.backend.close()


class SimVisionController(VisionController):
    """Structured perception over the vision pipeline (dev/simulation mode).

    Uses the simulated camera backend + simulated detector by construction.
    `perceive()` drives the pipeline for a single frame and returns the
    documented perception contract dict.
    """

    name = "sim-vision"
    simulated = True

    def __init__(
        self,
        pipeline: VisionPipeline | None = None,
        config: RobotConfig | None = None,
    ) -> None:
        self._config = config
        self.pipeline = pipeline or build_pipeline(
            config.vision if config else VisionConfig()
        )
        self._last: dict | None = None
        self._started = False

    def start(self) -> None:
        self._started = True

    def stop(self) -> None:
        self.pipeline.close()
        self._started = False

    def perceive(self) -> dict:
        if not self._started:
            self.start()
        frame = self.pipeline._grab()
        report = self.pipeline.process(frame)
        self._last = report.to_dict()
        return self._last

    def report(self) -> dict:
        return self._last or self.perceive()

    def health(self) -> dict:
        health = self.pipeline.health()
        return {
            "ok": health.ok,
            "fps": health.fps,
            "frames_captured": health.frames_captured,
            "frames_failed": health.frames_failed,
            "simulated": health.simulated,
        }

    def set_simulation(self, enabled: bool) -> None:
        # Simulation is always on for this controller; flag is a no-op that
        # keeps the interface explicit about what the data is.
        logger.info("SimVisionController is always simulated (enabled=%s)", enabled)


# --------------------------------------------------------------------------- #
# Audio / display
# --------------------------------------------------------------------------- #


class SimAudioController(AudioController):
    name = "sim-audio"
    simulated = True

    def start(self) -> None:
        return None

    def stop(self) -> None:
        return None

    def announce(self, text: str) -> None:
        logger.info("SIMULATED TTS: %s", text)
        return None

    def listen(self, timeout_s: float = 5.0) -> str | None:  # noqa: ARG002
        logger.info("SIMULATED ASR: no microphone present (returned None)")
        return None


class SimDisplayController(DisplayController):
    name = "sim-display"
    simulated = True

    def start(self) -> None:
        return None

    def stop(self) -> None:
        return None

    def show(self, text: str, level: str = "info") -> None:
        logger.info("SIMULATED DISPLAY [%s]: %s", level, text)
        return None

    def clear(self) -> None:
        logger.info("SIMULATED DISPLAY cleared")
        return None

    def render_report(self, report: HealthReport) -> None:
        self.show(
            f"battery={report.battery_mv}mV health={report.battery_health.value} "
            f"hw={'sim' if report.simulated else 'real'}",
            level="health",
        )


# --------------------------------------------------------------------------- #
# Navigation / missions / AI
# --------------------------------------------------------------------------- #


class SimNavigationController(NavigationController):
    name = "sim-navigation"
    simulated = True

    def __init__(
        self,
        config: RobotConfig,
        motor: MotorController,
        ultrasonic: UltrasonicController,
        clock=time.monotonic,
    ) -> None:
        self.config = config
        self.motor = motor
        self.ultrasonic = ultrasonic
        self.engine = NavigationEngine(config.navigation, motor, clock=clock)

    def start(self) -> None:
        return None

    def stop(self) -> None:
        self.motor.stop()

    def avoid_action(self) -> LinearAngular:
        return choose_avoid_action(self.ultrasonic.scan(), self.config.ultrasonic)

    def path_clear(self, direction: str) -> bool:
        """Whether that end is VERIFIED clear. Unknown is not clear.

        This used to answer True when the sonar returned None, because "no
        reading" felt like "nothing near". It is the one place in the chain that
        can turn a dead sensor into permission to move, and the ESP32 already
        holds the motors on that exact reading - so the Pi and the chip disagreed
        about the same blind channel, and the disagreement was resolved by the Pi
        planning a move the chip would refuse.
        """
        cfg = self.config.ultrasonic
        if direction == "front":
            clearance = self.ultrasonic.front_clearance_cm()
            return clearance is not None and clearance >= cfg.front_clearance_cm
        if direction == "rear":
            clearance = self.ultrasonic.rear_clearance_cm()
            return clearance is not None and clearance >= cfg.rear_clearance_cm
        return True  # lateral targets are decided per-scan by avoid_action()

    def drive(self, target: LinearAngular, ctx: SafetyContext | None = None) -> GateDecision:
        return self.motor.set_velocity(
            target, ctx, source="navigation", priority=CommandPriority.NAVIGATION,
        )

    # -- phase 5 autonomous navigation ------------------------------------- #

    def route(self, waypoints: list[Waypoint]) -> None:
        self.engine.load_route(waypoints)

    def has_route(self) -> bool:
        """A route is loaded and has waypoints left to drive.

        `done` (every waypoint reached) and the LOST/STUCK `reset()` both make
        this False, which is what lets the runtime stop scanning and command one
        final halt instead of standing on a finished mission forever.
        """
        return bool(self.engine.fsm.waypoints) and not self.engine.fsm.done

    def route_configured(self) -> bool:
        """Whether every loaded waypoint came from `navigation.patrol_route`.

        Read off the waypoints themselves rather than a flag, so a route that
        was assembled from the planner's placeholder coordinates - which are
        SIMULATED and were never measured on a floor - reports False and cannot
        be stepped, whichever loader put it here.
        """
        return bool(self.engine.fsm.waypoints) and all(
            w.source == "configured" for w in self.engine.fsm.waypoints
        )

    def tick(
        self,
        scan: UltrasonicScan | None = None,
        perception: dict | None = None,
        dt: float = 0.15,
    ) -> NavResult:
        if scan is None:
            scan = self.ultrasonic.scan()
        return self.engine.tick(scan, perception, dt=dt)


class SimMissionController(MissionController):
    name = "sim-mission"
    simulated = True

    def __init__(self, planner: MissionPlanner, memory: MissionMemory) -> None:
        self.planner = planner
        self.memory = memory

    def start(self) -> None:
        return None

    def stop(self) -> None:
        return None

    def plan(self, intent: UserIntent) -> MissionPlan:
        # The rule-based parser emits action="mission", target="patrol". Normalize
        # so callers can hand either form to the planner. `params` has to come too:
        # a search mission carries the word to look for there, and the planner
        # chooses `object-search` over a blind sweep from it.
        if intent.action == "mission" and intent.target:
            intent = UserIntent(action=intent.target, params=dict(intent.params),
                                text=intent.text)
        return self.planner.plan(intent)

    def record(self, mission_id: str, mission: str, detail: dict | None = None) -> MissionRecord:
        return self.memory.record(mission_id, mission, detail)

    def records(self) -> list[MissionRecord]:
        return self.memory.all()


class SimAIController(AIController):
    name = "sim-ai"
    simulated = True

    def __init__(
        self,
        intent_processor,
        ollama: OllamaClient | None = None,
        ollama_url: str = "http://localhost:11434",
        ollama_timeout_s: float = 5.0,
    ) -> None:
        self.intent_processor = intent_processor
        self.ollama = ollama or OllamaClient(ollama_url, ollama_timeout_s)

    def start(self) -> None:
        return None

    def stop(self) -> None:
        return None

    def understand(self, text: str) -> UserIntent:
        return self.intent_processor.parse(text)

    def generate(self, prompt: str, model: str = "", system: str | None = None) -> str:
        # TEXT ONLY. Re-parse any output through `understand` before acting.
        return self.ollama.generate(prompt, model=model, system=system)

    def llm_available(self) -> bool:
        return self.ollama.ping() is not None

    @property
    def available_models(self) -> list[str]:
        try:
            return self.ollama.list_models()
        except Exception:  # noqa: BLE001
            return []


__all__ = [
    "SimAIController",
    "SimAudioController",
    "SimBatteryMonitor",
    "SimCameraController",
    "SimDisplayController",
    "SimEsp32Controller",
    "SimMissionController",
    "SimMotorController",
    "SimNavigationController",
    "SimUltrasonicController",
    "SimVisionController",
]
