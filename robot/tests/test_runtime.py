"""Integration tests for the RobotRuntime end-to-end (simulation mode)."""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

from app.config.environment import EnvironmentConfig
from app.config.loader import load_robot_config
from app.core.commands import RobotCommand
from app.core.modes import RobotMode
from app.core.state import RobotState
from app.hardware.base import HardwareUnavailableError
from app.main import RobotRuntime
from app.safety.models import GateState


@pytest.fixture
def runtime(tmp_path: Path) -> RobotRuntime:
    env = EnvironmentConfig(state_dir=tmp_path / "state")
    runtime = RobotRuntime(env=env)
    # This file tests the command chain with an ARMED gate, so it says so
    # instead of inheriting whatever the bench's `motion_ready` happens to be:
    # on a robot declared not ready every move below would be refused by the
    # disarmed gate, and the test would be measuring the operator's switch.
    runtime.config.motion_ready = True
    runtime.start()
    yield runtime
    runtime.shutdown(clean=True, reason="test teardown")


class TestStartup:
    def test_startup_enters_ready(self, runtime: RobotRuntime) -> None:
        assert runtime.state.state is RobotState.READY
        assert runtime.startup_ok is True
        assert runtime.startup_report is not None
        assert runtime.startup_report.all_ok is True

    def test_startup_diagnostics_all_pass_in_sim(self, runtime: RobotRuntime) -> None:
        report = runtime.startup_report
        assert report is not None
        names = [c.name for c in report.checks]
        assert "config" in names and "esp32-link" in names and "battery" in names
        assert report.failed == []

    def test_boot_persisted(self, runtime: RobotRuntime, tmp_path: Path) -> None:
        assert runtime.state_store.value.boot_count == 1
        assert runtime.state_store.value.last_boot_mode == "dev"

    @pytest.mark.skipif(
        sys.platform.startswith("linux"),
        reason="asserts the off-Pi refusal; on a real Pi the guard must not fire",
    )
    def test_hardware_test_mode_refuses(self, tmp_path: Path) -> None:
        env = EnvironmentConfig(state_dir=tmp_path / "state")
        with pytest.raises(HardwareUnavailableError, match="Linux host"):
            RobotRuntime(mode=RobotMode.HARDWARE_TEST, env=env)


class TestCommandDispatch:
    def test_move_approved_and_command_timeout_armed(self, runtime: RobotRuntime) -> None:
        result = runtime.submit(RobotCommand.move(linear_mps=0.3))
        assert result.ok
        assert result.decision is not None and result.decision.approved
        assert runtime.watchdogs.command.armed

    def test_velocity_beyond_limit_rejected_before_gate(self, runtime: RobotRuntime) -> None:
        result = runtime.submit(RobotCommand.move(linear_mps=999.0))
        assert not result.ok
        assert "exceeds forward limit" in result.detail

    def test_stop_works(self, runtime: RobotRuntime) -> None:
        runtime.submit(RobotCommand.move(linear_mps=0.3))
        result = runtime.submit(RobotCommand.stop())
        assert result.ok
        assert not runtime.watchdogs.command.armed

    def test_estop_latches_state_and_gate(self, runtime: RobotRuntime) -> None:
        result = runtime.submit(RobotCommand.estop(reason="wall"))
        assert result.ok
        assert runtime.state.state is RobotState.ESTOP
        assert runtime.registry.motors.gate_state() is GateState.ESTOP

    def test_move_rejected_while_estop(self, runtime: RobotRuntime) -> None:
        runtime.submit(RobotCommand.estop())
        result = runtime.submit(RobotCommand.move(linear_mps=0.2))
        assert not result.ok
        assert "only ESTOP commands accepted" in result.detail

    def test_mission_planning(self, runtime: RobotRuntime) -> None:
        result = runtime.submit(RobotCommand.mission(text="patrol the dock"))
        assert result.ok
        assert result.plan is not None
        assert result.plan["strategy"] == "waypoint-loop"

    def test_unknown_mission_rejected(self, runtime: RobotRuntime) -> None:
        result = runtime.submit(RobotCommand.mission(text="dance on the ceiling"))
        assert not result.ok
        assert "mission requires payload" in result.detail

    def test_query_report(self, runtime: RobotRuntime) -> None:
        result = runtime.submit(RobotCommand.query())
        assert result.ok
        assert result.plan is not None
        assert result.plan["state"] == "ready"
        assert "health" in result.plan

    def test_command_result_event_published(self, runtime: RobotRuntime) -> None:
        seen: list[dict] = []
        runtime.bus.subscribe("command.result", lambda _t, p: seen.append(p))
        runtime.submit(RobotCommand.stop())
        assert seen[-1]["kind"] == "stop"
        assert seen[-1]["ok"] is True


class TestMoveHold:
    """One MOVE is a velocity HELD for a window, not a single frame.

    The controller reaches its target duty over several acceleration steps, so a
    request that sends one frame sends the first step of the ramp and reports a
    successful move while the wheels stay still - which on this chassis is not a
    theoretical outcome: the bench says these motors do not break stiction below
    duty ~60. The hold is what closes that gap, and `move_duration_s` is what
    bounds it.
    """

    @staticmethod
    def _frames(runtime: RobotRuntime) -> list[tuple[int, int, bool]]:
        return list(runtime.registry.esp32.link.link.motor_log)

    def test_the_hold_ramps_to_the_requested_duty(self, runtime: RobotRuntime) -> None:
        from app.core.commands import CommandKind

        runtime.config.commands.move_duration_s = 4.0
        result = runtime.submit(command=RobotCommand(
            kind=CommandKind.MOVE, payload={"direction": "forward"}))
        assert result.ok, result.detail
        for _ in range(60):
            runtime.tick(0.05)
        last = runtime.registry.esp32.last_motor
        assert last is not None
        duty = runtime.config.commands.move_speed_mps / runtime.config.calibration \
            .duty_to_speed_slope_mps
        # Both output pairs, not one: `staggered_start_enabled` in this build's
        # config holds the second one coasting for its delay and then brings it
        # to the same duty, so a straight command ends with both sides equal.
        assert last[0] == last[1] == pytest.approx(duty, abs=1)
        assert last[2] is False

    def test_named_forward_uses_right_first_then_both_at_full_duty(
        self, runtime: RobotRuntime
    ) -> None:
        from app.core.commands import CommandKind

        runtime.config.commands.move_duration_s = 4.0
        result = runtime.submit(command=RobotCommand(
            kind=CommandKind.MOVE, payload={"direction": "forward"}))
        assert result.ok, result.detail
        motion_limits = runtime.config.motion
        frames = self._frames(runtime)
        # The first frame is the first step of the ramp, not the requested duty,
        # and the left pair is still held at zero by the forward-start profile.
        assert frames[-1] == (0, round(motion_limits.acceleration_duty_per_s * 0.1),
                              False)
        for _ in range(60):
            runtime.tick(0.05)
        motion = [frame for frame in self._frames(runtime) if not frame[2]]
        first_left = next(index for index, frame in enumerate(motion) if frame[0] > 0)
        assert all(left == 0 and 0 < right <= motion_limits.forward_start_right_duty
                   for left, right, _brake in motion[:first_left])
        assert (100, 100, False) in motion

    def test_a_turn_sends_many_frames_and_finishes_with_a_brake(
        self, runtime: RobotRuntime
    ) -> None:
        from app.core.commands import CommandKind

        runtime.config.commands.move_duration_s = 1.0
        runtime.submit(command=RobotCommand(
            kind=CommandKind.MOVE, payload={"direction": "left"}))
        sent = len(self._frames(runtime))
        for _ in range(25):
            runtime.tick(0.05)
        frames = self._frames(runtime)
        # 1.0 s of hold is 20 refreshed frames, and then the halt.
        assert len(frames) - sent >= 15
        assert frames[-1] == (0, 0, True)
        assert runtime._move_hold is None

    def test_a_straight_forward_drive_runs_past_the_duration_while_the_way_is_clear(
        self, runtime: RobotRuntime
    ) -> None:
        """The operator's bug (2026-11-04): "motor run just 4 sec then stop".

        A timed forward gave up on a floor with metres of clear space in front of
        it. Straight-ahead now holds its velocity until the gate's own fresh
        sonar frame vetoes it, so the clock that bounds it is `cruise_max_s`.
        """
        from app.core.commands import CommandKind

        runtime.config.commands.move_duration_s = 1.0
        runtime.config.commands.cruise_max_s = 8.0
        assert runtime.submit(command=RobotCommand(
            kind=CommandKind.MOVE, payload={"direction": "forward"})).ok
        assert runtime._move_hold_stop_at is not None
        for _ in range(200):
            runtime.tick(0.05)
        assert runtime._move_hold is not None
        assert runtime.registry.esp32.last_motor != (0, 0, True)

    def test_a_cruise_that_never_meets_an_obstacle_still_ends_in_a_brake(
        self, runtime: RobotRuntime
    ) -> None:
        """An open field cannot be a licence to drive until the battery dies."""
        from app.core.commands import CommandKind

        runtime.config.commands.cruise_max_s = 8.0
        assert runtime.submit(command=RobotCommand(
            kind=CommandKind.MOVE, payload={"direction": "forward"})).ok
        runtime._move_hold_stop_at = time.monotonic() - 0.001
        runtime.tick(0.05)
        assert runtime._move_hold is None
        assert runtime.registry.esp32.last_motor == (0, 0, True)
        assert not runtime.watchdogs.command.armed

    def test_a_cruise_never_outlives_the_command_watchdog(
        self, runtime: RobotRuntime
    ) -> None:
        """The watchdog was armed from the command's issue time, which is already
        in the past by however long the voice turn took to produce the order."""
        from app.core.commands import CommandKind
        from app.main import _CRUISE_STOP_MARGIN_S

        runtime.config.commands.cruise_max_s = 8.0
        timeout_s = runtime.config.commands.move_timeout_s
        cmd = RobotCommand(kind=CommandKind.MOVE, payload={"direction": "forward"},
                           issued_at=time.time() - (timeout_s - 3.0))
        assert runtime.submit(cmd).ok
        # Three seconds of watchdog left is not eight seconds of cruise: the
        # window shrinks so the drive ends on its own brake, not on a latch the
        # operator has to RESET.
        assert runtime._move_hold_stop_at - time.monotonic() == pytest.approx(
            3.0 - _CRUISE_STOP_MARGIN_S, abs=0.2)

    def test_zero_velocity_does_not_arm_a_hold(self, runtime: RobotRuntime) -> None:
        runtime.submit(RobotCommand.move(linear_mps=0.0))
        assert runtime._move_hold is None
        runtime.tick(0.05)
        assert runtime._move_hold is None

    def test_stop_cancels_the_hold(self, runtime: RobotRuntime) -> None:
        from app.core.commands import CommandKind

        runtime.config.commands.move_duration_s = 5.0
        runtime.submit(command=RobotCommand(
            kind=CommandKind.MOVE, payload={"direction": "forward"}))
        for _ in range(5):
            runtime.tick(0.05)
        assert runtime._move_hold is not None
        runtime.submit(RobotCommand.stop())
        assert runtime._move_hold is None
        sent = len(self._frames(runtime))
        for _ in range(10):
            runtime.tick(0.05)
        # Nothing re-issued the velocity after the operator said stop.
        assert len(self._frames(runtime)) == sent

    def test_estop_cancels_the_hold(self, runtime: RobotRuntime) -> None:
        from app.core.commands import CommandKind

        runtime.config.commands.move_duration_s = 5.0
        runtime.submit(command=RobotCommand(
            kind=CommandKind.MOVE, payload={"direction": "forward"}))
        runtime.tick(0.05)
        runtime.submit(RobotCommand.estop(reason="bench"))
        assert runtime._move_hold is None
        for _ in range(5):
            runtime.tick(0.05)
        assert runtime._move_hold is None

    def test_the_command_watchdog_is_never_re_fed_by_a_hold(
        self, runtime: RobotRuntime
    ) -> None:
        # The loop that drives the wheels is not allowed to be the loop that
        # feeds its own watchdog: that would turn "a command went unanswered"
        # into a check that can never fire. AGENTS.md rule 1, measured.
        from app.core.commands import CommandKind

        runtime.config.commands.move_duration_s = 5.0
        runtime.submit(command=RobotCommand(
            kind=CommandKind.MOVE, payload={"direction": "forward"}))
        runtime.watchdogs.command._deadline = time.time() - 1.0
        events = runtime.tick(0.05)
        assert "watchdog-command" in events
        assert runtime.state.state is RobotState.ESTOP
        assert runtime._move_hold is None

    def test_ambiguous_held_refresh_latches_estop(
        self, runtime: RobotRuntime, monkeypatch
    ) -> None:
        from app.communication.link import LinkError

        result = runtime.submit(RobotCommand.move(linear_mps=0.3))
        assert result.ok

        def fail(_target, ctx=None, dt=0.1):  # noqa: ARG001
            raise LinkError("refresh ACK lost")

        monkeypatch.setattr(runtime.registry.motors, "set_velocity", fail)
        runtime.tick(0.05)
        assert runtime.state.state is RobotState.ESTOP
        assert runtime._move_hold is None
        assert not runtime.watchdogs.command.armed

    def test_a_move_is_refused_while_a_route_is_driving(self, runtime: RobotRuntime) -> None:
        from app.core.commands import CommandKind

        runtime._patrol_active = True
        result = runtime.submit(command=RobotCommand(
            kind=CommandKind.MOVE, payload={"direction": "forward"}))
        assert not result.ok
        assert "patrol route is driving" in result.detail
        assert runtime._move_hold is None


class TestForwardSideHold:
    @pytest.mark.parametrize("first,second", [("left", "right"), ("right", "left")])
    def test_each_update_preserves_the_other_side(
        self, runtime: RobotRuntime, first: str, second: str
    ) -> None:
        first_result = runtime.submit(RobotCommand.forward_side(first))
        assert first_result.ok, first_result.detail
        assert runtime._forward_side_speeds[first] > 0
        assert runtime._forward_side_speeds[second] == 0
        second_result = runtime.submit(RobotCommand.forward_side(second))
        assert second_result.ok, second_result.detail
        assert runtime._forward_side_speeds[first] == runtime._forward_side_speeds[second]
        for _ in range(25):
            runtime.tick(0.05)
        last = runtime.registry.esp32.last_motor
        assert last[0] == last[1] == 60
        assert last[2] is False

    def test_disabling_one_side_keeps_the_other_requested(self, runtime: RobotRuntime) -> None:
        runtime.submit(RobotCommand.forward_side("left"))
        runtime.submit(RobotCommand.forward_side("right"))
        result = runtime.submit(RobotCommand.forward_side("left", enabled=False))
        assert result.ok, result.detail
        assert runtime._forward_side_speeds["left"] == 0
        assert runtime._forward_side_speeds["right"] > 0
        assert runtime.registry.esp32.last_motor[0] == 0

    def test_different_side_speeds_are_merged(self, runtime: RobotRuntime) -> None:
        runtime.submit(RobotCommand.forward_side("left", speed_mps=0.4))
        result = runtime.submit(RobotCommand.forward_side("right", speed_mps=0.3))
        assert result.ok, result.detail
        assert runtime._move_hold.linear_mps == pytest.approx(0.35)
        assert runtime._move_hold.angular_rps == pytest.approx(
            -0.1 / runtime.config.calibration.track_width_m)

    def test_straight_forward_seeds_both_side_intents(self, runtime: RobotRuntime) -> None:
        runtime.submit(RobotCommand.move(linear_mps=0.4))
        result = runtime.submit(RobotCommand.forward_side("right", enabled=False))
        assert result.ok, result.detail
        assert runtime._forward_side_speeds == {"left": 0.4, "right": 0.0}

    def test_normal_move_replaces_the_side_intents(self, runtime: RobotRuntime) -> None:
        runtime.submit(RobotCommand.forward_side("left"))
        result = runtime.submit(RobotCommand.move(linear_mps=-0.2))
        assert result.ok, result.detail
        assert runtime._forward_side_speeds == {"left": 0.0, "right": 0.0}
        result = runtime.submit(RobotCommand.forward_side("right"))
        assert result.ok, result.detail
        assert runtime._forward_side_speeds["left"] == 0

    @pytest.mark.parametrize("stop", [RobotCommand.stop, RobotCommand.estop])
    def test_stop_and_estop_clear_both_intents(self, runtime: RobotRuntime, stop) -> None:
        runtime.submit(RobotCommand.forward_side("left"))
        runtime.submit(RobotCommand.forward_side("right"))
        runtime.submit(stop())
        assert runtime._move_hold is None
        assert runtime._forward_side_speeds == {"left": 0.0, "right": 0.0}
        count = len(TestMoveHold._frames(runtime))
        for _ in range(5):
            runtime.tick(0.05)
        assert len(TestMoveHold._frames(runtime)) == count

    def test_expiry_clears_intents_before_a_later_update(self, runtime: RobotRuntime) -> None:
        runtime.config.commands.move_duration_s = 0.1
        runtime.submit(RobotCommand.forward_side("left"))
        runtime.tick(0.05)
        runtime.tick(0.05)
        assert runtime._forward_side_speeds == {"left": 0.0, "right": 0.0}
        assert runtime.registry.esp32.last_motor == (0, 0, True)
        assert not runtime.watchdogs.command.armed
        result = runtime.submit(RobotCommand.forward_side("right"))
        assert result.ok, result.detail
        assert runtime._forward_side_speeds["left"] == 0

    def test_disabling_both_sides_stops_without_a_watchdog_latch(
        self, runtime: RobotRuntime
    ) -> None:
        runtime.submit(RobotCommand.forward_side("left"))
        runtime.submit(RobotCommand.forward_side("left", enabled=False))
        assert runtime._move_hold is None
        assert not runtime.watchdogs.command.armed
        assert runtime.registry.esp32.last_motor == (0, 0, True)

    def test_gate_veto_discards_both_intents(self, runtime: RobotRuntime) -> None:
        runtime.submit(RobotCommand.forward_side("left"))
        runtime.registry.motors.service.gate.disarm("test")
        result = runtime.submit(RobotCommand.forward_side("right"))
        assert not result.ok
        assert runtime._move_hold is None
        assert runtime._forward_side_speeds == {"left": 0.0, "right": 0.0}
        assert runtime.registry.esp32.last_motor == (0, 0, True)

    def test_chip_refusal_discards_both_intents(self, runtime: RobotRuntime) -> None:
        runtime.submit(RobotCommand.forward_side("left"))
        runtime.registry.esp32.link.link.watchdog_stall = True
        result = runtime.submit(RobotCommand.forward_side("right"))
        assert not result.ok
        assert runtime._forward_side_speeds == {"left": 0.0, "right": 0.0}
        assert runtime.registry.esp32.last_motor == (0, 0, True)

    def test_watchdog_clears_intents_without_self_feeding(self, runtime: RobotRuntime) -> None:
        runtime.submit(RobotCommand.forward_side("left"))
        runtime.submit(RobotCommand.forward_side("right"))
        runtime.watchdogs.command._deadline = time.time() - 1.0
        runtime.tick(0.05)
        assert runtime.state.state is RobotState.ESTOP
        assert runtime._forward_side_speeds == {"left": 0.0, "right": 0.0}

    def test_link_failure_halts_and_discards_intents(
        self, runtime: RobotRuntime, monkeypatch
    ) -> None:
        from app.communication.link import LinkError

        runtime.submit(RobotCommand.forward_side("left"))

        def fail(_target):
            raise LinkError("ACK lost")

        monkeypatch.setattr(runtime.registry.motors, "set_velocity", fail)
        result = runtime.submit(RobotCommand.forward_side("right"))
        assert not result.ok
        assert runtime.state.state is RobotState.ESTOP
        assert runtime._forward_side_speeds == {"left": 0.0, "right": 0.0}

    def test_merged_yaw_limit_is_checked_before_sending(self, runtime: RobotRuntime) -> None:
        runtime.submit(RobotCommand.forward_side("left", speed_mps=0.1))
        count = len(TestMoveHold._frames(runtime))
        result = runtime.submit(RobotCommand.forward_side("right", speed_mps=0.9))
        assert not result.ok
        assert "yaw limit" in result.detail
        assert len(TestMoveHold._frames(runtime)) == count
        assert runtime._forward_side_speeds == {"left": 0.1, "right": 0.0}

    def test_patrol_ownership_is_respected(self, runtime: RobotRuntime) -> None:
        runtime._patrol_active = True
        result = runtime.submit(RobotCommand.forward_side("left"))
        assert not result.ok
        assert "patrol route is driving" in result.detail
        assert runtime._move_hold is None

    def test_loaded_route_owns_motors_before_its_first_tick(self, runtime: RobotRuntime) -> None:
        _patrol_ready(runtime)
        TestPatrolStepping()._load(runtime)
        assert not runtime._patrol_active
        count = len(TestMoveHold._frames(runtime))
        result = runtime.submit(RobotCommand.forward_side("left"))
        assert not result.ok
        assert "patrol route is driving" in result.detail
        assert len(TestMoveHold._frames(runtime)) == count
        assert runtime._move_hold is None

    def test_a_route_loaded_during_a_hold_waits_for_the_hold_to_end(
        self, runtime: RobotRuntime, monkeypatch
    ) -> None:
        result = runtime.submit(RobotCommand.forward_side("left"))
        assert result.ok, result.detail
        _patrol_ready(runtime)
        TestPatrolStepping()._load(runtime)
        calls = []
        real_tick = runtime.registry.navigation.tick

        def tick():
            calls.append(True)
            return real_tick()

        monkeypatch.setattr(runtime.registry.navigation, "tick", tick)
        runtime.tick(0.05)
        assert calls == []
        assert not runtime._patrol_active
        # Release the hold through the runtime's own seam. A STOP would also
        # unload the route - which is exactly what `_disarm_patrol_route` is for
        # - and then this test would be measuring a stopped patrol instead of
        # the hold that blocked the tick.
        runtime._clear_move_hold("test: hold window ended")
        runtime._step_patrol(1)
        assert calls == [True]

    @pytest.mark.parametrize("kind", ["stop", "estop"])
    def test_touchscreen_halt_clears_side_intents(
        self, runtime: RobotRuntime, monkeypatch, kind: str
    ) -> None:
        from types import SimpleNamespace

        runtime.submit(RobotCommand.forward_side("left"))
        feed = SimpleNamespace(drain_commands=lambda: [{"cmd": kind}], stop_prober=lambda: None)
        monkeypatch.setattr(runtime, "status_feed", feed)
        runtime._handle_ui_commands()
        assert runtime._move_hold is None
        assert runtime._forward_side_speeds == {"left": 0.0, "right": 0.0}


class TestNoDriveCommandGuard:
    """`submit()` itself refuses motion when the process has no drive system.

    The runtime is built in dev mode and then given the vision-only wiring - the
    composition root is covered in `test_vision_only_mode.py`, and it cannot be
    built off a Pi. What is under test here is the dispatch boundary: the
    refusal happens in application logic, so it does not depend on the screen,
    the voice regex, or a language model recognising its own limits.
    """

    @pytest.fixture
    def no_drive(self, runtime: RobotRuntime) -> RobotRuntime:
        from app.controllers.disabled import (
            DisabledMissionController,
            DisabledNavigationController,
        )

        runtime.registry.motion_available = False
        runtime.registry.mission = DisabledMissionController()
        runtime.registry.navigation = DisabledNavigationController(
            runtime.registry.motors
        )
        return runtime

    def test_a_velocity_command_is_refused_before_the_gate(
        self, no_drive: RobotRuntime
    ) -> None:
        result = no_drive.submit(RobotCommand.move(linear_mps=0.3))
        assert result.ok is False
        assert result.motion_refused is True
        assert "vision-only" in result.detail
        assert no_drive.watchdogs.command.armed is False
        # The motor controller was never reached, so no decision was even made.
        assert no_drive.registry.motors.last_decision() is None

    def test_side_intents_are_refused_without_a_drive_system(self, no_drive: RobotRuntime) -> None:
        result = no_drive.submit(RobotCommand.forward_side("left"))
        assert not result.ok
        assert result.motion_refused
        assert no_drive.registry.motors.last_decision() is None
        assert no_drive._forward_side_speeds == {"left": 0.0, "right": 0.0}

    def test_a_mission_is_refused_before_any_planner(
        self, no_drive: RobotRuntime
    ) -> None:
        from app.hardware.disabled import MotionDisabledError
        from app.navigation.models import Waypoint

        result = no_drive.submit(RobotCommand.mission(text="patrol the dock"))
        assert result.ok is False
        assert result.motion_refused is True
        assert result.plan is None
        assert no_drive.registry.mission.records() == []
        # And the object that would follow a plan up cannot be armed either.
        with pytest.raises(MotionDisabledError):
            no_drive.registry.navigation.route(
                [Waypoint(label="wp1", x_m=1.0, y_m=0.0)]
            )

    def test_halting_and_asking_survive_the_guard(
        self, no_drive: RobotRuntime
    ) -> None:
        assert no_drive.submit(RobotCommand.stop()).ok is True
        query = no_drive.submit(RobotCommand.query())
        assert query.ok is True
        assert query.motion_refused is False
        assert no_drive.submit(RobotCommand.estop(reason="bench")).ok is True

    def test_an_utterance_that_is_not_a_motion_request_is_not_refused_as_one(
        self, no_drive: RobotRuntime
    ) -> None:
        # The boundary the brief cares about: a request that contains no mission
        # must keep failing the way it always did, so the advisory model can
        # still take the turn. Answering "I cannot move" to a question would
        # break the one thing this mode is for.
        result = no_drive.submit(RobotCommand.mission(text="dance on the ceiling"))
        assert result.motion_refused is False
        assert "mission requires payload" in result.detail

    def test_the_refusal_is_published_on_the_bus(
        self, no_drive: RobotRuntime
    ) -> None:
        seen: list[dict] = []
        no_drive.bus.subscribe("command.result", lambda _t, p: seen.append(p))
        no_drive.submit(RobotCommand.mission(text="follow me"))
        assert seen[-1]["ok"] is False
        assert "vision-only" in seen[-1]["detail"]


def _protecting_runtime(tmp_path, monkeypatch) -> RobotRuntime:
    """A runtime whose battery motion protection is EXPLICITLY on (the model
    default) regardless of robot.default.yaml's advisory override."""
    base = load_robot_config()
    base.battery.protect_motion = True
    monkeypatch.setattr("app.main.load_robot_config", lambda _path: base)
    env = EnvironmentConfig(state_dir=tmp_path / "state")
    runtime = RobotRuntime(env=env)
    runtime.start()
    return runtime


class TestWatchdogIntegration:
    def test_command_timeout_triggers_estop(self, runtime: RobotRuntime) -> None:
        runtime.submit(RobotCommand.move(linear_mps=0.2))
        assert runtime.watchdogs.command.armed
        runtime.watchdogs.command._deadline = time.time() - 1.0  # force expiry
        events = runtime.tick(0.05)
        assert "watchdog-command" in events
        assert runtime.state.state is RobotState.ESTOP
        assert runtime.registry.motors.gate_state() is GateState.ESTOP

    def test_low_battery_triggers_estop(self, tmp_path, monkeypatch) -> None:
        runtime = _protecting_runtime(tmp_path, monkeypatch)
        runtime.hardware.battery.set_voltage(6_000)  # below critical 6200
        events = [
            e
            for _ in range(25)
            for e in runtime.tick(0.05)
        ]
        assert any(e.startswith("estop-battery-") for e in events)
        assert runtime.state.state is RobotState.ESTOP
        runtime.shutdown(clean=True, reason="test teardown")

    def test_battery_estop_is_latched(self, tmp_path, monkeypatch) -> None:
        runtime = _protecting_runtime(tmp_path, monkeypatch)
        runtime.hardware.battery.set_voltage(6_000)
        for _ in range(25):
            runtime.tick(0.05)
        assert runtime.state.state is RobotState.ESTOP
        result = runtime.submit(RobotCommand.move(linear_mps=0.1))
        assert not result.ok
        runtime.shutdown(clean=True, reason="test teardown")

    def test_low_battery_advisory_does_not_estop(self, runtime: RobotRuntime) -> None:
        # robot.default.yaml carries protect_motion=false (operator override):
        # battery is advisory, telemetry real, motion NOT vetoed.
        runtime.hardware.battery.set_voltage(6_000)
        events = [e for _ in range(25) for e in runtime.tick(0.05)]
        assert not any(e.startswith("estop-battery-") for e in events)
        assert runtime.state.state is RobotState.READY
        result = runtime.submit(RobotCommand.move(linear_mps=0.1))
        assert result.ok


class TestGracefulShutdown:
    def test_shutdown_is_clean_and_persisted(self, runtime: RobotRuntime) -> None:
        runtime.shutdown(clean=True, reason="test shutdown")
        assert runtime.state.state is RobotState.SHUTDOWN
        assert runtime.state_store.value.last_shutdown_clean is True
        assert not runtime._started

    def test_shutdown_idempotent(self, runtime: RobotRuntime) -> None:
        runtime.shutdown(clean=True)
        runtime.shutdown(clean=True)  # must not raise
        assert runtime.state.state is RobotState.SHUTDOWN

    def test_tick_before_shutdown_does_not_error(self, runtime: RobotRuntime) -> None:
        runtime.tick(0.05)
        assert runtime.state.state in (RobotState.READY, RobotState.ESTOP)


class TestHeartbeatBootGrace:
    """The heartbeat clock starts at first contact, not at process start.

    Measured on the bench: opening /dev/ttyACM0 resets the ESP32, so it boots
    after the Pi is already ticking. Arming the watchdog in start() expired
    ~2 s into every single boot and latched an e-stop on a link that had never
    had the chance to answer - `no heartbeat for >2.0s` followed immediately by
    `recovered (feed after expiry)`.
    """

    def _silent_link(self, runtime: RobotRuntime) -> None:
        runtime.registry.esp32.heartbeat_ok = lambda: False

    @staticmethod
    def _tick_past_heartbeat(runtime: RobotRuntime, tick_s: float = 0.05) -> None:
        """Run enough ticks to reach the heartbeat cadence (0.5 s / 0.05 s)."""
        every = max(1, round(runtime.config.esp32.heartbeat_interval_s / tick_s))
        for _ in range(every):
            runtime.tick(tick_s)

    def test_a_silent_link_during_the_grace_window_does_not_latch(
        self, runtime: RobotRuntime
    ) -> None:
        self._silent_link(runtime)
        runtime._heartbeat_deadline = time.monotonic() + 30.0
        self._tick_past_heartbeat(runtime)
        assert runtime.watchdogs.heartbeat.armed is False
        assert runtime.state.state is RobotState.READY

    def test_the_watchdog_arms_on_first_contact(
        self, runtime: RobotRuntime
    ) -> None:
        assert runtime.watchdogs.heartbeat.armed is False
        self._tick_past_heartbeat(runtime)  # simulation link answers
        assert runtime.watchdogs.heartbeat.armed is True
        assert runtime.state.state is RobotState.READY

    def test_an_expired_grace_window_arms_anyway(
        self, runtime: RobotRuntime
    ) -> None:
        # A chip that never answers must not buy a permanent free pass.
        self._silent_link(runtime)
        runtime._heartbeat_deadline = time.monotonic() - 1.0
        self._tick_past_heartbeat(runtime)
        assert runtime.watchdogs.heartbeat.armed is True

    def test_a_link_that_dies_after_contact_still_stops_the_robot(
        self, runtime: RobotRuntime
    ) -> None:
        self._tick_past_heartbeat(runtime)
        assert runtime.watchdogs.heartbeat.armed is True
        self._silent_link(runtime)
        runtime.watchdogs.heartbeat._last_feed = time.monotonic() - 99.0
        events = runtime.tick(0.05)
        assert "watchdog-esp32-heartbeat" in events
        assert runtime.state.state is RobotState.ESTOP
        assert runtime.registry.motors.gate_state() is GateState.ESTOP

    def test_start_does_not_arm_the_watchdog_itself(
        self, runtime: RobotRuntime
    ) -> None:
        # `start()` ticks nothing, so arming there is exactly the old bug.
        assert runtime.watchdogs.heartbeat.armed is False
        assert runtime._heartbeat_deadline > 0.0


def _patrol_ready(runtime: RobotRuntime) -> RobotRuntime:
    """Enable the two operator switches a patrol needs, explicitly.

    A patrol drives only when `navigation.enabled`, the drive is declared
    ready and the route is operator-configured; the tests state the first two
    rather than inheriting whatever the running config happens to hold.
    """
    runtime.config.navigation.enabled = True
    return runtime


class TestPatrolStepping:
    """The loop that owns the link has to step the loaded route.

    `bridge.start_patrol()` plans a route and hands it to the navigation
    engine; before `_step_patrol` nothing ever asked that engine to run, so a
    patrol was a route sitting loaded while the robot stood still. These tests
    pin the four conditions it steps on, and the halt it owes when it stops.
    """

    def _load(self, runtime: RobotRuntime) -> None:
        from app.navigation.models import Waypoint

        runtime.registry.navigation.route([
            Waypoint(label="kitchen", x_m=1.5, y_m=0.0, source="configured"),
            Waypoint(label="desk", x_m=1.5, y_m=1.0, source="configured"),
        ])

    def test_a_route_nobody_configured_is_unloaded_not_driven(
        self, runtime: RobotRuntime
    ) -> None:
        # The planner's built-in coordinates are SIMULATED placeholders. A route
        # carrying them must never move the wheels, whichever loader put it here,
        # and it must be unloaded rather than left loaded - a route that is
        # loaded and never stepped would also refuse every manual command.
        from app.navigation.models import Waypoint

        _patrol_ready(runtime)
        runtime.registry.navigation.route([Waypoint(label="w1", x_m=1.0, y_m=0.0)])
        assert runtime._step_patrol(1) is None
        assert runtime._patrol_active is False
        assert runtime.registry.navigation.has_route() is False

    def test_no_route_is_stepped_without_a_route(self, runtime: RobotRuntime) -> None:
        _patrol_ready(runtime)
        assert runtime._step_patrol(1) is None
        assert runtime._patrol_active is False

    def test_it_only_steps_on_the_scan_cadence(self, runtime: RobotRuntime) -> None:
        _patrol_ready(runtime)
        self._load(runtime)
        runtime._tick_count = 4
        assert runtime._step_patrol(3) is None  # 4 % 3 -> off-cadence
        runtime._tick_count = 6
        assert runtime._step_patrol(3) is not None  # 6 % 3 -> one cycle

    def test_a_disabled_navigation_layer_is_not_stepped(self, runtime: RobotRuntime) -> None:
        # `robot.default.yaml` ships navigation enabled (the route itself is what
        # keeps the wheels still), so switch the layer off explicitly instead of
        # trusting the default.
        runtime.config.navigation.enabled = False
        self._load(runtime)  # route loaded, autonomy switched OFF
        assert runtime._step_patrol(1) is None
        assert runtime._patrol_active is False

    def test_a_not_ready_drive_system_is_not_stepped(self, runtime: RobotRuntime) -> None:
        # While motion_ready is false the gate is DISARMED. Stepping anyway
        # would spend a sonar scan and a refused frame every 150 ms.
        _patrol_ready(runtime)
        runtime.config.motion_ready = False
        self._load(runtime)
        assert runtime._step_patrol(1) is None

    def test_tick_reports_a_navigation_event_while_a_route_runs(
        self, runtime: RobotRuntime
    ) -> None:
        _patrol_ready(runtime)
        self._load(runtime)
        events = [e for _ in range(6) for e in runtime.tick(0.05)]
        assert any(e.startswith("navigation-") for e in events)
        assert runtime._patrol_active is True

    def test_an_ended_route_commands_exactly_one_halt(self, runtime: RobotRuntime) -> None:
        halts: list[int] = []
        nav = runtime.registry.navigation
        real_stop = nav.stop
        nav.stop = lambda: (halts.append(1), real_stop())[1]  # type: ignore[method-assign]
        runtime._patrol_active = True  # it was running, and now the plan is gone
        assert runtime._step_patrol(1) is None
        assert halts == [1]
        assert runtime._patrol_active is False
        assert runtime._step_patrol(1) is None
        assert halts == [1]  # the halt is owed once, not every idle tick

    def test_a_failing_cycle_halts_and_never_raises(
        self, runtime: RobotRuntime
    ) -> None:
        _patrol_ready(runtime)
        self._load(runtime)
        nav = runtime.registry.navigation
        halts: list[int] = []
        real_stop = nav.stop
        nav.stop = lambda: (halts.append(1), real_stop())[1]  # type: ignore[method-assign]

        def explode(*_a: object, **_k: object):
            raise RuntimeError("planner blew up")

        nav.tick = explode  # type: ignore[method-assign]
        assert runtime._step_patrol(1) == "failed"
        assert halts == [1]
        assert runtime._patrol_active is False

    def test_a_patrol_intent_goes_through_the_gate(self, runtime: RobotRuntime) -> None:
        # AGENTS.md rule 1: the only allowed path is engine -> controller ->
        # gate -> link. A stepped route must leave a gate decision behind.
        _patrol_ready(runtime)
        self._load(runtime)
        for _ in range(6):
            runtime.tick(0.05)
        assert runtime.registry.motors.last_decision() is not None


def _heard(spoken: list[str], text: str, timeout_s: float = 2.0) -> bool:
    """Wait for one announcement to leave the drive thread.

    `announce` runs on its own thread on purpose (a spoken sentence costs seconds
    and must never sit between the loop and the ESP32 heartbeat), so the test
    joins that thread rather than assuming it already ran.
    """
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if text in spoken:
            return True
        time.sleep(0.005)
    return False


def _speaking(runtime: RobotRuntime) -> list[str]:
    from types import SimpleNamespace

    spoken: list[str] = []
    # Only the announcement path is under test, so the microphone side of the
    # service is present but permanently silent (`drain_requests` is what `tick`
    # polls). Nothing here fakes a spoken answer: `announce` is the real sink.
    runtime.voice_service = SimpleNamespace(announce=spoken.append,
                                            drain_requests=lambda: [],
                                            reply=lambda text: None,
                                            reply_fragment=lambda text: None,
                                            ignore=lambda reason: None,

                                            stop=lambda: None)
    return spoken


class TestDriveWatch:
    """A drive the gate stops is spoken, and the four sonars decide what follows.

    The operator's words on the bench: "check sensor, if much space start moving,
    if some error tell error, speak nothing fake", and on moving "object detected,
    check all sensors, make decision, change direction as per the reading". Nothing
    here overrides the safety gate: these tests read the same mock sonar array the
    gate reads, so every veto is the real one.
    """

    @staticmethod
    def _sonar(runtime: RobotRuntime, **distances: float | None) -> None:
        runtime.health.ultrasonic.distances_cm.update(distances)

    def test_a_clear_bench_starts_a_drive_and_manoeuvres_nothing(
        self, runtime: RobotRuntime
    ) -> None:
        from app.core.commands import CommandKind

        self._sonar(runtime, front_left=60.0, front_center=60.0,
                    front_right=60.0, rear=90.0)
        runtime.config.commands.move_duration_s = 2.0
        assert runtime.submit(command=RobotCommand(
            kind=CommandKind.MOVE, payload={"direction": "forward"})).ok
        for _ in range(45):
            runtime.tick(0.05)
        # No veto ever landed, so no reorient was invented - and 45 ticks of clear
        # bench is not a reason to stop either. The drive is still asking.
        assert runtime._drive_manoeuvre is None
        assert runtime._move_hold is not None
        runtime._move_hold_stop_at = time.monotonic() - 0.001
        runtime.tick(0.05)
        assert runtime._move_hold is None
        assert runtime._drive_manoeuvre is None
        assert runtime.registry.esp32.last_motor == (0, 0, True)

    def test_a_vetoed_drive_says_the_obstacle_and_backs_away(
        self, runtime: RobotRuntime
    ) -> None:
        from app.core.commands import CommandKind

        self._sonar(runtime, front_left=60.0, front_center=60.0,
                    front_right=60.0, rear=90.0)
        runtime.config.commands.move_duration_s = 4.0
        spoken = _speaking(runtime)
        assert runtime.submit(command=RobotCommand(
            kind=CommandKind.MOVE, payload={"direction": "forward"})).ok
        for _ in range(3):
            runtime.tick(0.05)
        assert runtime._drive_manoeuvre is None

        # Something walks into the centre beam mid-drive. The gate brakes on its
        # own frame; the watch only has to speak it and pick a legal direction.
        self._sonar(runtime, front_center=12.0)
        runtime.tick(0.05)
        assert _heard(spoken, "आगे की ओर 12 सेंटीमीटर पर रुकावट है। मैं रुक गया हूँ। "
                              "पीछे हट रहा हूँ।")
        # The refused forward drive is gone; what is held now is the reverse the
        # four sonars chose, and it is a normal MOVE through the same gate.
        manoeuvre = runtime._drive_manoeuvre
        assert manoeuvre is not None and manoeuvre.phase == "reverse"
        assert manoeuvre.direction == "backward"
        assert runtime._move_hold is not None
        assert runtime._move_hold.linear_mps < 0.0

    def test_the_response_is_bounded_and_ends_by_the_clock(
        self, runtime: RobotRuntime
    ) -> None:
        """Reverse once, re-read, then stop - never a second reverse.

        The obstacle stays in front the whole time. A robot that keeps re-issuing
        the manoeuvre that just failed would back up in pulses unattended, so the
        resume step must answer a still-blocked front with a stop and a sentence.
        """
        from app.core.commands import CommandKind

        self._sonar(runtime, front_left=60.0, front_center=60.0,
                    front_right=60.0, rear=90.0)
        runtime.config.commands.move_duration_s = 6.0
        spoken = _speaking(runtime)
        runtime.submit(command=RobotCommand(
            kind=CommandKind.MOVE, payload={"direction": "forward"}))
        runtime.tick(0.05)
        self._sonar(runtime, front_center=12.0)
        runtime.tick(0.05)
        assert runtime._drive_manoeuvre is not None

        # Outlast the reverse window, the handover, and the resume's own window.
        for _ in range(90):
            runtime.tick(0.05)
        assert runtime._drive_manoeuvre is None
        assert runtime._move_hold is None
        assert runtime.registry.esp32.last_motor == (0, 0, True)
        # One obstacle sentence, one reverse sentence, one repeat of the obstacle -
        # deduplicated, because nothing changed on the bench in between.
        assert spoken.count("आगे की ओर 12 सेंटीमीटर पर रुकावट है। मैं रुक गया हूँ। "
                            "पीछे हट रहा हूँ।") == 1

    def test_after_backing_clear_it_heads_for_the_open_beam(
        self, runtime: RobotRuntime
    ) -> None:
        from app.core.commands import CommandKind

        self._sonar(runtime, front_left=60.0, front_center=60.0,
                    front_right=60.0, rear=90.0)
        runtime.config.commands.move_duration_s = 6.0
        spoken = _speaking(runtime)
        runtime.submit(command=RobotCommand(
            kind=CommandKind.MOVE, payload={"direction": "forward"}))
        runtime.tick(0.05)
        self._sonar(runtime, front_center=12.0)
        runtime.tick(0.05)
        # The obstacle leaves, and the left beam has 50 cm more than the centre -
        # a full front threshold of lead, which is what makes a turn a decision
        # rather than a wander.
        self._sonar(runtime, front_left=90.0, front_center=40.0, front_right=50.0)

        for _ in range(30):
            runtime.tick(0.05)
            if (runtime._drive_manoeuvre is not None
                    and runtime._drive_manoeuvre.phase == "resume"):
                break
        assert runtime._drive_manoeuvre is not None
        assert runtime._drive_manoeuvre.direction == "left"
        assert _heard(spoken, "आगे 90 सेंटीमीटर जगह है। मैं बाईं ओर मुड़ रहा हूँ।")

    def test_a_dark_sonar_array_is_reported_as_dark_and_stays_stopped(
        self, runtime: RobotRuntime
    ) -> None:
        """Live bench condition, 2026-11-03: 0/4 channels echo.

        Nothing may claim a clearance it did not read, and no direction may be
        chosen from a sensor that is not answering.
        """
        from app.core.commands import CommandKind

        self._sonar(runtime, front_left=60.0, front_center=60.0,
                    front_right=60.0, rear=90.0)
        runtime.config.commands.move_duration_s = 4.0
        spoken = _speaking(runtime)
        runtime.submit(command=RobotCommand(
            kind=CommandKind.MOVE, payload={"direction": "forward"}))
        runtime.tick(0.05)
        self._sonar(runtime, front_left=None, front_center=None,
                    front_right=None, rear=None)
        runtime.tick(0.05)
        assert _heard(spoken, "मेरे सेंसर सही readings नहीं दे रहे, इसलिए मैं रुका "
                              "हुआ हूँ।")
        assert runtime._drive_manoeuvre is None
        assert runtime._move_hold is None

    def test_one_dead_front_beam_promises_no_reverse_the_board_would_refuse(
        self, runtime: RobotRuntime
    ) -> None:
        """The 21:28:57 bench log, closed.

        `front_right` had not echoed since boot while the rear read 19 cm, so the
        watch used to answer "forward refused" with a reverse - and the ESP32
        refused `L=-50 R=-50` on `SONAR_FAULT`, because its motion hold covers
        *every* beam. The operator heard "पीछे हट रहा हूँ" from a robot that could not
        move at all. With one channel dark there is no direction to offer.
        """
        from app.core.commands import CommandKind

        # Four beams echoing, so the drive is accepted and the hold goes in - the
        # state the board was in at boot.
        self._sonar(runtime, front_left=126.0, front_center=297.0,
                    front_right=190.0, rear=19.0)
        runtime.config.commands.move_duration_s = 4.0
        spoken = _speaking(runtime)
        assert runtime.submit(command=RobotCommand(
            kind=CommandKind.MOVE, payload={"direction": "forward"})).ok
        runtime.tick(0.05)
        assert runtime._drive_manoeuvre is None
        assert runtime._move_hold is not None

        # front_right then stops answering, as it has since. The gate brakes on its
        # own frame; the watch must speak the dark channel and offer nothing.
        self._sonar(runtime, front_right=None)
        runtime.tick(0.05)
        assert _heard(spoken, "मेरे सेंसर सही readings नहीं दे रहे, इसलिए मैं रुका "
                              "हुआ हूँ।")
        assert runtime._drive_manoeuvre is None
        assert runtime._move_hold is None
        assert runtime.registry.esp32.last_motor == (0, 0, True)

    def test_a_veto_during_a_manoeuvre_ends_the_whole_response(
        self, runtime: RobotRuntime
    ) -> None:
        from app.core.commands import CommandKind

        self._sonar(runtime, front_left=60.0, front_center=60.0,
                    front_right=60.0, rear=90.0)
        runtime.config.commands.move_duration_s = 6.0
        spoken = _speaking(runtime)
        runtime.submit(command=RobotCommand(
            kind=CommandKind.MOVE, payload={"direction": "forward"}))
        runtime.tick(0.05)
        self._sonar(runtime, front_center=12.0)
        runtime.tick(0.05)
        assert runtime._drive_manoeuvre is not None
        # Now the rear closes in while it is still backing up.
        self._sonar(runtime, rear=9.0)
        runtime.tick(0.05)
        assert runtime._drive_manoeuvre is None
        assert runtime._move_hold is None
        assert _heard(spoken, "पीछे की ओर 9 सेंटीमीटर पर रुकावट है। मैं रुक गया हूँ।")

    def test_stop_cancels_a_manoeuvre_in_flight(self, runtime: RobotRuntime) -> None:
        from app.core.commands import CommandKind

        self._sonar(runtime, front_left=60.0, front_center=60.0,
                    front_right=60.0, rear=90.0)
        runtime.config.commands.move_duration_s = 6.0
        _speaking(runtime)
        runtime.submit(command=RobotCommand(
            kind=CommandKind.MOVE, payload={"direction": "forward"}))
        runtime.tick(0.05)
        self._sonar(runtime, front_center=12.0)
        runtime.tick(0.05)
        assert runtime._drive_manoeuvre is not None
        runtime.submit(RobotCommand.stop())
        assert runtime._drive_manoeuvre is None
        assert runtime._move_hold is None
        for _ in range(20):
            runtime.tick(0.05)
        assert runtime._drive_manoeuvre is None
        assert runtime._move_hold is None

    def test_e_stop_cancels_a_manoeuvre_in_flight(self, runtime: RobotRuntime) -> None:
        from app.core.commands import CommandKind

        self._sonar(runtime, front_left=60.0, front_center=60.0,
                    front_right=60.0, rear=90.0)
        runtime.config.commands.move_duration_s = 6.0
        _speaking(runtime)
        runtime.submit(command=RobotCommand(
            kind=CommandKind.MOVE, payload={"direction": "forward"}))
        runtime.tick(0.05)
        self._sonar(runtime, front_center=12.0)
        runtime.tick(0.05)
        assert runtime._drive_manoeuvre is not None
        runtime.submit(RobotCommand.estop(reason="bench"))
        assert runtime._drive_manoeuvre is None
        assert runtime.state.state is RobotState.ESTOP

    def test_the_same_sentence_is_not_spoken_twice(self, runtime: RobotRuntime) -> None:
        spoken = _speaking(runtime)
        runtime._speak_drive("एक बात")
        assert _heard(spoken, "एक बात")
        runtime._speak_drive("एक बात")
        assert len(spoken) == 1

    def test_a_drive_watch_can_be_switched_off(self, runtime: RobotRuntime) -> None:
        """`drive.enabled: false` must leave the gate's brake exactly as it was."""
        from app.core.commands import CommandKind
        from app.safety.drive_watch import DriveWatch

        runtime.config.drive.enabled = False
        runtime.drive_watch = DriveWatch(runtime.config)
        self._sonar(runtime, front_left=60.0, front_center=60.0,
                    front_right=60.0, rear=90.0)
        runtime.config.commands.move_duration_s = 4.0
        spoken = _speaking(runtime)
        runtime.submit(command=RobotCommand(
            kind=CommandKind.MOVE, payload={"direction": "forward"}))
        runtime.tick(0.05)
        self._sonar(runtime, front_center=12.0)
        runtime.tick(0.05)
        assert runtime._drive_manoeuvre is None
        assert runtime._move_hold is None
        assert spoken == []

    def test_a_spoken_backward_drives_both_wheel_pairs(
        self, runtime: RobotRuntime
    ) -> None:
        """The operator's first ask: reverse uses the same four-motor pipeline.

        A straight command is not one bridge: both output pairs get a duty, and
        `last_motor` is what the ESP32 was actually framed with.
        """
        from app.core.commands import CommandKind

        self._sonar(runtime, front_left=60.0, front_center=60.0,
                    front_right=60.0, rear=90.0)
        runtime.config.commands.move_duration_s = 4.0
        assert runtime.submit(command=RobotCommand(
            kind=CommandKind.MOVE, payload={"direction": "backward"})).ok
        for _ in range(60):
            runtime.tick(0.05)
        frames = list(runtime.registry.esp32.link.link.motor_log)
        driven = [frame for frame in frames if not frame[2]]
        # A reverse frames both bridges with the same negative duty - the sign is
        # the direction, and both channels carrying it is the four-motor pipeline.
        assert any(frame[0] < 0 and frame[1] < 0 for frame in driven), driven[-5:]
        assert all(frame[0] == frame[1] for frame in driven if frame[0] or frame[1])
        last = runtime.registry.esp32.last_motor
        assert last is not None and last[0] == last[1] != 0
        assert last[2] is False



class TestOperatorOwnsTheWheel:
    """A human motion command pauses autonomous roaming and keeps it paused.

    Measured before this guard (2026-11-23, dev loop): an operator STOP was
    followed by a roaming reverse frame three ticks after the halt. The arbiter
    refuses roaming while an operator lease is live, but that lease ends with
    the hold, so the loop itself has to take roaming off the wheel.
    """

    @staticmethod
    def _frames(runtime: RobotRuntime) -> list[tuple[int, int, bool]]:
        return list(runtime.registry.esp32.link.link.motor_log)

    def test_an_operator_drive_pauses_roaming(self, runtime: RobotRuntime) -> None:
        assert runtime.roaming is not None
        runtime.roaming.start()
        assert runtime.roaming.is_active() is True
        result = runtime.submit(RobotCommand.move(linear_mps=0.3))
        assert result.ok, result.detail
        assert runtime.roaming.is_active() is False

    def test_roaming_never_brakes_an_operator_hold(self, runtime: RobotRuntime) -> None:
        assert runtime.roaming is not None
        runtime.config.commands.move_duration_s = 4.0
        runtime.roaming.start()
        for _ in range(4):
            runtime.tick(0.05)  # let roaming command at least once
        start = len(self._frames(runtime))
        assert runtime.submit(RobotCommand.move(linear_mps=0.3)).ok
        for _ in range(30):
            runtime.tick(0.05)
        frames = self._frames(runtime)[start:]
        assert frames, "the hold sent no frames"
        # A roaming tick used to interleave a brake and reset the ramp.
        assert all(not brake for _left, _right, brake in frames), frames

    def test_stop_ends_the_drive_and_roaming_stays_off(
        self, runtime: RobotRuntime
    ) -> None:
        assert runtime.roaming is not None
        runtime.config.commands.move_duration_s = 5.0
        runtime.roaming.start()
        assert runtime.submit(RobotCommand.move(linear_mps=0.3)).ok
        for _ in range(5):
            runtime.tick(0.05)
        runtime.submit(RobotCommand.stop())
        sent = len(self._frames(runtime))
        for _ in range(20):
            runtime.tick(0.05)
        assert len(self._frames(runtime)) == sent
        assert runtime.roaming.is_active() is False

    def test_a_roaming_intent_is_refused_while_the_operator_holds(
        self, runtime: RobotRuntime
    ) -> None:
        from app.core.command_arbiter import CommandPriority
        from app.safety.models import LinearAngular, SafetyContext

        assert runtime.submit(RobotCommand.move(linear_mps=0.3)).ok
        decision = runtime.registry.motors.request(
            LinearAngular(0.4, 0.0), SafetyContext(), 0.1,
            source="roaming", priority=CommandPriority.ROAMING,
        )
        assert decision.approved is False
        assert "arbiter" in decision.reason
        assert decision.command.brake is True
