"""Hardware factory: picks simulated or real backends based on the active mode.

The factory is the ONLY place allowed to construct backends. Rules:
- `dev` / `simulation` -> simulation backends (never hardware)
- `hardware-test` -> real backends; refuses to run unless the host + devices
  are present
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from app.config.models import HardwareConfig, RobotConfig
from app.core.modes import RobotMode
from app.diagnostics.logging_setup import get_logger
from app.hardware.base import (
    BatteryMonitor,
    Camera,
    MotorDriver,
    UltrasonicArray,
)
from app.hardware.simulation import (
    MockBatteryMonitor,
    MockCamera,
    MockMotorDriver,
    MockUltrasonicArray,
)

logger = get_logger("hardware.factory")


@dataclass
class HardwareBundle:
    """Handles to every active backend plus a labelled summary."""

    motors: MotorDriver
    ultrasonic: UltrasonicArray
    battery: BatteryMonitor
    camera: Camera | None
    simulated: bool
    names: dict[str, str] = field(default_factory=dict)
    link: object | None = None  # Esp32LinkClient shared with the controllers

    def safe_shutdown(self) -> None:
        if self.motors is not None:
            self.motors.stop()
        if self.camera is not None:
            self.camera.close()
        if self.link is not None:
            close = getattr(self.link, "close", None)
            if callable(close):
                close()

    def __str__(self) -> str:  # pragmatic summary string
        kind = "simulated" if self.simulated else "real"
        # The camera used to be reported as "sim" whenever one was attached,
        # because that is what the ternary said - not because the backend was a
        # mock. On the 2026-10-13 bench the boot line printed `camera=sim` while
        # ov5647 and the USB camera were both delivering real frames, which reads
        # as "those views are fake" in exactly the log a reviewer checks first.
        # Every field now names the backend that is actually wired.
        return (
            f"kind={kind} motors={self.names['motors']} "
            f"ultrasonic={self.names['ultrasonic']} battery={self.names['battery']} "
            f"camera={self.names.get('camera', 'off')}"
        )


def _build_simulated(config: RobotConfig, hw: HardwareConfig) -> HardwareBundle:
    motors = MockMotorDriver()
    ultrasonic = MockUltrasonicArray()
    battery = MockBatteryMonitor(voltage_mv=7_800)
    camera = MockCamera(hw.camera.width, hw.camera.height)
    return HardwareBundle(
        motors=motors,
        ultrasonic=ultrasonic,
        battery=battery,
        camera=camera,
        simulated=True,
        names={
            "motors": "MockMotorDriver",
            "ultrasonic": "MockUltrasonicArray",
            "battery": "MockBatteryMonitor",
            "camera": "MockCamera",
        },
    )


def _build_real(config: RobotConfig, hw: HardwareConfig) -> HardwareBundle:
    # Real backends come up only during the hardware-test phase on the Pi with
    # the ESP32 attached. Never attempt to touch hardware on a non-Linux host.
    from app.hardware.real import check_device, require_hardware_host

    require_hardware_host("real hardware backends")
    check_device(hw.controller.uart_port, "ESP32 serial link")

    from app.communication.link import Esp32LinkClient, SerialLink
    from app.hardware.real.backends import (
        BATTERY_SETTLE_S,
        Esp32MotorDriver,
        RealBatteryMonitor,
        RealCamera,
        RealUltrasonic,
    )

    logger.warning(
        "REAL hardware backends active. All values from here on are hardware "
        "truth, not simulation. Verify docs/HARDWARE_BASELINE.md before driving."
    )

    link = Esp32LinkClient(
        SerialLink(hw.controller.uart_port, baudrate=hw.controller.baudrate),
        retries=1,
    )
    link.open()
    # The firmware's battery EMA starts at 0 mV and needs one sample period
    # before BATTERY_RESP is meaningful; settle once so startup diagnostics and
    # the health monitor never see a stale 0 mV.
    logger.info("real link open on %s; settling battery EMA for %.1fs",
                hw.controller.uart_port, BATTERY_SETTLE_S)
    time.sleep(BATTERY_SETTLE_S)

    motors = Esp32MotorDriver(link)
    ultrasonic = RealUltrasonic(link)
    battery = RealBatteryMonitor(link)
    # Cameras are perception only (AGENTS.md): a camera that cannot open must
    # never stop the robot from booting, so this is lazy and failure is reported
    # as a frame-level error rather than raised here.
    camera = RealCamera(config.vision, mode=config.mode) if config.vision.enabled else None
    return HardwareBundle(
        motors=motors,
        ultrasonic=ultrasonic,
        battery=battery,
        camera=camera,
        simulated=False,
        link=link,
        names={
            "motors": "Esp32MotorDriver",
            "ultrasonic": "RealUltrasonic",
            "battery": "RealBatteryMonitor",
            "camera": "RealCamera" if camera else "off",
        },
    )


def build_hardware(config: RobotConfig, hw: HardwareConfig) -> HardwareBundle:
    mode = RobotMode(config.mode)
    if not mode.is_hardware:
        logger.debug("factory: mode=%s -> simulation backends", mode.value)
        return _build_simulated(config, hw)
    logger.info("factory: mode=%s -> real backends (hardware-test)", mode.value)
    return _build_real(config, hw)
