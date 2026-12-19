"""Command arbitration for SHRESTH AI CORE.

All motor movement commands must pass through a single arbitration path.
This ensures that:
- Only one command authority is active at a time
- Commands have priorities and expiration
- Stale commands cannot resume after recovery
- Emergency stop overrides all commands
- No competing direct motor pathways exist
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from enum import IntEnum

from app.core.event_bus import EventBus
from app.safety.models import LinearAngular

logger = logging.getLogger("shresth.core.command_arbiter")


class CommandPriority(IntEnum):
    """Command priority levels. Higher numeric value overrides lower."""
    EMERGENCY_STOP = 9     # Highest - overrides everything
    SAFETY_STOP = 8        # Safety system stops
    WATCHDOG_STOP = 7      # Watchdog timeout stop
    MANUAL_CONTROL = 6     # Operator manual control
    MOVE = 5               # Voice/manual direct movement commands
    NAVIGATION = 4         # Autonomous navigation
    ROAMING = 3            # Autonomous roaming
    VOICE_COMMAND = 2      # Voice queries that aren't movement
    AI_COMMAND = 1         # AI advisory command
    LOWEST = 0             # Lowest priority


@dataclass
class CommandRequest:
    """A command request submitted to the arbiter."""
    command_id: str
    source: str                          # Who issued the command
    command_type: str                    # "move", "stop", "estop", etc.
    priority: CommandPriority
    target: LinearAngular | None         # Velocity target (None for stop/estop)
    created_at: float
    expires_at: float | None             # Command expiration time
    cancelled: bool = False
    acknowledged: bool = False
    rejected: bool = False
    rejection_reason: str | None = None


@dataclass
class CommandDecision:
    """Decision on a command request."""
    command_id: str
    approved: bool
    reason: str
    executed: bool = False
    superseded_by: str | None = None     # Command ID that superseded this one


class CommandArbiter:
    """Central command arbiter for motor commands.

    All motor movement commands must pass through this arbiter. It ensures:
    - Only one command authority is active at a time
    - Commands have priorities and expiration
    - Stale commands cannot resume after recovery
    - Emergency stop overrides all commands
    - No competing direct motor pathways
    """

    def __init__(self, bus: EventBus | None = None) -> None:
        self.bus = bus or EventBus()
        self._lock = threading.RLock()
        self._active_command: CommandRequest | None = None
        self._command_history: list[CommandRequest] = []
        self._max_history: int = 1000
        self._emergency_stop_active = False
        self._command_counter: int = 0

    # -- command submission ------------------------------------------------- #

    def submit_command(
        self,
        source: str,
        command_type: str,
        priority: CommandPriority,
        target: LinearAngular | None = None,
        expires_at: float | None = None,
    ) -> CommandDecision:
        """Submit a command for arbitration.

        Returns a CommandDecision indicating whether the command was approved.
        If approved, the caller may proceed with execution. If rejected, the
        command must not be executed.
        """
        now = time.monotonic()

        with self._lock:
            # IDs are allocated under the lock: the arbiter is reached from the
            # main loop, the voice worker and roaming, and a counter bumped
            # outside the lock can hand two live commands the same lease token.
            self._command_counter += 1
            command_id = f"cmd_{int(now * 1000)}_{self._command_counter}"

            request = CommandRequest(
                command_id=command_id,
                source=source,
                command_type=command_type,
                priority=priority,
                target=target,
                created_at=now,
                expires_at=expires_at,
            )

            # Check if this command should be rejected due to higher priority
            decision = self._evaluate_command(request, now)

            if decision.approved:
                # Store the command as active
                self._active_command = request
                self._command_history.append(request)
                self._trim_history()
                logger.info(
                    "command %s approved: %s from %s (priority=%s)",
                    command_id, command_type, source, priority.name,
                )
                self._publish_command_event(request, "approved")
            else:
                logger.warning(
                    "command %s rejected: %s from %s",
                    command_id, decision.reason, source,
                )
                self._publish_command_event(request, "rejected", decision.reason)

            return decision

    def _evaluate_command(
        self, request: CommandRequest, now: float
    ) -> CommandDecision:
        """Evaluate whether a command should be approved."""
        # Emergency stop always overrides everything
        if request.command_type == "estop":
            self._emergency_stop_active = True
            return CommandDecision(
                command_id=request.command_id,
                approved=True,
                reason="emergency stop activated",
                executed=True,
            )

        # If there's an active emergency stop, reject non-estop commands
        if self._emergency_stop_active and request.command_type != "estop":
            return CommandDecision(
                command_id=request.command_id,
                approved=False,
                reason="emergency stop is active",
            )

        # Check if there's an active command with higher or equal priority
        if self._active_command is not None:
            active = self._active_command

            # Check if the active command has expired
            if (
                active.expires_at is not None
                and now > active.expires_at
            ):
                # Active command has expired - clear it
                logger.info(
                    "command %s expired", active.command_id
                )
                self._active_command = None
            elif active.source == request.source and active.command_type == request.command_type:
                # Same source re-submitting the same command type: treat as a
                # refresh of the existing movement hold, not a competing source.
                # Approve and replace the active command so the lease stays
                # with the same owner.
                self._active_command = request
                self._command_history.append(request)
                self._trim_history()
                logger.debug(
                    "command %s refreshed (same source=%s type=%s)",
                    request.command_id, request.source, request.command_type,
                )
                return CommandDecision(
                    command_id=request.command_id,
                    approved=True,
                    reason="command refreshed (same source hold)",
                    executed=True,
                )
            elif active.priority >= request.priority:
                # Active command has higher or equal priority - reject
                return CommandDecision(
                    command_id=request.command_id,
                    approved=False,
                    reason=(
                        f"command {active.command_id} is active with "
                        f"priority {active.priority.name}"
                    ),
                    superseded_by=active.command_id,
                )

        # Check if the new command itself is expired
        if request.expires_at is not None and now > request.expires_at:
            return CommandDecision(
                command_id=request.command_id,
                approved=False,
                reason="command already expired",
            )

        return CommandDecision(
            command_id=request.command_id,
            approved=True,
            reason="command approved",
        )

    def complete_command(self, command_id: str) -> None:
        """Mark a command as completed (no longer active)."""
        with self._lock:
            if self._active_command is not None and self._active_command.command_id == command_id:
                self._active_command = None
                logger.debug("command %s completed", command_id)

    def cancel_command(self, command_id: str) -> bool:
        """Cancel a pending command."""
        with self._lock:
            active = self._active_command
            if active is not None and active.command_id == command_id:
                active.cancelled = True
                self._active_command = None
                logger.info("command %s cancelled", command_id)
                # Publish the request that was cancelled, not the field that
                # has just been cleared - otherwise the event is never sent.
                self._publish_command_event(active, "cancelled")
                return True
            return False

    def emergency_stop(self, reason: str = "emergency stop") -> CommandDecision:
        """Issue an emergency stop command. Overrides all other commands."""
        return self.submit_command(
            # The reason is part of the source so the arbitration log names it
            # and two different stops are distinguishable in the history.
            source=f"emergency_stop:{reason}",
            command_type="estop",
            priority=CommandPriority.EMERGENCY_STOP,
            target=None,
            expires_at=None,
        )

    def clear_emergency_stop(self) -> None:
        """Clear the emergency stop state."""
        with self._lock:
            self._emergency_stop_active = False
            self._active_command = None
            logger.info("emergency stop cleared")

    def get_active_command(self) -> CommandRequest | None:
        """Get the currently active command, if any."""
        with self._lock:
            if self._active_command is not None:
                # Check if expired
                if (
                    self._active_command.expires_at is not None
                    and time.monotonic() > self._active_command.expires_at
                ):
                    self._active_command = None
                    return None
                return self._active_command
            return None

    def is_emergency_stop_active(self) -> bool:
        """Check if emergency stop is active."""
        with self._lock:
            return self._emergency_stop_active

    def get_command_history(self, limit: int = 100) -> list[CommandRequest]:
        """Get command history."""
        with self._lock:
            return list(self._command_history[-limit:])

    def _trim_history(self) -> None:
        """Trim command history to max size."""
        if len(self._command_history) > self._max_history:
            self._command_history = self._command_history[-self._max_history:]

    def _publish_command_event(
        self, request: CommandRequest, event_type: str, reason: str = ""
    ) -> None:
        """Publish a command event to the event bus."""
        if self.bus is None:
            return
        try:
            self.bus.publish(
                "command.event",
                {
                    "command_id": request.command_id,
                    "event_type": event_type,
                    "command_type": request.command_type,
                    "source": request.source,
                    "priority": request.priority.name,
                    "reason": reason,
                    "timestamp": time.monotonic(),
                },
            )
        except Exception:  # noqa: BLE001
            logger.exception("failed to publish command event")


__all__ = [
    "CommandArbiter",
    "CommandRequest",
    "CommandDecision",
    "CommandPriority",
]
