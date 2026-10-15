"""Tests for the robot state machine: transitions, guards, events."""

from __future__ import annotations

import pytest

from app.core.event_bus import EventBus
from app.core.state import InvalidStateTransition, RobotState, RobotStateMachine


class TestStateMachine:
    def test_starts_booting(self) -> None:
        sm = RobotStateMachine()
        assert sm.state is RobotState.BOOTING

    def test_valid_transition(self) -> None:
        sm = RobotStateMachine()
        sm.enter_ready()
        assert sm.state is RobotState.READY
        assert sm.can(RobotState.ESTOP)

    def test_invalid_transition_raises(self) -> None:
        sm = RobotStateMachine()
        with pytest.raises(InvalidStateTransition):
            sm.enter_running()  # booting -> running is not allowed

    def test_estop_is_legal_from_every_pre_ready_state(self) -> None:
        """An e-stop outranks boot progress.

        Before this edge existed, a halt during boot could not be represented:
        the motors were braked while the machine still claimed BOOTING.
        """
        for state in (RobotState.BOOTING, RobotState.INITIALIZING,
                      RobotState.SAFETY_CHECK, RobotState.HARDWARE_CHECK):
            sm = RobotStateMachine(initial=state)
            assert sm.can(RobotState.ESTOP), state
            sm.enter_estop("unit test")
            assert sm.state is RobotState.ESTOP

    def test_estop_latches_then_clears(self) -> None:
        sm = RobotStateMachine()
        sm.enter_ready()
        sm.enter_estop("obstacle")
        assert sm.state is RobotState.ESTOP
        assert not sm.can(RobotState.RUNNING)
        sm.enter_ready("operator clear")
        assert sm.state is RobotState.READY

    def test_shutdown_is_terminal(self) -> None:
        sm = RobotStateMachine()
        sm.enter_ready()
        sm.enter_shutdown()
        assert sm.state is RobotState.SHUTDOWN
        assert not sm.can(RobotState.READY)

    def test_fault_recovers_explicitly(self) -> None:
        sm = RobotStateMachine()
        sm.enter_ready()
        sm.enter_fault("boom")
        assert sm.state is RobotState.FAULT
        sm.enter_ready("diagnosed")
        assert sm.state is RobotState.READY

    def test_state_change_publishes_event(self) -> None:
        bus = EventBus()
        events: list[dict] = []
        bus.subscribe("robot.state", lambda _t, p: events.append(p))
        sm = RobotStateMachine(bus=bus)
        sm.enter_ready("boot ok")
        assert events[-1]["from"] == "booting"
        assert events[-1]["to"] == "ready"
        assert events[-1]["reason"] == "boot ok"

    def test_same_state_is_noop(self) -> None:
        sm = RobotStateMachine()
        sm.enter_ready()
        assert sm.enter_ready() is RobotState.READY
