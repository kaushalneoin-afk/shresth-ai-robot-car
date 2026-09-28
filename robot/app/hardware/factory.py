"""Hardware factory: picks simulated or real backends based on the active mode.

The factory is the ONLY place allowed to construct backends. Rules:
- `dev` / `simulation` -> simulation backends (never hardware)
- `hardware-test` -> real backends; refuses to run unless the host + devices
  are present
"""

from __future__ import annotations

from dataclasses import dataclass, field

from app.config.models import HardwareConfig, RobotConfig
from app.core.modes import RobotMode
from app.diagnostics.logging_setup import get_logger
from app.hardware.base import (
    BatteryMonitor,
    Camera,
    HardwareUnavailableError,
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

    def safe_shutdown(self) -> None:
        if self.motors is not None:
            self.motors.stop()
        if self.camera is not None:
            self.camera.close()

    def __str__(self) -> str:  # pragmatic summary string
        kind = "simulated" if self.simulated else "real"
        cam = "sim" if self.camera else "off"
        return (
            f"kind={kind} motors={self.names['motors']} "
            f"ultrasonic={self.names['ultrasonic']} battery={self.names['battery']} "
            f"camera={cam}"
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

    logger.warning(
        "REAL hardware backends active. All values from here on are hardware "
        "truth, not simulation. Verify docs/HARDWARE_BASELINE.md before driving."
    )

    # Intentionally not yet implemented: this branch is unreachable until the
    # hardware-test phase wires ESP32MotorDriver/PiCamera over the serial link,
    # and the ESP32 firmware is flashed and bench-verified.
    raise HardwareUnavailableError(
        "real hardware backends are scaffolding for the hardware-test phase; "
        "construction is intentionally not implemented until devices are "
        "connected and bench-verified."
    )


def build_hardware(config: RobotConfig, hw: HardwareConfig) -> HardwareBundle:
    mode = RobotMode(config.mode)
    if not mode.is_hardware:
        logger.debug("factory: mode=%s -> simulation backends", mode.value)
        return _build_simulated(config, hw)
    logger.info("factory: mode=%s -> real backends (hardware-test)", mode.value)
    return _build_real(config, hw)
