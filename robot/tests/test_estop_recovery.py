"""E-stop recovery: the only way out of a latch is a verified, ordered clear.

The bench proved why this needs tests. After the Pi lost power the ESP32 kept
`ESTOP_LATCHED` set for the whole next boot, and there was no operator surface
anywhere that could send the RESET frame - so the robot could not be brought
back without opening the enclosure. The recovery path that replaced it has two
properties that matter: it refuses while the firmware reports a live fault, and
it always sends RESET before re-arming the Pi gate.
"""
from __future__ import annotations

from types import MethodType, SimpleNamespace

from app.communication.protocol import StatusFlags
from app.core.event_bus import EventBus
from app.core.state import RobotState, RobotStateMachine
from app.main import RobotRuntime, blocking_faults
from app.safety.gate import SafetyGate
from app.safety.models import GateState


class _FakeLink:
    """Stands in for Esp32LinkClient: records frames, never opens a port."""

    def __init__(self, flags: int, *, reset_error: Exception | None = None) -> None:
        self.flags = flags
        self.reset_error = reset_error
        self.calls: list[str] = []

    def read_status(self) -> tuple[int, int]:
        self.calls.append("read_status")
        return self.flags, 1234

    def reset(self) -> None:
        self.calls.append("reset")
        if self.reset_error is not None:
            raise self.reset_error


class _Motors:
    def __init__(self, order: list[str]) -> None:
        self.order = order
        self.cleared: list[str] = []

    def clear_estop(self, source: str = "operator") -> bool:
        self.order.append("clear_estop")
        self.cleared.append(source)
        return True

    def disarm(self, reason: str) -> None:
        self.order.append("disarm")


CLEAN_FLAGS = int(StatusFlags.POWERED_ON | StatusFlags.ESTOP_LATCHED)


def _runtime(flags: int, *, reset_error: Exception | None = None,
             state: RobotState = RobotState.ESTOP, motion_ready: bool = True):
    order: list[str] = []
    link = _FakeLink(flags, reset_error=reset_error)
    motors = _Motors(order)
    machine = RobotStateMachine(EventBus(), initial=state)
    runtime = SimpleNamespace(
        registry=SimpleNamespace(esp32=SimpleNamespace(link=link), motors=motors),
        state=machine,
        config=SimpleNamespace(motion_ready=motion_ready),
        _order=order,
        _link_calls=link.calls,
    )
    runtime.recover_estop = MethodType(RobotRuntime.recover_estop, runtime)
    return runtime


class TestBlockingFaults:
    def test_sonar_motor_and_obstacle_all_block(self) -> None:
        for flag in (StatusFlags.SONAR_FAULT, StatusFlags.MOTOR_FAULT,
                     StatusFlags.OBSTACLE_STOP):
            assert blocking_faults(int(flag)) == [flag.name.lower()]

    def test_a_latch_alone_is_not_a_blocking_fault(self) -> None:
        # The latch is the thing being cleared. If it counted as a live fault,
        # recovery would be impossible by construction.
        assert blocking_faults(CLEAN_FLAGS) == []

    def test_battery_and_watchdog_flags_do_not_block(self) -> None:
        # The watchdog re-feeds on the next heartbeat and battery protection is
        # an explicit operator override; neither is a sensor blind spot.
        flags = int(StatusFlags.WATCHDOG_STOP | StatusFlags.BATTERY_CRITICAL)
        assert blocking_faults(flags) == []


class TestRecoverEstop:
    def test_refuses_when_nothing_is_latched(self) -> None:
        runtime = _runtime(CLEAN_FLAGS, state=RobotState.READY)
        ok, detail = runtime.recover_estop()
        assert ok is False
        assert "no e-stop to clear" in detail
        assert runtime._link_calls == []

    def test_refuses_while_the_firmware_reports_a_sonar_fault(self) -> None:
        # This is the live bench state: front_left blind, so SONAR_FAULT holds
        # the motors. Clearing the latch here would arm a robot that cannot see
        # forward-left.
        flags = CLEAN_FLAGS | int(StatusFlags.SONAR_FAULT)
        runtime = _runtime(flags)
        ok, detail = runtime.recover_estop()
        assert ok is False
        assert "sonar_fault" in detail
        assert "reset" not in runtime._link_calls
        assert runtime._order == []
        assert runtime.state.state is RobotState.ESTOP

    def test_refuses_on_an_obstacle_stop(self) -> None:
        flags = CLEAN_FLAGS | int(StatusFlags.OBSTACLE_STOP)
        ok, detail = _runtime(flags).recover_estop()
        assert ok is False
        assert "obstacle_stop" in detail

    def test_clears_when_only_the_latch_is_set(self) -> None:
        runtime = _runtime(CLEAN_FLAGS)
        ok, detail = runtime.recover_estop(source="bench")
        assert ok is True, detail
        assert runtime.state.state is RobotState.READY
        assert runtime._order == ["clear_estop"]
        assert runtime.registry.motors.cleared == ["bench"]

    def test_a_clear_never_upgrades_a_declared_not_ready_chassis(self) -> None:
        # Clearing a latch re-arms the gate by design. While the operator has
        # declared the drive system not ready, that arm has to be taken back
        # immediately, or a touchscreen e-stop-clear would contradict the
        # "I am not ready to move" the robot is still saying out loud.
        runtime = _runtime(CLEAN_FLAGS, motion_ready=False)
        ok, detail = runtime.recover_estop(source="bench")
        assert ok is True, detail
        assert runtime._order == ["clear_estop", "disarm"]
        assert "not ready" in detail

    def test_reset_reaches_the_chassis_before_the_gate_re_arms(self) -> None:
        # If the order flipped, the Pi would spend time holding an armed gate
        # around a braked ESP32 - the exact disagreement the chain forbids.
        order: list[str] = []

        class _Link(_FakeLink):
            def reset(self) -> None:
                order.append("reset")
                super().reset()

        motors = _Motors(order)
        runtime = SimpleNamespace(
            registry=SimpleNamespace(
                esp32=SimpleNamespace(link=_Link(CLEAN_FLAGS)), motors=motors),
            state=RobotStateMachine(EventBus(), initial=RobotState.ESTOP),
            config=SimpleNamespace(motion_ready=True),
        )
        runtime.recover_estop = MethodType(RobotRuntime.recover_estop, runtime)
        ok, _ = runtime.recover_estop()
        assert ok is True
        assert order == ["reset", "clear_estop"]

    def test_a_refused_reset_leaves_the_gate_latched(self) -> None:
        runtime = _runtime(CLEAN_FLAGS,
                           reset_error=RuntimeError("no ACK from esp32"))
        ok, detail = runtime.recover_estop()
        assert ok is False
        assert "ESP32 refused RESET" in detail
        assert runtime._order == []
        assert runtime.state.state is RobotState.ESTOP

    def test_an_unreadable_status_is_not_a_clear(self) -> None:
        # Unknown is never a pass: the whole guard is the status read.
        runtime = _runtime(CLEAN_FLAGS)
        runtime.registry.esp32.link.read_status = lambda: (_ for _ in ()).throw(
            RuntimeError("link down"))
        ok, detail = runtime.recover_estop()
        assert ok is False
        assert "cannot verify the ESP32" in detail
        assert "reset" not in runtime._link_calls

    def test_a_link_without_a_status_reader_refuses(self) -> None:
        runtime = _runtime(CLEAN_FLAGS)
        runtime.registry.esp32.link = SimpleNamespace()
        ok, detail = runtime.recover_estop()
        assert ok is False
        assert "no status link" in detail


class TestGateClear:
    def test_clear_re_arms_the_gate(self) -> None:
        from app.config.models import RobotConfig

        gate = SafetyGate(RobotConfig())
        gate.arm()
        gate.request_estop("watchdog", "heartbeat lost")
        assert gate.state is GateState.ESTOP
        assert gate.clear_estop() is True
        assert gate.state is GateState.ARMED
        assert gate.estops == []


class TestUiRecoveryCommand:
    """The touchscreen may ask for recovery; it cannot grant it."""

    def _drive(self, outcome: tuple[bool, str]):
        from app.main import RobotRuntime

        seen: list[str] = []
        runtime = SimpleNamespace(
            status_feed=SimpleNamespace(drain_commands=lambda: [
                {"cmd": "clear_estop", "source": "ui"}]),
            registry=SimpleNamespace(motors=SimpleNamespace(stop=lambda: None)),
            watchdogs=SimpleNamespace(command=SimpleNamespace(disarm=lambda: None)),
            state=SimpleNamespace(state=RobotState.ESTOP),
            last_ui_action="",
        )

        def recover(*, source: str = "operator") -> tuple[bool, str]:
            seen.append(source)
            return outcome

        runtime.recover_estop = recover
        RobotRuntime._handle_ui_commands(runtime)
        return seen, runtime

    def test_source_is_recorded_and_the_outcome_is_shown(self) -> None:
        seen, runtime = self._drive((True, "e-stop cleared; gate re-armed"))
        assert seen == ["touchscreen"]
        assert runtime.last_ui_action == "e-stop cleared; gate re-armed"

    def test_a_refusal_shows_the_reason_not_a_success(self) -> None:
        seen, runtime = self._drive(
            (False, "ESP32 still reports sonar_fault; fix that before clearing"))
        assert seen == ["touchscreen"]
        assert "sonar_fault" in runtime.last_ui_action
        assert "re-armed" not in runtime.last_ui_action


class TestSocketAcceptsRecovery:
    def test_clear_estop_is_queued_like_a_halt_request(self) -> None:
        from app.ui.status import StatusBoard, StatusServer

        board = StatusBoard()
        server = StatusServer(board, "/tmp/does-not-matter.sock")
        server._handle_line(b'{"cmd": "clear_estop"}')
        assert board.commands == [{"cmd": "clear_estop", "source": "ui"}]

    def test_any_other_command_is_ignored(self) -> None:
        from app.ui.status import StatusBoard, StatusServer

        board = StatusBoard()
        server = StatusServer(board, "/tmp/does-not-matter.sock")
        for payload in (b'{"cmd": "dance"}', b'{"cmd": "motor"}',
                        b'{"cmd": "set_velocity"}', b'not json'):
            server._handle_line(payload)
        assert board.commands == []


class TestOperatorReporting:
    """The terminal must not call a no-op a success.

    The first live run printed "Latch cleared." on a robot that was already
    READY, because the script only looked at the state after its own request.
    An operator who learns that green can mean nothing stops trusting it.
    """

    def _snap(self, state: str, reply: str = "") -> dict:
        return {"robot_state": state, "metrics": {"last_command_detail": reply}}

    def test_a_real_clear_is_reported_as_a_clear(self) -> None:
        from scripts.estop_clear import classify

        message, code = classify(
            "estop", self._snap("ready", "e-stop cleared; gate re-armed"))
        assert code == 0
        assert "Latch cleared" in message
        assert "gate re-armed" in message

    def test_a_latch_that_survives_is_a_failure_with_the_reason(self) -> None:
        from scripts.estop_clear import classify

        message, code = classify(
            "estop", self._snap("estop", "ESP32 still reports sonar_fault"))
        assert code == 1
        assert "STILL LATCHED" in message
        assert "sonar_fault" in message

    def test_nothing_latched_is_never_called_a_clear(self) -> None:
        from scripts.estop_clear import classify

        message, code = classify(
            "ready", self._snap("ready", "robot is ready; no e-stop to clear"))
        assert code == 0
        assert "cleared" not in message.lower()
        assert "Nothing was latched" in message

    def test_a_silent_runtime_is_admitted_not_guessed(self) -> None:
        from scripts.estop_clear import classify

        message, code = classify("estop", self._snap("estop"))
        assert code == 1
        assert "no reply from the runtime" in message
