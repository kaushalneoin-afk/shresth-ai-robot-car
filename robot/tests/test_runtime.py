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
