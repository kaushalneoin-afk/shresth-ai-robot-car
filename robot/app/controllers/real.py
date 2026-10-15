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
    SimCameraController,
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


class RealCameraController(SimCameraController):
    """Camera controller over a real capture backend.

    `simulated = False` describes the wiring, not the pixels: each frame dict
    still carries its own `simulated`/`source`, because libcamera can come up
    with no usable device and the backend then produces labelled synthetic
    frames. Consumers must trust the frame flag, never this class attribute.
    """

    name = "camera"
    simulated = False


__all__ = [
    "RealBatteryMonitorController",
    "RealCameraController",
    "RealEsp32Controller",
    "RealMotorController",
    "RealUltrasonicController",
]
