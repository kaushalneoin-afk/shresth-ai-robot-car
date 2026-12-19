"""Clean controller interfaces (Phase 1 abstraction layer).

These are the *application-level* controllers a feature teams against. They
sit on top of the phase-0 core (deterministic controller, safety gate, ESP32
link, simulation backends) and are the only layer mission/voice/web/AI code
may touch. Every implementation labels its data simulated vs real.

Interfaces here — in dependency order:
  Controller, MotorController, UltrasonicController, BatteryMonitor,
  CameraController, AudioController, DisplayController, Esp32Controller,
  NavigationController, MissionController, AIController
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from app.ai.intent import UserIntent
from app.core.command_arbiter import CommandArbiter, CommandPriority
from app.diagnostics.battery import BatteryHealth
from app.diagnostics.health_monitor import HealthReport
from app.hardware.base import UltrasonicScan
from app.missions import MissionPlan, MissionRecord
from app.navigation.models import NavResult, Waypoint
from app.safety.models import GateDecision, GateState, LinearAngular, SafetyContext


class Controller(ABC):
    """Common lifecycle for every application controller."""

    name: str = "controller"
    simulated: bool = True
    # False only when the device behind this controller was never contacted.
    # `simulated` cannot carry that meaning: a controller is either a mock or an
    # absent device, and showing an absent ESP32 as "simulated" would hide the
    # fact the operator actually needs (vision-only mode, 2026-10-16).
    available: bool = True

    @abstractmethod
    def start(self) -> None:
        raise NotImplementedError

    @abstractmethod
    def stop(self) -> None:
        raise NotImplementedError


class MotorController(Controller):
    """The ONLY entry point for velocity intent in the whole application.

    Velocity (m/s + rad/s) -> deterministic controller -> safety gate ->
    ESP32. There is deliberately no raw-duty or GPIO escape from this layer.

    All movement commands route through the CommandArbiter (when set) before
    reaching the safety gate, ensuring central command arbitration.
    """

    command_arbiter: CommandArbiter | None = None
    """Optional command arbiter. When set, all movement commands route through
    it before reaching the safety gate."""

    def set_command_arbiter(self, arbiter: CommandArbiter | None) -> None:
        """Attach (or detach) the central command arbiter.

        Declared on the interface so every mode - including the disabled
        controller in vision-only - can be wired by the runtime without the
        caller having to know which implementation it holds.
        """
        self.command_arbiter = arbiter

    def complete_active_command(self, source: str | None = None) -> None:
        """Release the arbitration lease held for `source` (all sources when
        None). A controller with no arbiter has nothing to release."""
        return None

    @abstractmethod
    def set_velocity(
        self, target: LinearAngular, ctx: SafetyContext | None = None, dt: float = 0.1,
        *, source: str = "operator", priority: CommandPriority = CommandPriority.MOVE,
    ) -> GateDecision:
        raise NotImplementedError

    @abstractmethod
    def stop(self) -> None:
        raise NotImplementedError

    @abstractmethod
    def emergency_stop(self, source: str, reason: str) -> None:
        raise NotImplementedError

    @abstractmethod
    def clear_estop(self, source: str = "operator") -> bool:
        """Re-arm the gate after an operator-verified e-stop recovery.

        Only ever called once the ESP32 has accepted a RESET frame and reported
        no live fault, so this can never arm a robot the chassis is still
        holding. It is an operator action; no AI surface reaches it.
        """
        raise NotImplementedError

    @abstractmethod
    def gate_state(self) -> GateState:
        raise NotImplementedError

    @abstractmethod
    def disarm(self, reason: str) -> None:
        """Put the safety gate back to DISARMED without latching an e-stop.

        The opposite of the guarded `clear_estop`: it can only take authority
        away, never grant it. Used when the operator declares the drive system
        not ready, so the robot genuinely cannot move rather than merely
        choosing not to.
        """
        raise NotImplementedError

    @abstractmethod
    def last_decision(self) -> GateDecision | None:
        raise NotImplementedError


class UltrasonicController(Controller):
    """Sonar array as a controller: scans and clearance helpers."""

    @abstractmethod
    def scan(self) -> UltrasonicScan:
        raise NotImplementedError

    @abstractmethod
    def front_clearance_cm(self) -> float | None:
        raise NotImplementedError

    @abstractmethod
    def rear_clearance_cm(self) -> float | None:
        raise NotImplementedError


class BatteryMonitor(Controller):
    """Current battery state plus safety classification."""

    @abstractmethod
    def read_mv(self) -> int | None:
        raise NotImplementedError

    @abstractmethod
    def health(self) -> BatteryHealth:
        raise NotImplementedError

    @abstractmethod
    def ok(self) -> bool:
        """True only when the battery is safely above every threshold."""
        raise NotImplementedError


class CameraController(Controller):
    @abstractmethod
    def grab(self) -> dict:
        raise NotImplementedError

    @abstractmethod
    def close(self) -> None:
        raise NotImplementedError


class VisionController(Controller):
    """Production vision: structured perception reports, never motor intent.

    The pipeline behind this controller is capture/detect/track/count/scene.
    Everything it produces carries an explicit simulated flag. It is
    deliberately separate from MotorController — perception never moves motors.
    """

    @abstractmethod
    def perceive(self) -> dict:
        """One PerceptionReport as its documented dict contract."""
        raise NotImplementedError

    @abstractmethod
    def report(self) -> dict:
        """Current structured perception report (same contract as perceive)."""
        raise NotImplementedError

    @abstractmethod
    def health(self) -> dict:
        raise NotImplementedError

    @abstractmethod
    def set_simulation(self, enabled: bool) -> None:
        raise NotImplementedError


class AudioController(Controller):
    """TTS/ASR boundaries. Language only — never motion."""

    @abstractmethod
    def announce(self, text: str) -> None:
        raise NotImplementedError

    @abstractmethod
    def listen(self, timeout_s: float = 5.0) -> str | None:
        """Transcribed text or None when nothing understood."""
        raise NotImplementedError


class DisplayController(Controller):
    @abstractmethod
    def show(self, text: str, level: str = "info") -> None:
        raise NotImplementedError

    @abstractmethod
    def clear(self) -> None:
        raise NotImplementedError

    @abstractmethod
    def render_report(self, report: HealthReport) -> None:
        raise NotImplementedError


class Esp32Controller(Controller):
    """The ESP32 link from the application layer. No raw frames escape here."""

    @abstractmethod
    def ping(self) -> bool:
        raise NotImplementedError

    @abstractmethod
    def heartbeat_ok(self) -> bool:
        raise NotImplementedError

    @abstractmethod
    def read_battery_mv(self) -> int | None:
        """Pack voltage in mV, or None when the ESP32 reports it unmeasurable."""
        raise NotImplementedError

    @abstractmethod
    def read_sonar(self) -> dict:
        raise NotImplementedError

    @abstractmethod
    def request_estop(self) -> None:
        raise NotImplementedError


class NavigationController(Controller):
    """Deterministic avoidance and primitives; plans intents, never duties."""

    @abstractmethod
    def avoid_action(self) -> LinearAngular:
        raise NotImplementedError

    @abstractmethod
    def path_clear(self, direction: str) -> bool:
        raise NotImplementedError

    @abstractmethod
    def drive(self, target: LinearAngular, ctx: SafetyContext | None = None) -> GateDecision:
        raise NotImplementedError

    @abstractmethod
    def route(self, waypoints: list[Waypoint]) -> None:
        """Load an ordered waypoint route (phase 5 autonomous navigation)."""
        raise NotImplementedError

    @abstractmethod
    def tick(
        self,
        scan: UltrasonicScan | None = None,
        perception: dict | None = None,
        dt: float = 0.15,
    ) -> NavResult:
        """Run one navigation decision cycle (velocity intent via gates)."""
        raise NotImplementedError

    def has_route(self) -> bool:
        """Whether an ordered route is loaded and still worth stepping.

        The runtime asks this before every patrol cycle so a robot with no
        mission does not spend its serial budget scanning four sonars for a
        decision it will not drive. Default False: a controller that cannot say
        is a controller that must not be stepped.
        """
        return False

    def route_configured(self) -> bool:
        """Whether the loaded route is the operator's own map, in metres somebody
        measured.

        Default False for the same reason `has_route` defaults False: unknown
        provenance must not be driven. The planner ships placeholder waypoint
        coordinates that are SIMULATED, and both route loaders - the voice
        mission path and the AI agent's tool - can hand them over, so the runtime
        asks this before it steps and unloads a route it cannot vouch for.
        """
        return False


class MissionController(Controller):
    """Structured intent -> plan, plus persistent mission records."""

    @abstractmethod
    def plan(self, intent: UserIntent) -> MissionPlan:
        raise NotImplementedError

    @abstractmethod
    def record(self, mission_id: str, mission: str, detail: dict | None = None) -> MissionRecord:
        raise NotImplementedError

    @abstractmethod
    def records(self) -> list[MissionRecord]:
        raise NotImplementedError


class AIController(Controller):
    """AI layer: TEXT ONLY. It can never emit motor values (see AGENTS.md)."""

    @abstractmethod
    def understand(self, text: str) -> UserIntent:
        raise NotImplementedError

    @abstractmethod
    def generate(self, prompt: str, model: str = "", system: str | None = None) -> str:
        raise NotImplementedError

    @abstractmethod
    def llm_available(self) -> bool:
        raise NotImplementedError


__all__ = [
    "AIController",
    "AudioController",
    "BatteryMonitor",
    "CameraController",
    "Controller",
    "DisplayController",
    "Esp32Controller",
    "MissionController",
    "MotorController",
    "NavigationController",
    "UltrasonicController",
    "VisionController",
]
