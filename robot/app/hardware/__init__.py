"""Hardware layer: interfaces, factory, simulation and real backends."""

from app.hardware.base import (
    DistanceSample,
    HardwareUnavailableError,
    MotorDriver,
    MotorState,
    UltrasonicArray,
    UltrasonicScan,
)
from app.hardware.factory import HardwareBundle, build_hardware

__all__ = [
    "DistanceSample",
    "HardwareBundle",
    "HardwareUnavailableError",
    "MotorDriver",
    "MotorState",
    "UltrasonicArray",
    "UltrasonicScan",
    "build_hardware",
]
