"""Application lifecycle: wires config, logging, mode, and component shutdown.

`RobotApplication` is the composition root for dev/simulation sessions. In
`hardware-test` mode the same class builds real backends via the hardware
factory; construction fails fast with a clear error if hardware is missing.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from app.config.loader import load_hardware_config, load_robot_config
from app.config.models import HardwareConfig, RobotConfig
from app.core.event_bus import EventBus
from app.core.modes import RobotMode, resolve_mode
from app.diagnostics.logging_setup import get_logger, setup_logging

if TYPE_CHECKING:
    from app.hardware.factory import HardwareBundle

logger = get_logger("lifecycle")


@dataclass
class RobotApplication:
    """Composition root. `start()` builds everything; `stop()` shuts down."""

    mode: RobotMode | None = None
    config: RobotConfig | None = None
    hardware_config: HardwareConfig | None = None
    bus: EventBus = field(default_factory=EventBus)
    hardware: HardwareBundle | None = None
    _started: bool = False

    def start(self) -> RobotApplication:
        if self._started:
            return self
        explicit_mode = self.mode.value if isinstance(self.mode, RobotMode) else self.mode

        config = self.config or load_robot_config()
        config.mode = (explicit_mode or config.mode).lower()

        hardware_config = self.hardware_config or load_hardware_config()

        # Single source of truth: explicit > $ROBOT_MODE > config > dev. The
        # hardware config is read first because `auto` has to probe the very node
        # the factory gates on, not a path guessed here.
        import os

        uart = hardware_config.controller.uart_port
        if explicit_mode:
            mode = resolve_mode(explicit_mode, esp32_path=uart)
        elif os.environ.get("ROBOT_MODE"):
            mode = resolve_mode(None, esp32_path=uart)
        else:
            mode = resolve_mode(config.mode, esp32_path=uart)
        config.mode = mode.value

        setup_logging(config.logging)
        self.mode = mode
        self.config = config
        self.hardware_config = hardware_config
        from app.hardware.factory import build_hardware

        self.hardware = build_hardware(config, hardware_config)
        self._started = True
        logger.info(
            "robot %s started mode=%s platform=%s backends=%s",
            config.robot_name,
            self.mode.value,
            config.platform,
            _backend_names(self.hardware),
        )
        return self

    def stop(self) -> None:
        if not self._started:
            return
        logger.info("robot stopping; motors halted via safety stop")
        if self.hardware is not None:
            self.hardware.safe_shutdown()
        self._started = False


def _backend_names(bundle: HardwareBundle | None) -> str:
    if bundle is None:
        return "none"
    return str(bundle)


def refresh_logging(root_logger: logging.Logger, config: RobotConfig) -> None:
    setup_logging(config.logging)


__all__ = ["RobotApplication", "refresh_logging"]
