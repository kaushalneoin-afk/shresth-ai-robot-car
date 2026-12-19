"""Controller registry: builds the full controller set for a mode.

`build_controllers` is the ONLY place that wires application controllers to
phase-0 services and backends. In dev/simulation it produces all-simulated
controllers over a shared simulated ESP32. In hardware-test it builds real
controllers over the single real ESP32 link created by the hardware factory;
construction fails fast (never fabricates values) if the devices are missing.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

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
    # False in vision-only: no controller was contacted, so no motion path
    # exists in this process. Kept separate from `simulated`, which would read
    # as "a mock chassis is standing in for the real one".
    motion_available: bool = True

    _controllers: list[Controller] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self._controllers = [
            self.motors,
            self.ultrasonic,
            self.battery,
            self.audio,
            self.display,
            self.esp32,
            self.navigation,
            self.mission,
            self.ai,
        ]
        if self.camera is not None:
            self._controllers.append(self.camera)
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
        # "absent" is the state that matters most on a bench: it tells the
        # operator the device was never contacted, which is neither "sim" (a mock
        # is answering) nor "real" (hardware is answering).
        return {c.name: ("absent" if not c.available
                         else "sim" if c.simulated else "real")
                for c in self._controllers}

    def __str__(self) -> str:
        return (f"simulated={self.simulated} motion_available={self.motion_available} "
                f"backends={self.backends()}")


def _simulated_esp32_and_motor(
    config: RobotConfig, hardware: HardwareBundle
) -> tuple[SimEsp32Controller, SimMotorController, Callable[[], SafetyContext]]:
    """Wire the shared simulated ESP32 + gate + MotorService chain."""
    from app.communication.link import Esp32LinkClient, SimulatedEsp32
    from app.diagnostics.battery import BatteryHealth, BatterySample
    from app.safety.controller import DeterministicMotionController
    from app.safety.gate import SafetyGate
    from app.safety.service import MotorService

    sim_esp32 = SimulatedEsp32(battery_mv=11_800)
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
                                        config.battery.critical_voltage_mv,
                                        plausible_min_mv=config.battery.plausible_min_mv,
                                        plausible_max_mv=config.battery.plausible_max_mv)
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


def _real_controllers(
    config: RobotConfig,
    hardware: HardwareBundle,
    bus: EventBus,
    state_dir: Path,
) -> ControllerRegistry:
    """Composition root for hardware-test mode: real backends over the real link.

    The ESP32 link is created once by the hardware factory and shared here by
    the esp32 controller, the motor service (heartbeat + MOTOR frames), the
    ultrasonic backend and the battery monitor. No raw frame path exists.
    """
    from app.hardware.real import require_hardware_host

    require_hardware_host("real controllers")

    from app.controllers.real import (
        RealBatteryMonitorController,
        RealCameraController,
        RealEsp32Controller,
        RealMotorController,
        RealUltrasonicController,
    )
    from app.diagnostics.battery import BatteryHealth, BatterySample
    from app.safety.controller import DeterministicMotionController
    from app.safety.gate import SafetyGate
    from app.safety.service import MotorService

    if hardware.link is None:
        raise HardwareUnavailableError(
            "hardware-test mode requires HardwareBundle.link (built by the "
            "hardware factory); the registry will not construct a second link."
        )
    link = hardware.link  # type: ignore[assignment]

    gate = SafetyGate(config)
    gate.arm()
    service = MotorService(
        DeterministicMotionController(config.motion, config.calibration),
        gate,
        link,
    )

    esp32 = RealEsp32Controller(link)

    def _context() -> SafetyContext:
        mv = hardware.battery.read_mv()
        sample = BatterySample.classify(
            mv, config.battery.low_voltage_mv, config.battery.critical_voltage_mv,
            plausible_min_mv=config.battery.plausible_min_mv,
            plausible_max_mv=config.battery.plausible_max_mv
        )
        scan = hardware.ultrasonic.scan()
        return SafetyContext(
            battery_ok=sample.health is BatteryHealth.OK and mv is not None,
            heartbeat_ok=esp32.heartbeat_ok(),
            front_clearance_cm=scan.front_clearance_cm(),
            rear_clearance_cm=scan.rear_clearance_cm(),
            motion_required=True,
        )

    motor = RealMotorController(config, service, context_provider=_context)
    ultrasonic = RealUltrasonicController(hardware.ultrasonic)
    battery = RealBatteryMonitorController(hardware.battery, config)
    camera = RealCameraController(hardware.camera) if hardware.camera else None
    navigation = SimNavigationController(config, motor, ultrasonic)

    from app.ai.intent import DEFAULT_INTENT_PROCESSOR
    from app.ai.ollama_client import OllamaClient
    from app.missions.memory import MissionMemory
    from app.missions.planner import MissionPlanner

    mission = SimMissionController(
        MissionPlanner(config.navigation), MissionMemory(state_dir / "missions.json")
    )
    ai = SimAIController(DEFAULT_INTENT_PROCESSOR, ollama=OllamaClient(timeout_s=5.0))

    return ControllerRegistry(
        motors=motor,
        ultrasonic=ultrasonic,
        battery=battery,
        camera=camera,
        audio=SimAudioController(),
        display=SimDisplayController(),
        esp32=esp32,
        navigation=navigation,
        mission=mission,
        ai=ai,
        vision=None,
        bus=bus,
        simulated=False,
    )


def _vision_only_controllers(
    config: RobotConfig,
    hardware: HardwareBundle,
    bus: EventBus,
    state_dir: Path,
) -> ControllerRegistry:
    """Composition root for vision-only: real camera and AI, no drive system.

    The camera controller is the same real one hardware-test uses, because the
    glass is genuinely there. Everything that would talk to the ESP32 is a
    `Disabled*` controller that refuses or reports unknown, so the mission
    planner, the voice path and the touchscreen all meet the same honest "no
    controller" answer. No simulated backend is constructed here: a mock battery
    or mock sonar would put invented numbers on the status screen, which is the
    exact thing AGENTS.md rule 2 forbids.

    Navigation and missions are `Disabled*` too, and that is the safety
    difference from the first version of this mode. Wiring the `Sim*` pair here
    meant a real planner still produced a real route and a real mission record,
    and the only thing standing between that and the wire was the gate's refusal
    - so a mis-worded request could be *planned* by a mode that has no chassis.
    The disabled pair refuses before a plan exists.
    """
    from app.controllers.disabled import (
        DisabledBatteryController,
        DisabledEsp32Controller,
        DisabledMissionController,
        DisabledMotorController,
        DisabledNavigationController,
        DisabledUltrasonicController,
    )
    from app.controllers.real import RealCameraController
    from app.hardware.real import require_hardware_host

    require_hardware_host("vision-only controllers")

    camera = RealCameraController(hardware.camera) if hardware.camera else None
    motor = DisabledMotorController()
    ultrasonic = DisabledUltrasonicController(hardware.ultrasonic)
    battery = DisabledBatteryController(hardware.battery)
    esp32 = DisabledEsp32Controller()
    navigation = DisabledNavigationController(motor)

    from app.ai.intent import DEFAULT_INTENT_PROCESSOR
    from app.ai.ollama_client import OllamaClient

    mission = DisabledMissionController()
    ai = SimAIController(DEFAULT_INTENT_PROCESSOR, ollama=OllamaClient(timeout_s=5.0))

    logger.warning(
        "vision-only controllers wired: camera=%s, motor/esp32/ultrasonic/battery "
        "absent (no ESP32 link). Motion is unavailable.",
        "RealCameraController" if camera else "off",
    )
    return ControllerRegistry(
        motors=motor,
        ultrasonic=ultrasonic,
        battery=battery,
        camera=camera,
        audio=SimAudioController(),
        display=SimDisplayController(),
        esp32=esp32,
        navigation=navigation,
        mission=mission,
        ai=ai,
        vision=None,
        bus=bus,
        simulated=False,
        motion_available=False,
    )


def build_controllers(
    config: RobotConfig,
    hardware_config: HardwareConfig,
    hardware: HardwareBundle,
    bus: EventBus | None = None,
    state_dir=_DEFAULT_STATE_DIR,
) -> ControllerRegistry:
    """Composition root. Simulated in dev/simulation; real in hardware-test."""
    mode = RobotMode(config.mode)
    effective_bus = bus if bus is not None else EventBus()
    if mode is RobotMode.VISION_ONLY:
        return _vision_only_controllers(config, hardware, effective_bus,
                                        Path(state_dir))
    if mode.is_hardware:
        from app.hardware.real import check_device

        check_device(hardware_config.controller.uart_port, "ESP32 serial link")
        return _real_controllers(config, hardware, effective_bus, Path(state_dir))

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
        MissionPlanner(config.navigation), MissionMemory(state_dir / "missions.json")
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
