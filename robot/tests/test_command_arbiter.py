"""CommandArbiter: one motor authority at a time, with leases that are earned.

The arbiter was wired into the motor controller but had no identity: every
source (operator hold, patrol, roaming) submitted as the same command, so a
roaming tick could refresh - and brake - the operator's hold. These tests pin
the rules the controller now relies on.
"""

from __future__ import annotations

import threading
import time

from app.core.command_arbiter import CommandArbiter, CommandPriority
from app.core.event_bus import EventBus
from app.safety.models import LinearAngular


def _arbiter() -> CommandArbiter:
    return CommandArbiter(bus=EventBus())


def _move(arbiter: CommandArbiter, source: str, priority: CommandPriority):
    return arbiter.submit_command(
        source=source, command_type="move", priority=priority,
        target=LinearAngular(0.4, 0.0),
    )


class TestPriority:
    def test_operator_move_outranks_roaming(self) -> None:
        arbiter = _arbiter()
        assert _move(arbiter, "operator", CommandPriority.MOVE).approved
        refused = _move(arbiter, "roaming", CommandPriority.ROAMING)
        assert refused.approved is False
        assert "priority MOVE" in refused.reason

    def test_navigation_outranks_roaming(self) -> None:
        arbiter = _arbiter()
        assert _move(arbiter, "navigation", CommandPriority.NAVIGATION).approved
        assert _move(arbiter, "roaming", CommandPriority.ROAMING).approved is False

    def test_a_finished_lease_lets_the_next_source_drive(self) -> None:
        arbiter = _arbiter()
        operator = _move(arbiter, "operator", CommandPriority.MOVE)
        assert operator.approved
        arbiter.complete_command(operator.command_id)
        assert _move(arbiter, "roaming", CommandPriority.ROAMING).approved

    def test_completing_an_old_lease_does_not_release_the_new_one(self) -> None:
        # A refreshed hold hands out a new id every frame; a stale caller must
        # not be able to end the authority it no longer owns.
        arbiter = _arbiter()
        first = _move(arbiter, "operator", CommandPriority.MOVE)
        second = _move(arbiter, "operator", CommandPriority.MOVE)
        assert first.command_id != second.command_id
        arbiter.complete_command(first.command_id)
        assert arbiter.get_active_command() is not None
        assert arbiter.get_active_command().command_id == second.command_id

    def test_expired_authority_stops_blocking(self) -> None:
        arbiter = _arbiter()
        arbiter.submit_command(
            source="operator", command_type="move", priority=CommandPriority.MOVE,
            target=LinearAngular(0.4, 0.0), expires_at=time.monotonic() - 0.01,
        )
        # The expired command never became active, so roaming may drive.
        assert _move(arbiter, "roaming", CommandPriority.ROAMING).approved

    def test_an_active_command_expires_in_place(self) -> None:
        arbiter = _arbiter()
        arbiter.submit_command(
            source="operator", command_type="move", priority=CommandPriority.MOVE,
            target=LinearAngular(0.4, 0.0), expires_at=time.monotonic() + 0.01,
        )
        time.sleep(0.03)
        assert _move(arbiter, "roaming", CommandPriority.ROAMING).approved


class TestEmergencyStop:
    def test_estop_latches_until_an_operator_clears_it(self) -> None:
        arbiter = _arbiter()
        assert arbiter.emergency_stop("wall").approved
        assert arbiter.is_emergency_stop_active() is True
        refused = _move(arbiter, "operator", CommandPriority.MOVE)
        assert refused.approved is False
        assert "emergency stop is active" in refused.reason
        arbiter.clear_emergency_stop()
        assert _move(arbiter, "operator", CommandPriority.MOVE).approved

    def test_a_second_estop_while_latched_is_still_accepted(self) -> None:
        arbiter = _arbiter()
        arbiter.emergency_stop("wall")
        assert arbiter.emergency_stop("watchdog").approved


class TestCancelAndEvents:
    def test_cancel_publishes_the_cancelled_request(self) -> None:
        bus = EventBus()
        seen: list[dict] = []
        bus.subscribe("command.event", lambda event: seen.append(event.data))
        arbiter = CommandArbiter(bus=bus)
        request = _move(arbiter, "operator", CommandPriority.MOVE)
        assert arbiter.cancel_command(request.command_id) is True
        assert [e["event_type"] for e in seen][-1] == "cancelled"
        assert seen[-1]["command_id"] == request.command_id
        assert arbiter.get_active_command() is None

    def test_cancel_of_a_stale_id_is_refused(self) -> None:
        arbiter = _arbiter()
        assert arbiter.cancel_command("cmd_does_not_exist") is False

    def test_history_is_bounded(self) -> None:
        # A hold refreshes once per motor frame; without the cap a long drive
        # would grow the history without limit.
        arbiter = _arbiter()
        arbiter._max_history = 5
        for _ in range(8):
            _move(arbiter, "operator", CommandPriority.MOVE)
        assert len(arbiter.get_command_history(limit=1000)) == 5


class TestConcurrency:
    def test_parallel_leases_each_get_their_own_id(self) -> None:
        arbiter = _arbiter()
        ids: list[str] = []
        lock = threading.Lock()

        def submit() -> None:
            decision = arbiter.emergency_stop("thread")
            with lock:
                ids.append(decision.command_id)

        threads = [threading.Thread(target=submit) for _ in range(16)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert len(ids) == 16
        assert len(set(ids)) == 16
