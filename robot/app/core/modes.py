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
"""

from __future__ import annotations

import os
from enum import Enum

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


def resolve_mode(cli_value: str | None = None, env_var: str = "ROBOT_MODE") -> RobotMode:
    raw = cli_value or os.environ.get(env_var)
    if raw is None:
        return RobotMode.DEV
    try:
        return RobotMode(raw.strip().lower())
    except ValueError:
        raise ValueError(
            f"unknown robot mode {raw!r}; expected one of "
            f"{[m.value for m in RobotMode]}"
        ) from None

