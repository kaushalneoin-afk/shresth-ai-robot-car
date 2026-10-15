"""MotorService: the single boundary for turning motion intent into frames.

This is the ONLY component allowed to combine the deterministic controller,
the safety gate, and the ESP32 client. Nothing else in the codebase reaches a
link or the gate. AI / manual / web / voice all funnel through `request()`.
"""

from __future__ import annotations

import logging

from app.communication.link import Esp32LinkClient
from app.safety.controller import DeterministicMotionController
from app.safety.gate import SafetyGate
from app.safety.models import GateDecision, LinearAngular, SafetyContext

logger = logging.getLogger("robot.safety.service")


class MotorService:
    def __init__(
        self,
        controller: DeterministicMotionController,
        gate: SafetyGate,
        link: Esp32LinkClient,
    ) -> None:
        self.controller = controller
        self.gate = gate
        self.link = link

    def request(self, target: LinearAngular, ctx: SafetyContext, dt: float = 0.1) -> GateDecision:
        cmd = self.controller.compute(target, dt)
        decision = self.gate.filter(cmd, ctx)
        if decision.approved:
            self.link.send_motor(cmd.left_duty, cmd.right_duty, cmd.brake)
            logger.debug(
                "motor %s -> L=%d R=%d brake=%s",
                decision.reason,
                cmd.left_duty,
                cmd.right_duty,
                cmd.brake,
            )
        else:
            # Reset the controller so a start kick (or any ramp state) armed by
            # this cycle cannot survive the veto and fire once the gate reopens.
            self.controller.reset()
            self.link.send_motor(0, 0, brake=True)
            logger.warning("motor REJECTED (%s); full stop commanded", decision.reason)
        return decision

    def stop(self) -> None:
        self.controller.reset()
        decision = self.gate.filter(
            self._stop_cmd(),
            SafetyContext(heartbeat_ok=True, battery_ok=True, motion_required=False),
        )
        if decision.approved:
            self.link.send_motor(0, 0, brake=True)
        return None

    @staticmethod
    def _stop_cmd():
        from app.safety.models import MotorCommand

        return MotorCommand.stop(source="motor-service")

    def emergency_stop(self, source: str, reason: str) -> None:
        self.controller.reset()
        self.gate.request_estop(source, reason)
        try:
            self.link.request_estop()
        except Exception:  # noqa: BLE001 - estop must not die because link is down
            logger.exception("failed to transmit E-stop frame; watchdog will latch")

    def clear_estop(self, source: str = "operator") -> bool:
        """Clear the Pi-side latch, after the caller has verified the link.

        This deliberately does not touch the ESP32. The chassis holds until it
        receives a RESET frame, so the caller sends RESET first and only then
        re-arms here - a robot with a live fault can never end up with an armed
        Pi gate and a braked ESP32 disagreeing about what is safe.
        """
        cleared = self.gate.clear_estop()
        logger.warning("e-stop latch cleared on the Pi side (source=%s)", source)
        return cleared
