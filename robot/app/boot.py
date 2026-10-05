"""Startup state machine and boot orchestration for SHRESTH AI appliance.

Manages the appliance-style boot sequence:
BOOTING → INITIALIZING → SAFETY_CHECK → HARDWARE_CHECK → SYSTEM_READY → AI_READY → FULL_READY

Ensures motors remain stopped until FULL_READY (at minimum SYSTEM_READY for UI),
safety checks are verified before enabling movement, and failures go to FAULT state.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any

from app.core.event_bus import EventBus
from app.core.state import RobotState, RobotStateMachine

logger = logging.getLogger("shresth.boot")


@dataclass
class BootTimings:
    """Boot timing measurements in seconds."""

    t0_start: float = 0.0
    t1_linux: float = 0.0
    t2_robot_started: float = 0.0
    t3_esp32: float = 0.0
    t4_safety: float = 0.0
    t5_ui: float = 0.0
    t6_system_ready: float = 0.0
    t7_ai_ready: float = 0.0
    t8_full_ready: float = 0.0

    def to_dict(self) -> dict[str, float]:
        return {
            "t0_start": self.t0_start,
            "t1_linux": self.t1_linux,
            "t2_robot_started": self.t2_robot_started,
            "t3_esp32": self.t3_esp32,
            "t4_safety": self.t4_safety,
            "t5_ui": self.t5_ui,
            "t6_system_ready": self.t6_system_ready,
            "t7_ai_ready": self.t7_ai_ready,
            "t8_full_ready": self.t8_full_ready,
        }


@dataclass
class BootStatus:
    """Current boot status with component states."""

    state: RobotState = RobotState.BOOTING
    esp32_ok: bool = False
    safety_ok: bool = False
    sensors_ok: bool = False
    cameras_ok: bool = False
    audio_ok: bool = False
    ai_ok: bool = False
    ui_visible: bool = False
    motors_stopped: bool = True
    movement_enabled: bool = False
    failures: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "state": self.state.value,
            "esp32_ok": self.esp32_ok,
            "safety_ok": self.safety_ok,
            "sensors_ok": self.sensors_ok,
            "cameras_ok": self.cameras_ok,
            "audio_ok": self.audio_ok,
            "ai_ok": self.ai_ok,
            "ui_visible": self.ui_visible,
            "motors_stopped": self.motors_stopped,
            "movement_enabled": self.movement_enabled,
            "failures": self.failures,
            "warnings": self.warnings,
            "details": self.details,
        }


class BootManager:
    """Manages appliance boot sequence for SHRESTH AI."""

    def __init__(self, bus: EventBus | None = None, state_machine: RobotStateMachine | None = None):
        self.bus = bus
        self.sm = state_machine or RobotStateMachine(bus)
        self.timings = BootTimings()
        self.status = BootStatus()
        self.timings.t0_start = time.time()

    @property
    def movement_allowed(self) -> bool:
        """Movement only allowed after FULL_READY or at least SYSTEM_READY with explicit safety."""
        return self.sm.state in (
            RobotState.FULL_READY,
            RobotState.AI_READY,
            RobotState.READY,
        ) and self.status.safety_ok and self.status.motors_stopped is False

    def start(self) -> None:
        """Begin boot sequence."""
        if self.sm.state == RobotState.BOOTING:
            self.timings.t2_robot_started = time.time()
            self.sm.transition(RobotState.INITIALIZING, "boot started")
            self.status.state = self.sm.state
            self._publish_status()

    def check_safety(self, esp32_ok: bool = True, watchdog_ok: bool = True,
                     motors_stopped: bool = True, estop_ok: bool = True) -> bool:
        """Perform safety checks."""
        self.sm.transition(RobotState.SAFETY_CHECK, "safety check")
        self.status.state = self.sm.state
        self.timings.t4_safety = time.time()

        self.status.esp32_ok = esp32_ok
        self.status.motors_stopped = motors_stopped

        safety_ok = esp32_ok and motors_stopped and estop_ok and watchdog_ok
        self.status.safety_ok = safety_ok

        if not safety_ok:
            self._record_failure("safety_check_failed", "Safety checks failed")
            self.sm.transition(RobotState.FAULT, "safety failed")
            self._publish_status()
            return False

        self._publish_status()
        return True

    def check_hardware(self, sensors_ok: bool = True, cameras_ok: bool = True,
                       audio_ok: bool = True) -> bool:
        """Perform hardware checks."""
        self.sm.transition(RobotState.HARDWARE_CHECK, "hardware check")
        self.status.state = self.sm.state

        self.status.sensors_ok = sensors_ok
        self.status.cameras_ok = cameras_ok
        self.status.audio_ok = audio_ok

        # Hardware checks are mostly non-critical for basic UI; cameras/audio may be missing
        if not sensors_ok:
            self._record_warning("sensors_degraded", "Sensor initialization degraded")
        if not cameras_ok:
            self._record_warning("camera_unavailable", "Camera unavailable")
        if not audio_ok:
            self._record_warning("audio_unavailable", "Audio unavailable")

        self._publish_status()
        return True

    def system_ready(self, ui_visible: bool = True) -> None:
        """System is ready for UI display."""
        self.sm.transition(RobotState.SYSTEM_READY, "system ready")
        self.status.state = self.sm.state
        self.timings.t5_ui = time.time() if ui_visible else self.timings.t5_ui
        self.timings.t6_system_ready = time.time()
        self.status.ui_visible = ui_visible
        self._publish_status()

    def ai_ready(self) -> None:
        """AI/Ollama is ready."""
        self.sm.transition(RobotState.AI_READY, "ai ready")
        self.status.state = self.sm.state
        self.timings.t7_ai_ready = time.time()
        self.status.ai_ok = True
        self._publish_status()

    def full_ready(self, movement_enabled: bool = False) -> None:
        """Full system ready."""
        self.sm.transition(RobotState.FULL_READY, "full ready")
        self.status.state = self.sm.state
        self.timings.t8_full_ready = time.time()
        self.status.movement_enabled = movement_enabled
        self._publish_status()

    def fail(self, reason: str) -> None:
        """Enter fault state."""
        self._record_failure("boot_failed", reason)
        try:
            self.sm.transition(RobotState.FAULT, reason)
        except Exception as exc:
            logger.error("Failed to transition to FAULT: %s", exc)
        self.status.state = RobotState.FAULT
        self._publish_status()

    def _record_failure(self, key: str, msg: str) -> None:
        self.status.failures.append(f"{key}: {msg}")
        logger.error("boot.failure.%s: %s", key, msg)

    def _record_warning(self, key: str, msg: str) -> None:
        self.status.warnings.append(f"{key}: {msg}")
        logger.warning("boot.warning.%s: %s", key, msg)

    def _publish_status(self) -> None:
        if self.bus:
            self.bus.publish("boot.status", self.status.to_dict())
            self.bus.publish("boot.timings", self.timings.to_dict())
            self.bus.publish("robot.boot.state", {"state": self.status.state.value})

__all__ = ["BootManager", "BootTimings", "BootStatus"]
