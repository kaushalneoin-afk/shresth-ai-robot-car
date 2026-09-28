"""Ultrasonic perception: label/normalise the 4-sensor array for the safety gate."""

from __future__ import annotations

from app.hardware.base import UltrasonicArray, UltrasonicScan
from app.safety.models import SafetyContext


class UltrasonicPerception:
    def __init__(self, array: UltrasonicArray) -> None:
        self.array = array

    def scan(self) -> UltrasonicScan:
        return self.array.scan()

    def context(self, scan: UltrasonicScan | None = None) -> SafetyContext:
        """Pack the latest scan into a SafetyContext for the gate."""
        scan = scan or self.scan()
        return SafetyContext(
            battery_ok=True,
            heartbeat_ok=True,
            front_clearance_cm=scan.front_clearance_cm(),
            rear_clearance_cm=scan.rear_clearance_cm(),
            motion_required=True,
        )
