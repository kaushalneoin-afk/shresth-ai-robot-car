"""Controller registry: builds the full controller set for a mode.

`build_controllers` is the ONLY place that wires application controllers to
phase-0 services and backends. In dev/simulation it produces all-simulated
controllers over a shared simulated ESP32. In hardware-test it refuses to
construct anything real until devices are bench-verified (hardware phase),
so a developer can never accidentally drive hardware from the wrong mode.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from app.config.loader import resolve_state_dir
from app.config.models import HardwareConfig, RobotConfig
from app.controllers.interfaces import (
    AIController,
    AudioController,
    BatteryMonitor,
    CameraController,
    Controller,
    DisplayController,
    Esp32Controller,
    MissionController,
    MotorController,
    NavigationController,
    UltrasonicController,
    VisionController,
)
from app.controllers.simulated import (
    SimAIController,
    SimAudioController,
    SimBatteryMonitor,
    SimCameraController,
    SimDisplayController,
    SimEsp32Controller,
    SimMissionController,
    SimMotorController,
    SimNavigationController,
    SimUltrasonicController,
    SimVisionController,
)
from app.core.event_bus import EventBus
from app.core.modes import RobotMode
from app.diagnostics import get_logger
from app.hardware.base import HardwareUnavailableError
from app.hardware.factory import HardwareBundle
from app.safety.models import SafetyContext

logger = get_logger("controllers.registry")

_DEFAULT_STATE_DIR = resolve_state_dir()


@dataclass
class ControllerRegistry:
    """Every application controller plus the shared bus. Strict wiring."""

    motors: MotorController
    ultrasonic: UltrasonicController
    battery: BatteryMonitor
    camera: CameraController
    audio: AudioController
    display: DisplayController
    esp32: Esp32Controller
    navigation: NavigationController
    mission: MissionController
    ai: AIController
    vision: VisionController | None = None
    bus: EventBus = field(default_factory=EventBus)
    simulated: bool = True

    _controllers: list[Controller] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self._controllers = [
            self.motors,
            self.ultrasonic,
            self.battery,
            self.camera,
            self.audio,
            self.display,
            self.esp32,
            self.navigation,
            self.mission,
            self.ai,
        ]
        if self.vision is not None:
            self._controllers.append(self.vision)

    def start(self) -> ControllerRegistry:
        for controller in self._controllers:
            controller.start()
        logger.info("controller registry started (simulated=%s)", self.simulated)
        return self

    def stop(self) -> None:
        """Handlers stop in dependency order: non-motor handlers first, then
        the motor controller while the ESP32 link is still open (so the brake
        path can still reach the ESP32), and only LAST is the ESP32 link
        closed."""
        others = [
            c for c in reversed(self._controllers)
            if c is not self.motors and c is not self.esp32
        ]
        for controller in others:
            try:
                controller.stop()
            except Exception:  # noqa: BLE001 - best-effort shutdown
                logger.exception("controller %s failed to stop", controller.name)
        try:
            self.motors.stop()
        except Exception:  # noqa: BLE001
            logger.exception("motor controller failed to stop")
        try:
            self.esp32.stop()
        except Exception:  # noqa: BLE001
            logger.exception("esp32 controller failed to stop")

    def safe_shutdown(self) -> None:
        # Same order as stop(): non-motor handlers first, motors LAST so the
        # brake path can still reach the ESP32 while its link stays open.
        self.stop()

    def backends(self) -> dict[str, str]:
        return {c.name: ("sim" if c.simulated else "real") for c in self._controllers}

    def __str__(self) -> str:
        return f"simulated={self.simulated} backends={self.backends()}"


def _simulated_esp32_and_motor(
    config: RobotConfig, hardware: HardwareBundle
) -> tuple[SimEsp32Controller, SimMotorController, Callable[[], SafetyContext]]:
    """Wire the shared simulated ESP32 + gate + MotorService chain."""
    from app.communication.link import Esp32LinkClient, SimulatedEsp32
    from app.diagnostics.battery import BatteryHealth, BatterySample
    from app.safety.controller import DeterministicMotionController
    from app.safety.gate import SafetyGate
    from app.safety.service import MotorService

    sim_esp32 = SimulatedEsp32(battery_mv=7_800)
    sim_esp32.open()
    link = Esp32LinkClient(sim_esp32, retries=1)
    link.open()

    gate = SafetyGate(config)
    gate.arm()
    service = MotorService(DeterministicMotionController(config.motion, config.calibration),
                           gate, link)

    esp32_controller = SimEsp32Controller(link)

    def _context() -> SafetyContext:
        mv = hardware.battery.read_mv()
        sample = BatterySample.classify(mv, config.battery.low_voltage_mv,
                                        config.battery.critical_voltage_mv)
        scan = hardware.ultrasonic.scan()
        return SafetyContext(
            battery_ok=sample.health is BatteryHealth.OK and mv is not None,
            heartbeat_ok=esp32_controller.heartbeat_ok(),
            front_clearance_cm=scan.front_clearance_cm(),
            rear_clearance_cm=scan.rear_clearance_cm(),
            motion_required=True,
        )

    motor = SimMotorController(config, service, context_provider=_context)
    return esp32_controller, motor, _context


def build_controllers(
    config: RobotConfig,
    hardware_config: HardwareConfig,
    hardware: HardwareBundle,
    bus: EventBus | None = None,
    state_dir=_DEFAULT_STATE_DIR,
) -> ControllerRegistry:
    """Composition root. Simulated in dev/simulation; REFUSES real otherwise."""
    mode = RobotMode(config.mode)
    if mode.is_hardware:
        from app.hardware.real import require_hardware_host

        require_hardware_host("real controllers")
        raise HardwareUnavailableError(
            "real controllers are scaffolding for the hardware-test phase; "
            "construction is intentionally not implemented until the ESP32 "
            "firmware is flashed and bench-verified (UNVERIFIED)."
        )

    effective_bus = bus if bus is not None else EventBus()

    esp32, motor, _context = _simulated_esp32_and_motor(config, hardware)
    ultrasonic = SimUltrasonicController(hardware.ultrasonic)
    battery = SimBatteryMonitor(hardware.battery, config)
    camera = SimCameraController(hardware.camera) if hardware.camera else None
    audio = SimAudioController()
    display = SimDisplayController()
    navigation = SimNavigationController(config, motor, ultrasonic)
    vision = SimVisionController(config=config)

    from app.ai.intent import DEFAULT_INTENT_PROCESSOR
    from app.ai.ollama_client import OllamaClient
    from app.missions.memory import MissionMemory
    from app.missions.planner import MissionPlanner

    mission = SimMissionController(
        MissionPlanner(), MissionMemory(state_dir / "missions.json")
    )
    ai = SimAIController(DEFAULT_INTENT_PROCESSOR, ollama=OllamaClient(timeout_s=5.0))

    return ControllerRegistry(
        motors=motor,
        ultrasonic=ultrasonic,
        battery=battery,
        camera=camera,
        audio=audio,
        display=display,
        esp32=esp32,
        navigation=navigation,
        mission=mission,
        ai=ai,
        vision=vision,
        bus=effective_bus,
        simulated=True,
    )


__all__ = ["ControllerRegistry", "build_controllers"]
