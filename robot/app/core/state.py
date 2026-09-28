"""Robot lifecycle state machine.

High-level robot state is distinct from `safety.gate.GateState`: the gate
decides whether a *motor command* may move; the state machine tracks the whole
robot (booting, ready, running, paused, e-stop, fault, shutdown). They are
kept consistent by `RobotRuntime` (see app.main): an e-stop latch drives
`ESTOP`, a cleared latch drives `READY`, a failed boot drives `FAULT`.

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
    READY = "ready"
    RUNNING = "running"
    PAUSED = "paused"
    ESTOP = "estop"
    FAULT = "fault"
    SHUTDOWN = "shutdown"


_TRANSITIONS: dict[RobotState, frozenset[RobotState]] = {
    RobotState.BOOTING: frozenset({RobotState.READY, RobotState.FAULT, RobotState.SHUTDOWN}),
    RobotState.READY: frozenset(
        {RobotState.RUNNING, RobotState.PAUSED, RobotState.ESTOP, RobotState.FAULT,
         RobotState.SHUTDOWN}
    ),
    RobotState.RUNNING: frozenset(
        {RobotState.READY, RobotState.PAUSED, RobotState.ESTOP, RobotState.FAULT,
         RobotState.SHUTDOWN}
    ),
    RobotState.PAUSED: frozenset(
        {RobotState.READY, RobotState.RUNNING, RobotState.ESTOP, RobotState.FAULT,
         RobotState.SHUTDOWN}
    ),
    RobotState.ESTOP: frozenset({RobotState.READY, RobotState.SHUTDOWN}),
    RobotState.FAULT: frozenset({RobotState.READY, RobotState.SHUTDOWN}),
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
