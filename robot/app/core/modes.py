"""Robot operating modes and mode resolution.

- `dev` (default): no hardware. All backends simulated, all values `simulated`.
- `simulation`: like dev but expects a scripted world; used for runnable demos.
- `hardware-test`: real Pi + ESP32 required. The hardware factory refuses to
  build real backends outside this mode, and refuses to run without devices.
- `vision-only`: real Pi, real camera and real microphone, no drive system. The
  ESP32 is not contacted at all, so the motor, sonar and battery backends are
  *unavailable* rather than simulated. Measured on the board 2026-10-16: the
  full-robot unit cannot pass `check_device('/dev/esp32')` while the chip is
  unconnected, which meant no vision, voice or AI could run either - even though
  cameras, microphone and the ONNX tiers were all working on the same bench.
  This mode exists so the perception half can be used without weakening the
  hardware-test rules that guard the motors.

Resolution precedence: explicit argument > $ROBOT_MODE > config file > dev.

`auto` is a resolver input, never a runtime mode: it is replaced by
`hardware-test` when the configured ESP32 device node is present and by
`vision-only` when it is not, so every layer below sees one of the four modes
above and keeps its own rules. That is what lets a single service run in both
halves of this bench - the node is pinned by udev VID:PID, so a reconnect that
renames `ttyACM0` to `ttyACM1` cannot change which half the robot thinks it is.
"""

from __future__ import annotations

import logging
import os
import sys
from enum import Enum

logger = logging.getLogger("robot.modes")

AUTO = "auto"

# The device node that means "a drive system is wired". Not a magic number in
# source: it is only the last fallback, and the real value comes from the config
# (`esp32.port`) or `$PIEBOT_UART_PORT`, which is how the service already pins it.
AUTO_FALLBACK_PATH = "/dev/esp32"

# The mode strings that may open a real capture device. This is a tuple of
# values rather than a method so the camera layer, which is handed a plain
# string, can consult it without importing the enum it is not allowed to depend
# on. `hardware-test` alone used to be the gate, which meant a vision-only run
# silently produced *simulated* frames from real cameras that were working -
# the one failure mode this whole mode exists to avoid.
REAL_PERCEPTION_MODES = ("hardware-test", "vision-only")


class RobotMode(str, Enum):
    DEV = "dev"
    SIMULATION = "simulation"
    HARDWARE_TEST = "hardware-test"
    VISION_ONLY = "vision-only"

    @property
    def is_hardware(self) -> bool:
        # Deliberately unchanged by vision-only: this is the flag that lets the
        # factory touch the ESP32, the motor frames and the GPIO page. A mode
        # that has no controller must never claim it.
        return self is RobotMode.HARDWARE_TEST

    @property
    def is_simulated(self) -> bool:
        return not self.is_hardware

    @property
    def has_real_perception(self) -> bool:
        """True where real camera and real audio devices may be opened."""
        return self in (RobotMode.HARDWARE_TEST, RobotMode.VISION_ONLY)

    @property
    def motion_available(self) -> bool:
        """False only where no drive system exists to command.

        `dev` and `simulation` keep True because their mock chassis is labelled
        simulation and is the point of those modes. Vision-only has nothing to
        simulate: the link was never opened, so motion is refused, not mocked.
        """
        return self is not RobotMode.VISION_ONLY


def esp32_device_path(esp32_path: str | None = None,
                      env_var: str = "PIEBOT_UART_PORT") -> str:
    """The node `auto` looks for: argument > $PIEBOT_UART_PORT > default."""
    return str(esp32_path or os.environ.get(env_var) or AUTO_FALLBACK_PATH)


def _resolve_auto(path: str) -> RobotMode:
    # `exists`, not `lexists`: /dev/esp32 is a udev symlink, and a dangling one
    # means the chip went away while the link stayed. Treating that as "drive
    # system present" would boot a mode whose controller cannot answer.
    if os.path.exists(path):
        logger.info("auto mode: %s present -> hardware-test", path)
        return RobotMode.HARDWARE_TEST
    # No drive-system node: on a real Pi this becomes vision-only (real
    # perception, no drive). On a non-Linux dev host there is no real camera or
    # microphone, so vision-only cannot run - fall back to simulation so `auto`
    # mode is runnable off the Pi. Nothing is fabricated: every value is
    # labelled `simulated`.
    if not sys.platform.startswith("linux"):
        logger.info("auto mode: %s absent on a non-Linux host -> simulation", path)
        return RobotMode.SIMULATION
    logger.info("auto mode: %s absent -> vision-only (motion unavailable)", path)
    return RobotMode.VISION_ONLY


def resolve_mode(cli_value: str | None = None, env_var: str = "ROBOT_MODE",
                 esp32_path: str | None = None) -> RobotMode:
    raw = cli_value or os.environ.get(env_var)
    if raw is None:
        return RobotMode.DEV
    raw = raw.strip().lower()
    if raw == AUTO:
        return _resolve_auto(esp32_device_path(esp32_path))
    try:
        return RobotMode(raw)
    except ValueError:
        raise ValueError(
            f"unknown robot mode {raw!r}; expected one of "
            f"{[m.value for m in RobotMode] + [AUTO]}"
        ) from None

