"""High-level motion primitives built on MotorService (and therefore the gate)."""

from __future__ import annotations

from app.safety.models import LinearAngular, SafetyContext
from app.safety.service import MotorService


class MotionPrimitives:
    def __init__(self, motor: MotorService) -> None:
        self.motor = motor

    def forward(self, speed_mps: float, ctx: SafetyContext, dt: float = 0.1) -> object:
        return self.motor.request(LinearAngular(linear_mps=speed_mps), ctx, dt)

    def backward(self, speed_mps: float, ctx: SafetyContext, dt: float = 0.1) -> object:
        return self.motor.request(LinearAngular(linear_mps=-speed_mps), ctx, dt)

    def turn_left(self, yaw_speed: float, ctx: SafetyContext, dt: float = 0.1) -> object:
        return self.motor.request(LinearAngular(angular_rps=yaw_speed), ctx, dt)

    def turn_right(self, yaw_speed: float, ctx: SafetyContext, dt: float = 0.1) -> object:
        return self.motor.request(LinearAngular(angular_rps=-yaw_speed), ctx, dt)

    def stop(self) -> None:
        self.motor.stop()

    def emergency_stop(self, source: str, reason: str) -> None:
        self.motor.emergency_stop(source, reason)
