"""Robot operating modes and mode resolution.

- `dev` (default): no hardware. All backends simulated, all values `simulated`.
- `simulation`: like dev but expects a scripted world; used for runnable demos.
- `hardware-test`: real Pi + ESP32 required. The hardware factory refuses to
  build real backends outside this mode, and refuses to run without devices.

Resolution precedence: explicit argument > $ROBOT_MODE > config file > dev.
"""

from __future__ import annotations

import os
from enum import Enum


class RobotMode(str, Enum):
    DEV = "dev"
    SIMULATION = "simulation"
    HARDWARE_TEST = "hardware-test"

    @property
    def is_hardware(self) -> bool:
        return self is RobotMode.HARDWARE_TEST

    @property
    def is_simulated(self) -> bool:
        return not self.is_hardware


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
