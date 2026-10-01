"""Real controllers for hardware-test mode.

These are thin, honestly-labelled wrappers over the simulated controller
implementations: the logic (MotorService + SafetyGate + link framing, scan
helpers, battery classification) is identical, only the `simulated` flag and
`name` change so the registry reports `real` backends. Real values flow from
the real backends in `app/hardware/real/backends.py`.
"""

from __future__ import annotations

from app.controllers.simulated import (
    SimBatteryMonitor,
    SimEsp32Controller,
    SimMotorController,
    SimUltrasonicController,
)


class RealEsp32Controller(SimEsp32Controller):
    name = "esp32"
    simulated = False


class RealMotorController(SimMotorController):
    name = "motor"
    simulated = False


class RealUltrasonicController(SimUltrasonicController):
    name = "ultrasonic"
    simulated = False


class RealBatteryMonitorController(SimBatteryMonitor):
    name = "battery"
    simulated = False


__all__ = [
    "RealBatteryMonitorController",
    "RealEsp32Controller",
    "RealMotorController",
    "RealUltrasonicController",
]
