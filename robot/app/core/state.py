"""Robot lifecycle state machine.

High-level robot state is distinct from `safety.gate.GateState`: the gate
decides whether a *motor command* may move; the state machine tracks the whole
robot through boot phases (BOOTING, INITIALIZING, SAFETY_CHECK, HARDWARE_CHECK,
SYSTEM_READY, AI_READY, FULL_READY) and operational states (READY, RUNNING,
PAUSED, ESTOP, FAULT, SHUTDOWN). They are kept consistent by `RobotRuntime`
(see app.main): an e-stop latch drives `ESTOP`, a cleared latch drives
appropriate ready states, a failed boot drives `FAULT`.

Transitions are explicit and guarded. An invalid transition raises
`InvalidStateTransition` (a programming error) rather than silently mutating.
"""

from __future__ import annotations

import logging
from enum import Enum

from app.core.event_bus import EventBus

logger = logging.getLogger("robot.state")


class RobotState(str, Enum):
    BOOTING = "booting"
    INITIALIZING = "initializing"
    SAFETY_CHECK = "safety_check"
    HARDWARE_CHECK = "hardware_check"
    SYSTEM_READY = "system_ready"
    AI_READY = "ai_ready"
    FULL_READY = "full_ready"
    READY = "ready"  # Legacy compatibility
    RUNNING = "running"
    PAUSED = "paused"
    ESTOP = "estop"
    FAULT = "fault"
    SHUTDOWN = "shutdown"


_TRANSITIONS: dict[RobotState, frozenset[RobotState]] = {
    # Every pre-READY state may latch ESTOP directly: an e-stop (physical,
    # watchdog, or touchscreen) has the highest priority in the chain and must
    # be representable even before boot finished. Refusing it would mean the
    # machine reports BOOTING while the motors are braked.
    RobotState.BOOTING: frozenset(
        {
            RobotState.INITIALIZING,
            RobotState.READY,
            RobotState.ESTOP,
            RobotState.FAULT,
            RobotState.SHUTDOWN,
            RobotState.SYSTEM_READY,
        }
    ),
    RobotState.INITIALIZING: frozenset(
        {RobotState.SAFETY_CHECK, RobotState.ESTOP, RobotState.FAULT,
         RobotState.SHUTDOWN}
    ),
    RobotState.SAFETY_CHECK: frozenset(
        {RobotState.HARDWARE_CHECK, RobotState.ESTOP, RobotState.FAULT,
         RobotState.SHUTDOWN}
    ),
    RobotState.HARDWARE_CHECK: frozenset(
        {RobotState.SYSTEM_READY, RobotState.ESTOP, RobotState.FAULT,
         RobotState.SHUTDOWN}
    ),
    RobotState.SYSTEM_READY: frozenset(
        {RobotState.AI_READY, RobotState.FULL_READY, RobotState.READY,
         RobotState.FAULT, RobotState.SHUTDOWN}
    ),
    RobotState.AI_READY: frozenset(
        {RobotState.FULL_READY, RobotState.READY, RobotState.RUNNING,
         RobotState.PAUSED, RobotState.ESTOP, RobotState.FAULT,
         RobotState.SHUTDOWN}
    ),
    RobotState.FULL_READY: frozenset(
        {RobotState.READY, RobotState.RUNNING, RobotState.PAUSED,
         RobotState.ESTOP, RobotState.FAULT, RobotState.SHUTDOWN}
    ),
    RobotState.READY: frozenset(
        {RobotState.RUNNING, RobotState.PAUSED, RobotState.ESTOP, RobotState.FAULT,
         RobotState.SHUTDOWN, RobotState.AI_READY, RobotState.FULL_READY, RobotState.READY}
    ),
    RobotState.RUNNING: frozenset(
        {RobotState.READY, RobotState.PAUSED, RobotState.ESTOP, RobotState.FAULT,
         RobotState.SHUTDOWN, RobotState.FULL_READY}
    ),
    RobotState.PAUSED: frozenset(
        {RobotState.READY, RobotState.RUNNING, RobotState.ESTOP, RobotState.FAULT,
         RobotState.SHUTDOWN, RobotState.FULL_READY}
    ),
    RobotState.ESTOP: frozenset({RobotState.READY, RobotState.SHUTDOWN, RobotState.SYSTEM_READY}),
    RobotState.FAULT: frozenset({RobotState.READY, RobotState.SHUTDOWN, RobotState.BOOTING}),
    # SHUTDOWN is terminal; re-boot means a fresh process.
    RobotState.SHUTDOWN: frozenset(),
}


class InvalidStateTransition(ValueError):
    """Attempted to move between two robot states that are not connected."""


class RobotStateMachine:
    """Guarded state machine. Publishes `robot.state` events on change."""

    def __init__(
        self,
        bus: EventBus | None = None,
        initial: RobotState = RobotState.BOOTING,
    ) -> None:
        self.bus = bus
        self._state = initial

    @property
    def state(self) -> RobotState:
        return self._state

    def can(self, target: RobotState) -> bool:
        return target in _TRANSITIONS[self._state]

    def transition(self, target: RobotState, reason: str = "") -> RobotState:
        """Move to `target`; raises if not permitted by the table."""
        if target == self._state:
            return self._state
        if not self.can(target):
            raise InvalidStateTransition(
                f"invalid robot state transition {self._state.value} -> {target.value}"
            )
        prev = self._state
        self._state = target
        logger.info("state %s -> %s (%s)", prev.value, target.value, reason or "no reason")
        if self.bus is not None:
            self.bus.publish(
                "robot.state",
                {
                    "from": prev.value,
                    "to": target.value,
                    "reason": reason,
                    "robot_state": target.value,
                },
            )
        return self._state

    def enter_initializing(self, reason: str = "initializing") -> RobotState:
        return self.transition(RobotState.INITIALIZING, reason)

    def enter_safety_check(self, reason: str = "safety check") -> RobotState:
        return self.transition(RobotState.SAFETY_CHECK, reason)

    def enter_hardware_check(self, reason: str = "hardware check") -> RobotState:
        return self.transition(RobotState.HARDWARE_CHECK, reason)

    def enter_system_ready(self, reason: str = "system ready") -> RobotState:
        return self.transition(RobotState.SYSTEM_READY, reason)

    def enter_ai_ready(self, reason: str = "ai ready") -> RobotState:
        return self.transition(RobotState.AI_READY, reason)

    def enter_full_ready(self, reason: str = "full ready") -> RobotState:
        return self.transition(RobotState.FULL_READY, reason)

    def enter_ready(self, reason: str = "boot ok") -> RobotState:
        return self.transition(RobotState.READY, reason)

    def enter_running(self, reason: str = "mission start") -> RobotState:
        return self.transition(RobotState.RUNNING, reason)

    def enter_paused(self, reason: str = "user pause") -> RobotState:
        return self.transition(RobotState.PAUSED, reason)

    def enter_estop(self, reason: str = "") -> RobotState:
        return self.transition(RobotState.ESTOP, reason)

    def enter_fault(self, reason: str) -> RobotState:
        return self.transition(RobotState.FAULT, reason)

    def enter_shutdown(self, reason: str = "service stop") -> RobotState:
        return self.transition(RobotState.SHUTDOWN, reason)


__all__ = ["InvalidStateTransition", "RobotState", "RobotStateMachine",
           "_TRANSITIONS"]
