"""SHRESTH AI CORE — Module Registry.

Wraps existing SHRESTH AI module implementations as ManagedModule instances
so the central supervisor owns their lifecycle. Existing implementations are
preserved; no duplicate implementations are created.

Each wrapper delegates to the real implementation while exposing the
ManagedModule interface (do_start, do_stop, do_health_check).

Wrappers accept existing instances constructed by RobotRuntime so that no
duplicate voice listeners, safety gates, motor links, or roaming controllers
are created. The Supervisor manages lifecycle only; it does not create
subsystem instances.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from app.core.event_bus import EventBus
from app.core.managed_module import ManagedModule, ModuleInfo, ModuleState

logger = logging.getLogger("shresth.core.module_registry")


# --------------------------------------------------------------------------- #
# Voice module wrapper
# --------------------------------------------------------------------------- #

class VoiceModule(ManagedModule):
    """Wraps an existing app.voice.service.VoiceService as a managed module.

    The VoiceService is created by RobotRuntime._init_voice(). This wrapper
    only manages its lifecycle through the Supervisor.
    """

    def __init__(self, bus: EventBus | None = None, service: Any = None) -> None:
        info = ModuleInfo(
            name="voice",
            display_name="Voice Engine",
            description="Microphone, STT, TTS, and voice command processing",
            category="perception",
            dependencies=[],
            hardware_resources=["microphone", "speaker"],
        )
        super().__init__(info, bus)
        self._service = service

    def do_start(self) -> None:
        """VoiceService is already started by RobotRuntime; mark as running."""
        if self._service is None:
            raise RuntimeError("voice module has no VoiceService instance")
        if not self._service.running:
            raise RuntimeError("voice service is not running")
        self.set_state(ModuleState.RUNNING, "voice service already running")
        self.info.initialized_at = time.monotonic()

    def do_stop(self) -> None:
        if self._service is not None:
            try:
                self._service.stop()
            except Exception as exc:  # noqa: BLE001
                logger.warning("voice module stop error: %s", exc)
            self._service = None

    def do_health_check(self) -> bool:
        return self._service is not None and self._service.running


# --------------------------------------------------------------------------- #
# Vision module wrapper
# --------------------------------------------------------------------------- #

class VisionModule(ManagedModule):
    """Wraps computer vision perception as a managed module.

    Vision is started by RobotRuntime through the controller registry.
    This wrapper manages its lifecycle.
    """

    def __init__(self, bus: EventBus | None = None, controller: Any = None) -> None:
        info = ModuleInfo(
            name="vision",
            display_name="Computer Vision",
            description="Camera capture, object detection, face recognition",
            category="perception",
            dependencies=[],
            hardware_resources=["camera"],
        )
        super().__init__(info, bus)
        self._controller = controller

    def do_start(self) -> None:
        if self._controller is None:
            raise RuntimeError("vision module has no controller instance")
        self.set_state(ModuleState.RUNNING, "vision module started")
        self.info.initialized_at = time.monotonic()

    def do_stop(self) -> None:
        self._controller = None
        # Base class ManagedModule.stop() handles the STOPPING -> STOPPED
        # transition. Do not call set_state(STOPPED) here.

    def do_health_check(self) -> bool:
        return self._controller is not None


# --------------------------------------------------------------------------- #
# Autonomous Drive module wrapper
# --------------------------------------------------------------------------- #

class DriveModule(ManagedModule):
    """Wraps app.navigation.roaming.RoamingController as a managed module.

    The RoamingController is created and started by RobotRuntime.
    This wrapper manages its lifecycle through the Supervisor.
    """

    def __init__(
        self, bus: EventBus | None = None, controller: Any = None
    ) -> None:
        info = ModuleInfo(
            name="drive",
            display_name="Autonomous Drive",
            description="Autonomous roaming, obstacle avoidance, navigation",
            category="motion",
            dependencies=["motor", "safety"],
            hardware_resources=["esp32", "motors"],
        )
        super().__init__(info, bus)
        self._controller = controller

    def do_start(self) -> None:
        """RoamingController is already started by RobotRuntime; mark as running."""
        if self._controller is None:
            raise RuntimeError("drive module has no RoamingController instance")
        if not self._controller.is_active():
            raise RuntimeError("drive controller is not running")
        self.set_state(ModuleState.RUNNING, "drive module already running")
        self.info.initialized_at = time.monotonic()

    def do_stop(self) -> None:
        # DriveModule does NOT stop the motor controller directly. The
        # MotorModule owns the motor link and will stop it. This prevents
        # duplicate brake frames being sent to the ESP32.
        self._controller = None

    def do_health_check(self) -> bool:
        return self._controller is not None


# --------------------------------------------------------------------------- #
# Motor Controller Communication wrapper
# --------------------------------------------------------------------------- #

class MotorModule(ManagedModule):
    """Wraps ESP32 motor communication as a managed module.

    The MotorController (RealMotorController wrapping MotorService) is created
    by build_controllers() in RobotRuntime. This wrapper manages its lifecycle.
    """

    def __init__(
        self,
        bus: EventBus | None = None,
        controller: Any = None,
        link: Any = None,
    ) -> None:
        info = ModuleInfo(
            name="motor",
            display_name="Motor Controller",
            description="ESP32 serial link, BTS7960 motor driver communication",
            category="hardware",
            dependencies=["safety"],
            hardware_resources=["esp32", "motors"],
        )
        super().__init__(info, bus)
        self._controller = controller
        self._link = link

    def do_start(self) -> None:
        """Motor controller link is already established by build_controllers."""
        self.set_state(ModuleState.RUNNING, "motor link ready")
        self.info.initialized_at = time.monotonic()

    def do_stop(self) -> None:
        if self._controller is not None:
            try:
                self._controller.stop()
            except Exception as exc:  # noqa: BLE001
                logger.warning("motor module stop error: %s", exc)
        if self._link is not None:
            try:
                self._link.close()
            except Exception as exc:  # noqa: BLE001
                logger.warning("motor link close error: %s", exc)
        self._controller = None
        self._link = None
        # Base class ManagedModule.stop() handles the STOPPING -> STOPPED
        # transition. Do not call set_state(STOPPED) here.

    def do_health_check(self) -> bool:
        return self._controller is not None


# --------------------------------------------------------------------------- #
# Navigation Engine wrapper
# --------------------------------------------------------------------------- #

class NavigationModule(ManagedModule):
    """Wraps the navigation engine as a managed module."""

    def __init__(self, bus: EventBus | None = None, controller: Any = None) -> None:
        info = ModuleInfo(
            name="navigation",
            display_name="Navigation Engine",
            description="Path planning, waypoint navigation, route following",
            category="motion",
            dependencies=["drive", "safety"],
            hardware_resources=["esp32"],
        )
        super().__init__(info, bus)
        self._controller = controller

    def do_start(self) -> None:
        if self._controller is None:
            raise RuntimeError("navigation module has no controller instance")
        self.set_state(ModuleState.RUNNING, "navigation engine started")
        self.info.initialized_at = time.monotonic()

    def do_stop(self) -> None:
        self._controller = None
        # Base class ManagedModule.stop() handles the STOPPING -> STOPPED
        # transition. Do not call set_state(STOPPED) here.

    def do_health_check(self) -> bool:
        return True


# --------------------------------------------------------------------------- #
# AI Decision Engine wrapper
# --------------------------------------------------------------------------- #

class AIModule(ManagedModule):
    """Wraps the AI agent as a managed module."""

    def __init__(self, bus: EventBus | None = None, agent: Any = None) -> None:
        info = ModuleInfo(
            name="ai",
            display_name="AI Decision Engine",
            description="LLM-based advisory agent, conversation, mission planning",
            category="cognition",
            dependencies=[],
            hardware_resources=[],
        )
        super().__init__(info, bus)
        self._agent = agent

    def do_start(self) -> None:
        if self._agent is None:
            raise RuntimeError("AI module has no agent instance")
        self.set_state(ModuleState.RUNNING, "AI engine started")
        self.info.initialized_at = time.monotonic()

    def do_stop(self) -> None:
        self._agent = None
        # Base class ManagedModule.stop() handles the STOPPING -> STOPPED
        # transition. Do not call set_state(STOPPED) here.

    def do_health_check(self) -> bool:
        return True


# --------------------------------------------------------------------------- #
# STT (Speech Recognition) wrapper
# --------------------------------------------------------------------------- #

class STTModule(ManagedModule):
    """Wraps speech-to-text as a managed module."""

    def __init__(self, bus: EventBus | None = None) -> None:
        info = ModuleInfo(
            name="stt",
            display_name="Speech Recognition",
            description="Vosk speech-to-text engine",
            category="perception",
            dependencies=["voice"],
            hardware_resources=["microphone"],
        )
        super().__init__(info, bus)

    def do_start(self) -> None:
        self.set_state(ModuleState.RUNNING, "STT started")
        self.info.initialized_at = time.monotonic()

    def do_stop(self) -> None:
        # Base class ManagedModule.stop() handles the STOPPING -> STOPPED
        # transition. Do not call set_state(STOPPED) here.
        pass

    def do_health_check(self) -> bool:
        return True


# --------------------------------------------------------------------------- #
# TTS wrapper
# --------------------------------------------------------------------------- #

class TTSModule(ManagedModule):
    """Wraps text-to-speech as a managed module."""

    def __init__(self, bus: EventBus | None = None) -> None:
        info = ModuleInfo(
            name="tts",
            display_name="Text-to-Speech",
            description="eSpeak-ng / Sarvam Bulbul TTS",
            category="perception",
            dependencies=["voice"],
            hardware_resources=["speaker"],
        )
        super().__init__(info, bus)

    def do_start(self) -> None:
        self.set_state(ModuleState.RUNNING, "TTS started")
        self.info.initialized_at = time.monotonic()

    def do_stop(self) -> None:
        # Base class ManagedModule.stop() handles the STOPPING -> STOPPED
        # transition. Do not call set_state(STOPPED) here.
        pass

    def do_health_check(self) -> bool:
        return True


# --------------------------------------------------------------------------- #
# Camera Manager wrapper
# --------------------------------------------------------------------------- #

class CameraModule(ManagedModule):
    """Wraps camera management as a managed module."""

    def __init__(self, bus: EventBus | None = None, controller: Any = None) -> None:
        info = ModuleInfo(
            name="camera",
            display_name="Camera Manager",
            description="Camera capture, frame streaming, face greeting",
            category="perception",
            dependencies=[],
            hardware_resources=["camera"],
        )
        super().__init__(info, bus)
        self._controller = controller

    def do_start(self) -> None:
        if self._controller is None:
            raise RuntimeError("camera module has no controller instance")
        self.set_state(ModuleState.RUNNING, "camera manager started")
        self.info.initialized_at = time.monotonic()

    def do_stop(self) -> None:
        self._controller = None
        # Base class ManagedModule.stop() handles the STOPPING -> STOPPED
        # transition. Do not call set_state(STOPPED) here.

    def do_health_check(self) -> bool:
        return True


# --------------------------------------------------------------------------- #
# Audio Manager wrapper
# --------------------------------------------------------------------------- #

class AudioModule(ManagedModule):
    """Wraps audio management as a managed module."""

    def __init__(self, bus: EventBus | None = None, manager: Any = None) -> None:
        info = ModuleInfo(
            name="audio",
            display_name="Audio Manager",
            description="Audio device management, volume control, audio routing",
            category="hardware",
            dependencies=[],
            hardware_resources=["speaker", "microphone"],
        )
        super().__init__(info, bus)
        self._manager = manager

    def do_start(self) -> None:
        if self._manager is None:
            raise RuntimeError("audio module has no manager instance")
        self.set_state(ModuleState.RUNNING, "audio manager started")
        self.info.initialized_at = time.monotonic()

    def do_stop(self) -> None:
        # Base class ManagedModule.stop() handles the STOPPING -> STOPPED
        # transition. Do not call set_state(STOPPED) here.
        pass

    def do_health_check(self) -> bool:
        return True


# --------------------------------------------------------------------------- #
# Sensor Manager wrapper
# --------------------------------------------------------------------------- #

class SensorModule(ManagedModule):
    """Wraps ultrasonic sensor management as a managed module."""

    def __init__(self, bus: EventBus | None = None, array: Any = None) -> None:
        info = ModuleInfo(
            name="sensors",
            display_name="Sensor Manager",
            description="HC-SR04 ultrasonic array, front/left/center/right/rear",
            category="perception",
            dependencies=[],
            hardware_resources=["esp32"],
        )
        super().__init__(info, bus)
        self._array = array

    def do_start(self) -> None:
        if self._array is None:
            raise RuntimeError("sensor module has no ultrasonic array instance")
        self.set_state(ModuleState.RUNNING, "sensor manager started")
        self.info.initialized_at = time.monotonic()

    def do_stop(self) -> None:
        self._array = None
        # Base class ManagedModule.stop() handles the STOPPING -> STOPPED
        # transition. Do not call set_state(STOPPED) here.

    def do_health_check(self) -> bool:
        return True


# --------------------------------------------------------------------------- #
# Safety Manager wrapper
# --------------------------------------------------------------------------- #

class SafetyModule(ManagedModule):
    """Wraps the SafetyGate as a managed module.

    The SafetyGate is created and armed by build_controllers() in RobotRuntime.
    This wrapper manages its lifecycle through the Supervisor.
    """

    def __init__(self, bus: EventBus | None = None, gate: Any = None) -> None:
        info = ModuleInfo(
            name="safety",
            display_name="Safety Manager",
            description="SafetyGate, e-stop, motor veto, obstacle detection",
            category="system",
            dependencies=[],
            hardware_resources=["esp32"],
        )
        super().__init__(info, bus)
        self._gate = gate

    def do_start(self) -> None:
        """SafetyGate is already created and armed by build_controllers."""
        if self._gate is None:
            raise RuntimeError("safety module has no SafetyGate instance")
        self.set_state(ModuleState.RUNNING, "safety gate already armed")
        self.info.initialized_at = time.monotonic()

    def do_stop(self) -> None:
        if self._gate is not None:
            try:
                self._gate.disarm()
            except Exception as exc:  # noqa: BLE001
                logger.warning("safety module stop error: %s", exc)
        self._gate = None
        # Base class ManagedModule.stop() handles the STOPPING -> STOPPED
        # transition. Do not call set_state(STOPPED) here.

    def do_health_check(self) -> bool:
        return self._gate is not None


# --------------------------------------------------------------------------- #
# System Diagnostics wrapper
# --------------------------------------------------------------------------- #

class DiagnosticsModule(ManagedModule):
    """Wraps system diagnostics as a managed module."""

    def __init__(self, bus: EventBus | None = None, manager: Any = None) -> None:
        info = ModuleInfo(
            name="diagnostics",
            display_name="System Diagnostics",
            description="Health monitoring, crash reporting, persistent diagnostics",
            category="system",
            dependencies=[],
            hardware_resources=[],
        )
        super().__init__(info, bus)
        self._manager = manager

    def do_start(self) -> None:
        if self._manager is None:
            raise RuntimeError("diagnostics module has no manager instance")
        self.set_state(ModuleState.RUNNING, "diagnostics started")
        self.info.initialized_at = time.monotonic()

    def do_stop(self) -> None:
        # Base class ManagedModule.stop() handles the STOPPING -> STOPPED
        # transition. Do not call set_state(STOPPED) here.
        pass

    def do_health_check(self) -> bool:
        return True


# --------------------------------------------------------------------------- #
# Module factory
# --------------------------------------------------------------------------- #

_MODULE_CLASSES: dict[str, type[ManagedModule]] = {
    "voice": VoiceModule,
    "vision": VisionModule,
    "drive": DriveModule,
    "motor": MotorModule,
    "navigation": NavigationModule,
    "ai": AIModule,
    "stt": STTModule,
    "tts": TTSModule,
    "camera": CameraModule,
    "audio": AudioModule,
    "sensors": SensorModule,
    "safety": SafetyModule,
    "diagnostics": DiagnosticsModule,
}


def create_module(name: str, bus: EventBus | None = None, **kwargs: Any) -> ManagedModule:
    """Create a managed module by name with optional existing instance.

    Keyword arguments are passed to the module constructor as instance
    references (e.g., service=voice_service, gate=safety_gate).
    """
    cls = _MODULE_CLASSES.get(name)
    if cls is None:
        raise ValueError(f"unknown module: {name}")
    return cls(bus=bus, **kwargs)


def register_all_modules(
    supervisor: Any,
    bus: EventBus | None = None,
    instances: dict[str, Any] | None = None,
) -> None:
    """Create and register all standard modules with the supervisor.

    Modules are registered with appropriate auto_start and dependency settings.
    The supervisor's start_all() will start them in dependency order.

    `instances` maps module names to existing instances created by RobotRuntime.
    These are passed to the wrapper constructors so no duplicate subsystems
    are created.
    """
    from app.core.supervisor import Supervisor

    if not isinstance(supervisor, Supervisor):
        raise TypeError("supervisor must be a Supervisor instance")

    instances = instances or {}

    # Define module configurations: name -> {auto_start, restart_on_failure,
    # max_restarts, restart_backoff_s}
    module_configs = {
        "safety": {"auto_start": True, "restart_on_failure": True,
                   "max_restarts": 3, "restart_backoff_s": 2.0},
        "motor": {"auto_start": True, "restart_on_failure": True,
                  "max_restarts": 3, "restart_backoff_s": 2.0},
        "sensors": {"auto_start": True, "restart_on_failure": True,
                    "max_restarts": 3, "restart_backoff_s": 1.0},
        "audio": {"auto_start": True, "restart_on_failure": True,
                  "max_restarts": 3, "restart_backoff_s": 1.0},
        "camera": {"auto_start": True, "restart_on_failure": True,
                   "max_restarts": 3, "restart_backoff_s": 1.0},
        "stt": {"auto_start": True, "restart_on_failure": True,
                "max_restarts": 3, "restart_backoff_s": 1.0},
        "tts": {"auto_start": True, "restart_on_failure": True,
                "max_restarts": 3, "restart_backoff_s": 1.0},
        "voice": {"auto_start": True, "restart_on_failure": True,
                  "max_restarts": 3, "restart_backoff_s": 2.0},
        "vision": {"auto_start": True, "restart_on_failure": True,
                   "max_restarts": 3, "restart_backoff_s": 2.0},
        "ai": {"auto_start": False, "restart_on_failure": True,
               "max_restarts": 2, "restart_backoff_s": 5.0},
        "navigation": {"auto_start": True, "restart_on_failure": True,
                       "max_restarts": 3, "restart_backoff_s": 2.0},
        "drive": {"auto_start": True, "restart_on_failure": True,
                  "max_restarts": 3, "restart_backoff_s": 3.0},
        "diagnostics": {"auto_start": True, "restart_on_failure": True,
                        "max_restarts": 5, "restart_backoff_s": 1.0},
    }

    for name, cls in _MODULE_CLASSES.items():
        cfg = module_configs.get(name, {})
        # Pass existing instance if available
        kwargs = {}
        if name in instances:
            # Map module name to the keyword argument name used by the wrapper
            kwarg_map = {
                "voice": "service",
                "vision": "controller",
                "drive": "controller",
                "motor": "controller",
                "navigation": "controller",
                "ai": "agent",
                "camera": "controller",
                "sensors": "array",
                "safety": "gate",
            }
            kwarg_name = kwarg_map.get(name)
            if kwarg_name:
                kwargs[kwarg_name] = instances[name]
        module = cls(bus=bus, **kwargs)
        supervisor.register_module(
            module,
            auto_start=cfg.get("auto_start", True),
            restart_on_failure=cfg.get("restart_on_failure", True),
            max_restart_attempts=cfg.get("max_restarts", 3),
            restart_backoff_s=cfg.get("restart_backoff_s", 2.0),
        )


__all__ = [
    "VoiceModule",
    "VisionModule",
    "DriveModule",
    "MotorModule",
    "NavigationModule",
    "AIModule",
    "STTModule",
    "TTSModule",
    "CameraModule",
    "AudioModule",
    "SensorModule",
    "SafetyModule",
    "DiagnosticsModule",
    "create_module",
    "register_all_modules",
]
