"""Hardware factory: picks simulated or real backends based on the active mode.

The factory is the ONLY place allowed to construct backends. Rules:
- `dev` / `simulation` -> simulation backends (never hardware)
- `hardware-test` -> real backends; refuses to run unless the host + devices
  are present
- `vision-only` -> real perception backends, no drive system at all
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
    # False when no controller was contacted at all. This is not the same fact
    # as `simulated`: simulation has a mock chassis that answers, vision-only has
    # no chassis. The runtime uses it to keep the heartbeat watchdog and the
    # battery e-stop from firing about a link that was never opened.
    motion_available: bool = True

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
        motion = ("motors=" + (self.names["motors"] if self.motion_available
                               else "none(esp32-absent)"))
        return (
            f"kind={kind} {motion} "
            f"ultrasonic={self.names['ultrasonic']} battery={self.names['battery']} "
            f"camera={self.names.get('camera', 'off')}"
        )


def _build_simulated(config: RobotConfig, hw: HardwareConfig) -> HardwareBundle:
    motors = MockMotorDriver()
    ultrasonic = MockUltrasonicArray()
    battery = MockBatteryMonitor(voltage_mv=11_800)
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
        left_reversed=hw.controller.motor_driver.left_reversed,
        right_reversed=hw.controller.motor_driver.right_reversed,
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


def _build_vision_only(config: RobotConfig, hw: HardwareConfig) -> HardwareBundle:
    """Real cameras, real microphone, no drive system.

    Measured on the board 2026-10-16: with no ESP32 attached the full-robot unit
    dies in `check_device('/dev/esp32')` inside `build_hardware`, before the
    camera, voice or agent are ever constructed - so a bench that had two working
    cameras, a working microphone and sub-second ONNX tiers could not run the
    assistant at all. This mode fixes that without touching the rules that guard
    the motors:

    - `require_hardware_host` still applies, so Windows can never open devices.
    - The serial link is never opened and `check_device` is never called on the
      UART, because there is nothing to check: the answer is already known.
    - Motor, sonar and battery come from `app.hardware.disabled`, which refuses
      or reports unknown. No mock backend is constructed, so no invented voltage
      or clearance can reach the screen or the safety context.
    """
    from app.hardware.disabled import (
        DisabledBatteryMonitor,
        DisabledMotorDriver,
        DisabledUltrasonicArray,
    )
    from app.hardware.real import require_hardware_host

    require_hardware_host("vision-only perception backends")

    from app.hardware.real.backends import RealCamera

    logger.warning(
        "VISION-ONLY backends active: real camera capture, NO ESP32 link. "
        "Motors, sonar and battery are unavailable (not simulated) and every "
        "motion request will be refused."
    )
    camera = RealCamera(config.vision, mode=config.mode) if config.vision.enabled else None
    motors = DisabledMotorDriver()
    ultrasonic = DisabledUltrasonicArray()
    battery = DisabledBatteryMonitor()
    return HardwareBundle(
        motors=motors,
        ultrasonic=ultrasonic,
        battery=battery,
        camera=camera,
        simulated=False,
        link=None,
        motion_available=False,
        names={
            "motors": motors.name,
            "ultrasonic": ultrasonic.name,
            "battery": battery.name,
            "camera": "RealCamera" if camera else "off",
        },
    )


def build_hardware(config: RobotConfig, hw: HardwareConfig) -> HardwareBundle:
    mode = RobotMode(config.mode)
    if mode is RobotMode.VISION_ONLY:
        logger.info("factory: mode=vision-only -> real perception, no drive system")
        return _build_vision_only(config, hw)
    if not mode.is_hardware:
        logger.debug("factory: mode=%s -> simulation backends", mode.value)
        return _build_simulated(config, hw)
    logger.info("factory: mode=%s -> real backends (hardware-test)", mode.value)
    return _build_real(config, hw)
