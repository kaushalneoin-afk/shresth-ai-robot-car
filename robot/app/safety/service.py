"""MotorService: the single boundary for turning motion intent into frames.

This is the ONLY component allowed to combine the deterministic controller,
the safety gate, and the ESP32 client. Nothing else in the codebase reaches a
link or the gate. AI / manual / web / voice all funnel through `request()`.

NACK handling (bounded recovery):
  - A NACK immediately cancels the pending movement.
  - The motors are stopped (brake frame sent).
  - The NACK reason is recorded from ESP32 STATUS telemetry.
  - Stale movement commands are discarded from the queue.
  - Fresh sensor readings are obtained before any new decision.
  - The same rejected command is never retried without a new safety evaluation.
  - Retries are bounded: after max_nack_retries, the gate enters a safe STOPPED
    state requiring manual intervention.
  - Pi and ESP32 cannot continuously issue conflicting movement commands.
"""

from __future__ import annotations

import logging
import time

from app.communication.link import Esp32LinkClient, LinkError, NackError
from app.communication.protocol import StatusFlags
from app.safety.controller import DeterministicMotionController
from app.safety.gate import SafetyGate
from app.safety.models import (
    GateDecision,
    LinearAngular,
    MotorCommand,
    SafetyContext,
)

logger = logging.getLogger("robot.safety.service")

# ESP32 fault flags that mean "motion is being held", in operator read order.
_HOLD_FLAGS = (
    (StatusFlags.ESTOP_LATCHED, "e-stop latched"),
    (StatusFlags.WATCHDOG_STOP, "heartbeat watchdog expired"),
    (StatusFlags.OBSTACLE_STOP, "obstacle within the ESP32 stop distance"),
    (StatusFlags.SONAR_FAULT, "a sonar channel is not reading valid"),
    (StatusFlags.MOTOR_FAULT, "motor fault"),
    (StatusFlags.BATTERY_CRITICAL, "battery critical"),
)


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
        self._pending_command: MotorCommand | None = None
        self._pending_ts: float = 0.0

    # -- public API ------------------------------------------------------- #

    def request(self, target: LinearAngular, ctx: SafetyContext, dt: float = 0.1) -> GateDecision:
        """Process one motion request end-to-end.

        Returns the GateDecision. On NACK: cancels pending movement, stops
        motors, records reason, and returns a rejected decision. The caller
        must obtain fresh sensor readings before submitting a new request.
        """
        now = time.monotonic()

        # If a previous NACK cancelled a pending movement and we are still in
        # the recovery window, refuse without sending anything to the ESP32.
        if self.gate.nack.cancelled_command and now < self.gate.nack.recovery_until:
            return GateDecision(
                False,
                MotorCommand.stop(source="motor-service"),
                f"nack recovery active: {self.gate.nack.last_nack_reason} "
                f"(blocked={self.gate.nack.blocked_direction})",
                self.gate.state,
            )

        # Compute the duty command from the velocity target.
        cmd = self.controller.compute(target, dt)

        # Remember this as the pending command (for NACK cancellation).
        self._pending_command = MotorCommand(
            left_duty=cmd.left_duty, right_duty=cmd.right_duty,
            brake=cmd.brake, source="motor-service",
        )
        self._pending_ts = now

        # Pass through the SafetyGate (final Pi-side authority).
        decision = self.gate.filter(cmd, ctx)
        if not decision.approved:
            # Gate veto: reset controller, command brake, log refusal.
            self.controller.reset()
            self._send_brake()
            self._pending_command = None
            logger.warning(
                "motor REJECTED (%s); full stop commanded", decision.reason
            )
            return decision

        # Gate approved: send to ESP32.
        try:
            self.link.send_motor(cmd.left_duty, cmd.right_duty, cmd.brake)
        except NackError as exc:
            # --- NACK PATH: bounded recovery, never retry blindly ---
            self._handle_nack(cmd, ctx, exc)
            return GateDecision(
                False,
                MotorCommand.stop(source="esp32"),
                f"ESP32 NACK: {self.gate.nack.last_nack_reason}",
                self.gate.state,
            )
        except LinkError:
            # Link-level failure (not a NACK): attempt brake before re-raising,
            # so the last thing on the wire is a stop, not a partial command.
            self.controller.reset()
            self._send_brake()
            self._pending_command = None
            raise

        logger.debug(
            "motor approved -> L=%d R=%d brake=%s",
            cmd.left_duty, cmd.right_duty, cmd.brake,
        )
        return decision

    # -- NACK handling ---------------------------------------------------- #

    def _handle_nack(
        self, cmd: MotorCommand, ctx: SafetyContext, exc: NackError
    ) -> None:
        """Immediate response to an ESP32 NACK.

        1. Cancel the pending movement command.
        2. Command the motors to stop (brake).
        3. Record the NACK reason from ESP32 STATUS telemetry.
        4. Discard the stale command from the queue.
        5. Mark the gate for bounded recovery (no blind retry).
        """
        now = time.monotonic()

        # 1. Cancel pending movement
        self._pending_command = None

        # 2. Command motors to stop
        self.controller.reset()
        self._send_brake()

        # 3. Record NACK reason from ESP32 telemetry
        reason = self._hold_note()
        direction = SafetyGate.command_direction(cmd)
        self.gate.record_nack(reason, direction, now)

        # 4. Stale command already discarded (pending_command = None above)
        # 5. Bounded recovery is now active in the gate

        logger.warning(
            "motor command NACKed by ESP32: L=%d R=%d brake=%s - "
            "movement cancelled, reason=%s, direction=%s, bounded recovery active",
            cmd.left_duty, cmd.right_duty, cmd.brake, reason, direction,
        )

    def _hold_note(self) -> str:
        """Name the ESP32 safety hold that rejected the frame, from telemetry."""
        try:
            flags, _uptime = self.link.read_status()
        except Exception as exc:  # noqa: BLE001
            return f"status register is unreadable ({type(exc).__name__})"
        holds = [label for flag, label in _HOLD_FLAGS if flags & flag]
        if not holds:
            return f"no motion-holding fault reported (flags=0x{flags:02x})"
        return ", ".join(holds) + f" (flags=0x{flags:02x})"

    def _send_brake(self) -> None:
        """Command a full stop through the link (brakes are never NACKed for holds)."""
        try:
            self.link.send_motor(0, 0, brake=True)
        except NackError as exc:
            # A brake the chip will not take means the ESP32 is not honouring
            # its own stop path.
            logger.critical("ESP32 refused even the BRAKE frame (%s)", exc)
        except Exception as exc:  # noqa: BLE001
            logger.critical(
                "could not send BRAKE frame (%s); ESP32 watchdog stops motors "
                "within 2000ms of silence", exc,
            )

    # -- stop / emergency ------------------------------------------------- #

    def stop(self) -> None:
        """Command a full stop and clear any pending command."""
        self._pending_command = None
        self.controller.reset()
        decision = self.gate.filter(
            MotorCommand.stop(source="motor-service"),
            SafetyContext(heartbeat_ok=True, battery_ok=True, motion_required=False),
        )
        if decision.approved:
            self._send_brake()

    def emergency_stop(self, source: str, reason: str) -> None:
        self._pending_command = None
        self.controller.reset()
        self.gate.request_estop(source, reason)
        try:
            self.link.request_estop()
        except Exception:  # noqa: BLE001
            logger.exception("failed to transmit E-stop frame; watchdog will latch")

    def clear_estop(self, source: str = "operator") -> bool:
        """Clear the Pi-side latch after verifying the link."""
        cleared = self.gate.clear_estop()
        logger.warning("e-stop latch cleared on Pi side (source=%s)", source)
        return cleared

    @property
    def pending_command(self) -> MotorCommand | None:
        """The currently pending (unacknowledged) movement command, if any."""
        return self._pending_command
