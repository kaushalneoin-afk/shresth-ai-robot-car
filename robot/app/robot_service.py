"""Unified robot service integrating all subsystems.

Provides a single interface to the complete robot system with safe boot sequence.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Optional

from app.core.modes import RobotMode
from app.core.persistence import RobotStateStore
from app.diagnostics.doctor import Doctor
from app.main import RobotRuntime
from app.memory import RobotMemory
from app.missions.engine import MissionEngine
from app.network import NetworkManager
from app.navigation.knowledge import NavigationKnowledge
from app.voice import VoiceOrchestrator, create_mock_orchestrator

logger = logging.getLogger("robot.service")


@dataclass
class RobotService:
    """Unified robot service integrating all completed subsystems."""

    mode: RobotMode | None = None
    runtime: Optional[RobotRuntime] = None
    memory: Optional[RobotMemory] = None
    nav_knowledge: Optional[NavigationKnowledge] = None
    mission_engine: Optional[MissionEngine] = None
    network: Optional[NetworkManager] = None
    voice: Optional[VoiceOrchestrator] = None
    doctor: Optional[Doctor] = None
    _started: bool = False
    _ready: bool = False

    def start(self) -> "RobotService":
        """Boot the robot into a safe state. Never auto-moves motors."""
        if self._started:
            return self

        logger.info("Starting unified robot service...")
        logger.info("1. Initializing runtime (motors OFF, safety verified)...")
        self.runtime = RobotRuntime(mode=self.mode)
        self.runtime.start()

        logger.info("2. Initializing memory...")
        import os
        from app.config.loader import resolve_state_dir

        state_dir = resolve_state_dir()
        self.memory = RobotMemory(state_dir / "robot_memory.json")

        logger.info("3. Initializing navigation knowledge...")
        self.nav_knowledge = NavigationKnowledge(self.memory)

        logger.info("4. Initializing mission engine...")
        self.mission_engine = MissionEngine(memory=self.runtime.state_store)

        logger.info("5. Initializing network manager...")
        self.network = NetworkManager()

        logger.info("6. Initializing voice orchestrator...")
        self.voice = create_mock_orchestrator()

        logger.info("7. Initializing diagnostics...")
        self.doctor = Doctor()

        self._started = True
        self._ready = self.runtime.startup_ok
        logger.info(f"Robot boot complete. READY={self._ready}")
        return self

    def shutdown(self, clean: bool = True, reason: str = "shutdown") -> None:
        if not self._started:
            return
        logger.info(f"Shutting down: {reason}")
        if self.runtime:
            self.runtime.shutdown(clean=clean, reason=reason)
        self._started = False
        self._ready = False

    def is_ready(self) -> bool:
        return self._ready and self._started

    def get_status(self) -> dict[str, Any]:
        status = {
            "started": self._started,
            "ready": self._ready,
            "mode": self.mode.value if self.mode else "unknown",
        }
        if self.runtime:
            status["runtime_state"] = self.runtime.state.state.value
            status["simulated"] = self.runtime.hardware.simulated
        if self.network:
            status["network"] = self.network.get_status().to_dict()
        if self.mission_engine:
            status["current_mission"] = self.mission_engine.get_current()[1].value
        return status

    def run_doctor(self) -> str:
        if self.doctor:
            report = self.doctor.run()
            return report.summary()
        return "Doctor not initialized"
