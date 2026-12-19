"""Stage 1 tests: Central Supervisor and Module Lifecycle.

Tests for module_lifecycle.py, managed_module.py, supervisor.py, and
module_registry.py wrappers.

These tests use simulated instances only - no hardware, no ESP32, no motor
movement.
"""

from __future__ import annotations

import time
from unittest.mock import MagicMock

import pytest

from app.core.event_bus import EventBus
from app.core.lifecycle import RobotApplication
from app.core.managed_module import ManagedModule, ModuleInfo
from app.core.module_lifecycle import (
    ModuleState,
    is_valid_transition,
)
from app.core.module_registry import (
    AudioModule,
    CameraModule,
    DiagnosticsModule,
    DriveModule,
    MotorModule,
    NavigationModule,
    SafetyModule,
    SensorModule,
    VisionModule,
    VoiceModule,
    create_module,
    register_all_modules,
)
from app.core.supervisor import Supervisor

# --------------------------------------------------------------------------- #
# ModuleState tests
# --------------------------------------------------------------------------- #

def test_module_state_is_active():
    assert ModuleState.RUNNING.is_active
    assert ModuleState.DEGRADED.is_active
    assert not ModuleState.STOPPED.is_active
    assert not ModuleState.DISABLED.is_active
    assert not ModuleState.FAILED.is_active
    assert not ModuleState.INITIALIZING.is_active
    assert not ModuleState.STOPPING.is_active


def test_module_state_can_start():
    assert ModuleState.STOPPED.can_start
    assert ModuleState.FAILED.can_start
    assert ModuleState.DEGRADED.can_start
    assert not ModuleState.RUNNING.can_start
    assert not ModuleState.DISABLED.can_start
    assert not ModuleState.INITIALIZING.can_start
    assert not ModuleState.STOPPING.can_start


def test_module_state_can_stop():
    assert ModuleState.RUNNING.can_stop
    assert ModuleState.DEGRADED.can_stop
    assert ModuleState.INITIALIZING.can_stop
    assert ModuleState.STOPPING.can_stop
    assert not ModuleState.STOPPED.can_stop
    assert not ModuleState.DISABLED.can_stop
    assert not ModuleState.FAILED.can_stop


def test_valid_transitions():
    assert is_valid_transition(ModuleState.STOPPED, ModuleState.INITIALIZING)
    assert is_valid_transition(ModuleState.INITIALIZING, ModuleState.RUNNING)
    assert is_valid_transition(ModuleState.INITIALIZING, ModuleState.STOPPING)
    assert is_valid_transition(ModuleState.RUNNING, ModuleState.STOPPING)
    assert is_valid_transition(ModuleState.STOPPING, ModuleState.STOPPED)
    assert not is_valid_transition(ModuleState.STOPPED, ModuleState.RUNNING)
    assert not is_valid_transition(ModuleState.RUNNING, ModuleState.STOPPED)
    assert not is_valid_transition(ModuleState.DISABLED, ModuleState.RUNNING)


# --------------------------------------------------------------------------- #
# ManagedModule tests
# --------------------------------------------------------------------------- #

def _make_info(name: str = "test-module", dependencies: list[str] | None = None) -> ModuleInfo:
    return ModuleInfo(
        name=name,
        display_name="Test Module",
        description="A test module",
        category="system",
        dependencies=dependencies or [],
    )


class _TestModule(ManagedModule):
    """Concrete test module that tracks start/stop/health calls."""

    def __init__(
        self,
        info: ModuleInfo | None = None,
        bus: EventBus | None = None,
        fail_start: bool = False,
        fail_stop: bool = False,
        fail_health: bool = False,
    ):
        if info is None:
            info = _make_info()
        super().__init__(info, bus)
        self.fail_start = fail_start
        self.fail_stop = fail_stop
        self.fail_health = fail_health
        self.start_calls = 0
        self.stop_calls = 0
        self.health_calls = 0
        self.cleanup_calls = 0

    def do_start(self) -> None:
        self.start_calls += 1
        if self.fail_start:
            raise RuntimeError("start failed")
        self.set_state(ModuleState.RUNNING, "started")

    def do_stop(self) -> None:
        self.stop_calls += 1
        if self.fail_stop:
            raise RuntimeError("stop failed")

    def do_cleanup(self) -> None:
        self.cleanup_calls += 1

    def do_health_check(self) -> bool:
        self.health_calls += 1
        if self.fail_health:
            return False
        return True


def test_managed_module_initial_state():
    module = _TestModule()
    assert module.state == ModuleState.STOPPED
    assert not module.health.healthy
    assert module.health.message == ""


def test_managed_module_start_stop():
    module = _TestModule()
    module.start()
    assert module.state == ModuleState.RUNNING
    assert module.health.healthy
    assert module.start_calls == 1
    assert module.health.uptime_s is not None
    assert module.health.uptime_s >= 0

    module.stop()
    assert module.state == ModuleState.STOPPED
    assert not module.health.healthy
    assert module.stop_calls == 1
    assert module.cleanup_calls == 1


def test_managed_module_start_twice_is_noop():
    """Starting an already-running module should raise ValueError."""
    module = _TestModule()
    module.start()
    with pytest.raises(ValueError, match="cannot start from running"):
        module.start()
    assert module.start_calls == 1


def test_managed_module_stop_twice():
    """Stopping a stopped module should raise ValueError."""
    module = _TestModule()
    with pytest.raises(ValueError, match="cannot stop from stopped"):
        module.stop()


def test_managed_module_start_failure_goes_to_failed():
    module = _TestModule(fail_start=True)
    with pytest.raises(RuntimeError, match="start failed"):
        module.start()
    assert module.state == ModuleState.FAILED
    assert module.info.error_count == 1
    assert module.info.error_message is not None


def test_managed_module_stop_failure_goes_to_failed():
    module = _TestModule(fail_stop=True)
    module.start()
    assert module.state == ModuleState.RUNNING
    with pytest.raises(RuntimeError, match="stop failed"):
        module.stop()
    assert module.state == ModuleState.FAILED


def test_managed_module_health_check():
    module = _TestModule()
    module.start()
    assert module.health_check() is True
    assert module.health_calls == 1

    module.fail_health = True
    assert module.health_check() is False
    assert not module.health.healthy


def test_managed_module_restart():
    module = _TestModule()
    module.start()
    assert module.state == ModuleState.RUNNING
    module.stop()
    assert module.state == ModuleState.STOPPED
    module.start()
    assert module.state == ModuleState.RUNNING
    assert module.start_calls == 2
    assert module.stop_calls == 1


# --------------------------------------------------------------------------- #
# Supervisor tests
# --------------------------------------------------------------------------- #

def test_supervisor_register_module():
    bus = EventBus()
    supervisor = Supervisor(bus=bus)
    module = _TestModule()
    supervisor.register_module(module)
    assert supervisor.get_module("test-module") is module
    assert supervisor.module_state("test-module") == ModuleState.STOPPED


def test_supervisor_register_duplicate_raises():
    bus = EventBus()
    supervisor = Supervisor(bus=bus)
    module = _TestModule()
    supervisor.register_module(module)
    with pytest.raises(ValueError, match="already registered"):
        supervisor.register_module(module)


def test_supervisor_start_module():
    bus = EventBus()
    supervisor = Supervisor(bus=bus)
    module = _TestModule()
    supervisor.register_module(module)
    assert supervisor.start_module("test-module") is True
    assert module.state == ModuleState.RUNNING


def test_supervisor_start_unknown_module():
    bus = EventBus()
    supervisor = Supervisor(bus=bus)
    assert supervisor.start_module("nonexistent") is False


def test_supervisor_start_module_dependency_not_ready():
    bus = EventBus()
    supervisor = Supervisor(bus=bus)
    dep = _TestModule(_make_info("dep"))
    mod = _TestModule(_make_info("mod", dependencies=["dep"]))
    supervisor.register_module(dep)
    supervisor.register_module(mod)
    # dep is STOPPED, so mod can't start - module stays STOPPED, error recorded
    assert supervisor.start_module("mod") is False
    assert mod.state == ModuleState.STOPPED  # not FAILED, just can't start yet
    assert mod.info.error_count == 1  # error was recorded


def test_supervisor_start_all_dependency_order():
    bus = EventBus()
    supervisor = Supervisor(bus=bus)
    order: list[str] = []

    class _TrackingModule(_TestModule):
        def do_start(self) -> None:
            order.append(self.info.name)
            super().do_start()

    a = _TrackingModule(_make_info("a"))
    b = _TrackingModule(_make_info("b", dependencies=["a"]))
    c = _TrackingModule(_make_info("c", dependencies=["a", "b"]))
    supervisor.register_module(a)
    supervisor.register_module(b)
    supervisor.register_module(c)
    supervisor.start_all()
    assert order == ["a", "b", "c"], f"Expected [a, b, c], got {order}"
    assert a.state == ModuleState.RUNNING
    assert b.state == ModuleState.RUNNING
    assert c.state == ModuleState.RUNNING


def test_supervisor_stop_module():
    bus = EventBus()
    supervisor = Supervisor(bus=bus)
    module = _TestModule()
    supervisor.register_module(module)
    supervisor.start_module(module.info.name)
    assert supervisor.stop_module(module.info.name) is True
    assert module.state == ModuleState.STOPPED
    assert module.cleanup_calls == 1


def test_supervisor_cannot_stop_dependency_while_dependant_running():
    bus = EventBus()
    supervisor = Supervisor(bus=bus)
    dep = _TestModule(_make_info("dep"))
    mod = _TestModule(_make_info("mod", dependencies=["dep"]))
    supervisor.register_module(dep)
    supervisor.register_module(mod)
    supervisor.start_module("dep")
    supervisor.start_module("mod")
    assert supervisor.stop_module("dep") is False  # mod depends on dep


def test_supervisor_stop_all():
    bus = EventBus()
    supervisor = Supervisor(bus=bus)
    a = _TestModule(_make_info("a"))
    b = _TestModule(_make_info("b"))
    supervisor.register_module(a)
    supervisor.register_module(b)
    supervisor.start_all()
    supervisor.stop_all()
    assert a.state == ModuleState.STOPPED
    assert b.state == ModuleState.STOPPED
    assert not supervisor.is_running()


def test_supervisor_health_cycle_marks_failed():
    bus = EventBus()
    supervisor = Supervisor(bus=bus)
    module = _TestModule(fail_health=True)
    supervisor.register_module(module)
    # start_all() sets _running=True so health_cycle will execute
    supervisor.start_all()
    assert module.state == ModuleState.RUNNING
    supervisor.run_health_cycle(now=time.monotonic())
    assert module.state == ModuleState.DEGRADED


def test_supervisor_bounded_restart():
    bus = EventBus()
    supervisor = Supervisor(bus=bus)
    module = _TestModule(fail_start=True)
    supervisor.register_module(module, max_restart_attempts=2,
                              restart_backoff_s=0.01)
    # start_all() sets _running=True so health_cycle will execute
    supervisor.start_all()
    now = time.monotonic()
    # Module start fails, goes to FAILED
    assert module.state == ModuleState.FAILED
    assert module.info.restart_count == 0
    # Health cycle triggers restart attempts - increment now by >1.0s
    # so run_health_cycle's 1.0s minimum interval passes
    for _ in range(5):
        supervisor.run_health_cycle(now=now)
        now += 2.0
    assert module.info.restart_count == 2  # bounded at max_restart_attempts
    assert module.state == ModuleState.FAILED


# --------------------------------------------------------------------------- #
# Module adapter tests
# --------------------------------------------------------------------------- #

class _FakeVoiceService:
    """Fake VoiceService with start/stop/running."""
    def __init__(self):
        self.started = False
        self.stopped = False
        self.running = False

    def start(self):
        self.started = True
        self.running = True
        return self

    def stop(self):
        self.stopped = True
        self.running = False


def test_voice_module_wraps_existing_service():
    bus = EventBus()
    service = _FakeVoiceService()
    service.running = True  # VoiceService is already started by RobotRuntime
    module = VoiceModule(bus=bus, service=service)
    module.start()
    assert module.state == ModuleState.RUNNING
    # VoiceModule.do_start() marks running; it does not call service.start()
    # because RobotRuntime already started the service.
    assert not service.started
    assert not service.stopped
    module.stop()
    assert module.state == ModuleState.STOPPED
    assert service.stopped


def test_voice_module_health_check():
    bus = EventBus()
    service = _FakeVoiceService()
    service.running = True
    module = VoiceModule(bus=bus, service=service)
    module.start()
    assert module.do_health_check() is True
    service.running = False
    assert module.do_health_check() is False


def test_voice_module_no_service_raises():
    bus = EventBus()
    module = VoiceModule(bus=bus)
    with pytest.raises(RuntimeError, match="no VoiceService instance"):
        module.start()


def test_safety_module_wraps_existing_gate():
    bus = EventBus()
    gate = MagicMock()
    module = SafetyModule(bus=bus, gate=gate)
    module.start()
    assert module.state == ModuleState.RUNNING
    module.stop()
    assert module.state == ModuleState.STOPPED
    gate.disarm.assert_called_once()


def test_drive_module_wraps_existing_controller():
    bus = EventBus()
    controller = MagicMock()
    module = DriveModule(bus=bus, controller=controller)
    module.start()
    assert module.state == ModuleState.RUNNING
    # DriveModule does not stop the controller - MotorModule handles motor shutdown
    module.stop()
    assert module.state == ModuleState.STOPPED
    controller.stop.assert_not_called()


def test_motor_module_wraps_existing_controller():
    bus = EventBus()
    controller = MagicMock()
    link = MagicMock()
    module = MotorModule(bus=bus, controller=controller, link=link)
    module.start()
    assert module.state == ModuleState.RUNNING
    module.stop()
    assert module.state == ModuleState.STOPPED
    controller.stop.assert_called_once()
    link.close.assert_called_once()


# --------------------------------------------------------------------------- #
# register_all_modules tests
# --------------------------------------------------------------------------- #

def test_register_all_modules_with_instances():
    bus = EventBus()
    supervisor = Supervisor(bus=bus)
    service = _FakeVoiceService()
    gate = MagicMock()
    instances = {"voice": service, "safety": gate}
    register_all_modules(supervisor, bus=bus, instances=instances)
    assert "voice" in supervisor._modules
    assert "safety" in supervisor._modules
    assert "motor" in supervisor._modules
    assert "drive" in supervisor._modules
    # Voice wrapper should have the service instance
    voice_mod = supervisor.get_module("voice")
    assert voice_mod._service is service
    # Safety wrapper should have the gate instance
    safety_mod = supervisor.get_module("safety")
    assert safety_mod._gate is gate


def test_register_all_modules_without_instances():
    bus = EventBus()
    supervisor = Supervisor(bus=bus)
    register_all_modules(supervisor, bus=bus)
    # Voice wrapper should have no service (will fail on start)
    voice_mod = supervisor.get_module("voice")
    assert voice_mod._service is None
    # Safety wrapper should have no gate
    safety_mod = supervisor.get_module("safety")
    assert safety_mod._gate is None


# --------------------------------------------------------------------------- #
# create_module factory test
# --------------------------------------------------------------------------- #

def test_create_module_factory():
    bus = EventBus()
    module = create_module("voice", bus=bus)
    assert isinstance(module, VoiceModule)
    with pytest.raises(ValueError, match="unknown module"):
        create_module("nonexistent", bus=bus)


# --------------------------------------------------------------------------- #
# RobotApplication still works (backward compatibility)
# --------------------------------------------------------------------------- #

def test_robot_application_start_stop():
    app = RobotApplication(mode="dev")
    app.start()
    assert app.mode is not None
    assert app.config is not None
    assert app.hardware is not None
    assert app.hardware.motion_available is True
    app.stop()
    assert not app._started


# --------------------------------------------------------------------------- #
# Wrapper state accuracy - wrappers without instances cannot start
# --------------------------------------------------------------------------- #

def test_vision_module_requires_controller():
    """VisionModule cannot start without a controller instance."""
    bus = EventBus()
    module = VisionModule(bus=bus)
    assert module.state == ModuleState.STOPPED
    with pytest.raises(RuntimeError, match="no controller instance"):
        module.start()
    assert module.state == ModuleState.FAILED


def test_navigation_module_requires_controller():
    """NavigationModule cannot start without a controller instance."""
    bus = EventBus()
    module = NavigationModule(bus=bus)
    assert module.state == ModuleState.STOPPED
    with pytest.raises(RuntimeError, match="no controller instance"):
        module.start()
    assert module.state == ModuleState.FAILED


def test_camera_module_requires_controller():
    """CameraModule cannot start without a controller instance."""
    bus = EventBus()
    module = CameraModule(bus=bus)
    assert module.state == ModuleState.STOPPED
    with pytest.raises(RuntimeError, match="no controller instance"):
        module.start()
    assert module.state == ModuleState.FAILED


def test_sensor_module_requires_array():
    """SensorModule cannot start without an ultrasonic array instance."""
    bus = EventBus()
    module = SensorModule(bus=bus)
    assert module.state == ModuleState.STOPPED
    with pytest.raises(RuntimeError, match="no ultrasonic array instance"):
        module.start()
    assert module.state == ModuleState.FAILED


def test_audio_module_requires_manager():
    """AudioModule cannot start without a manager instance."""
    bus = EventBus()
    module = AudioModule(bus=bus)
    assert module.state == ModuleState.STOPPED
    with pytest.raises(RuntimeError, match="no manager instance"):
        module.start()
    assert module.state == ModuleState.FAILED


def test_diagnostics_module_requires_manager():
    """DiagnosticsModule cannot start without a manager instance."""
    bus = EventBus()
    module = DiagnosticsModule(bus=bus)
    assert module.state == ModuleState.STOPPED
    with pytest.raises(RuntimeError, match="no manager instance"):
        module.start()
    assert module.state == ModuleState.FAILED


# --------------------------------------------------------------------------- #
# Wrapper state accuracy - reflects actual wrapped instance state
# --------------------------------------------------------------------------- #

def test_drive_module_state_tracks_controller():
    """Wrapper state reflects the wrapped controller's lifecycle."""
    bus = EventBus()
    controller = MagicMock()
    controller.is_active.return_value = True
    module = DriveModule(bus=bus, controller=controller)
    assert module.state == ModuleState.STOPPED
    module.start()
    assert module.state == ModuleState.RUNNING
    assert module.do_health_check() is True
    module.stop()
    assert module.state == ModuleState.STOPPED
    controller.stop.assert_not_called()


def test_drive_module_do_start_fails_when_controller_not_active():
    """DriveModule.do_start() fails when controller exists but is not active."""
    bus = EventBus()
    controller = MagicMock()
    controller.is_active.return_value = False
    module = DriveModule(bus=bus, controller=controller)
    assert module.state == ModuleState.STOPPED
    with pytest.raises(RuntimeError, match="not running"):
        module.start()
    assert module.state == ModuleState.FAILED


# --------------------------------------------------------------------------- #
# Partial startup cleanup - supervisor.stop_all() stops only started modules
# --------------------------------------------------------------------------- #

def test_stop_all_stops_only_started_modules():
    """stop_all() stops modules that were started, leaves failed ones alone."""
    bus = EventBus()
    supervisor = Supervisor(bus=bus)
    started_mod = _TestModule(_make_info("started"))
    failing_mod = _TestModule(_make_info("failing"), fail_start=True)
    supervisor.register_module(started_mod)
    supervisor.register_module(failing_mod)
    # Start all: started_mod starts OK, failing_mod fails
    supervisor.start_all()
    assert started_mod.state == ModuleState.RUNNING
    assert failing_mod.state == ModuleState.FAILED
    # stop_all() should stop started_mod, leave failing_mod alone
    supervisor.stop_all()
    assert started_mod.state == ModuleState.STOPPED
    assert failing_mod.state == ModuleState.FAILED  # Was never started, not stopped


# --------------------------------------------------------------------------- #
# Wrapper cleanup call counts
# --------------------------------------------------------------------------- #

def test_wrapper_cleanup_call_counts():
    """Wrapper cleanup calls the wrapped component exactly once."""
    bus = EventBus()
    controller = MagicMock()
    link = MagicMock()
    module = MotorModule(bus=bus, controller=controller, link=link)
    module.start()
    assert module.state == ModuleState.RUNNING
    module.stop()
    assert module.state == ModuleState.STOPPED
    controller.stop.assert_called_once()
    link.close.assert_called_once()


def test_voice_module_cleanup_call_counts():
    """VoiceModule cleanup calls service.stop() exactly once."""
    bus = EventBus()
    service = _FakeVoiceService()
    service.running = True
    module = VoiceModule(bus=bus, service=service)
    module.start()
    assert module.state == ModuleState.RUNNING
    module.stop()
    assert module.state == ModuleState.STOPPED
    assert service.stopped


# --------------------------------------------------------------------------- #
# Backward compatibility: RobotApplication without supervisor
# --------------------------------------------------------------------------- #

def test_event_bus_publish_subscribe():
    bus = EventBus()
    received = []
    bus.subscribe("test.topic", lambda event: received.append(event))
    cmd_id = bus.publish("test.topic", source="test-module", data={"key": "val"})
    assert len(received) == 1
    assert received[0].topic == "test.topic"
    assert received[0].source == "test-module"
    assert received[0].command_id == cmd_id
    assert received[0].data == {"key": "val"}
    assert received[0].error is None


# --------------------------------------------------------------------------- #
# Dependency ordering tests
# --------------------------------------------------------------------------- #

def test_dependent_module_cannot_start_before_dependency():
    """A module cannot start until its dependencies are RUNNING or DEGRADED."""
    bus = EventBus()
    supervisor = Supervisor(bus=bus)
    dep = _TestModule(_make_info("dep"))
    mod = _TestModule(_make_info("mod", dependencies=["dep"]))
    supervisor.register_module(dep)
    supervisor.register_module(mod)
    # dep is STOPPED, so mod cannot start
    assert supervisor.start_module("mod") is False
    assert mod.state == ModuleState.STOPPED
    # Start dep first, then mod can start
    supervisor.start_module("dep")
    assert dep.state == ModuleState.RUNNING
    assert supervisor.start_module("mod") is True
    assert mod.state == ModuleState.RUNNING


def test_start_all_respects_dependency_order():
    """start_all() starts modules in dependency order."""
    bus = EventBus()
    supervisor = Supervisor(bus=bus)
    order: list[str] = []

    class _TrackingModule(_TestModule):
        def do_start(self) -> None:
            order.append(self.info.name)
            super().do_start()

    a = _TrackingModule(_make_info("a"))
    b = _TrackingModule(_make_info("b", dependencies=["a"]))
    c = _TrackingModule(_make_info("c", dependencies=["a", "b"]))
    supervisor.register_module(a)
    supervisor.register_module(b)
    supervisor.register_module(c)
    supervisor.start_all()
    assert order == ["a", "b", "c"], f"Expected [a, b, c], got {order}"
    assert a.state == ModuleState.RUNNING
    assert b.state == ModuleState.RUNNING
    assert c.state == ModuleState.RUNNING


# --------------------------------------------------------------------------- #
# Repeated shutdown tests
# --------------------------------------------------------------------------- #

def test_repeated_stop_is_safe():
    """Calling stop() twice on the same module is safe."""
    bus = EventBus()
    supervisor = Supervisor(bus=bus)
    module = _TestModule()
    supervisor.register_module(module)
    supervisor.start_module(module.info.name)
    assert module.state == ModuleState.RUNNING
    # First stop
    assert supervisor.stop_module(module.info.name) is True
    assert module.state == ModuleState.STOPPED
    assert module.stop_calls == 1
    assert module.cleanup_calls == 1
    # Second stop should fail gracefully (already STOPPED)
    assert supervisor.stop_module(module.info.name) is False
    assert module.state == ModuleState.STOPPED
    assert module.stop_calls == 1  # Not incremented again
    assert module.cleanup_calls == 1  # Not incremented again


def test_stop_all_idempotent():
    """Calling stop_all() twice is safe."""
    bus = EventBus()
    supervisor = Supervisor(bus=bus)
    a = _TestModule(_make_info("a"))
    b = _TestModule(_make_info("b"))
    supervisor.register_module(a)
    supervisor.register_module(b)
    supervisor.start_all()
    assert a.state == ModuleState.RUNNING
    assert b.state == ModuleState.RUNNING
    supervisor.stop_all()
    assert a.state == ModuleState.STOPPED
    assert b.state == ModuleState.STOPPED
    # Second stop_all() should not raise
    supervisor.stop_all()
    assert a.state == ModuleState.STOPPED
    assert b.state == ModuleState.STOPPED


# --------------------------------------------------------------------------- #
# Wrapper state accuracy tests
# --------------------------------------------------------------------------- #

def test_voice_module_state_tracks_service():
    """Wrapper state reflects the wrapped service's running state."""
    bus = EventBus()
    service = _FakeVoiceService()
    service.running = True
    module = VoiceModule(bus=bus, service=service)
    assert module.state == ModuleState.STOPPED  # Not started yet
    module.start()
    assert module.state == ModuleState.RUNNING
    assert module.do_health_check() is True
    service.running = False
    assert module.do_health_check() is False
    module.stop()
    assert module.state == ModuleState.STOPPED


def test_safety_module_state_tracks_gate():
    """Wrapper state reflects the wrapped gate's lifecycle."""
    bus = EventBus()
    gate = MagicMock()
    module = SafetyModule(bus=bus, gate=gate)
    assert module.state == ModuleState.STOPPED
    module.start()
    assert module.state == ModuleState.RUNNING
    assert module.do_health_check() is True
    module.stop()
    assert module.state == ModuleState.STOPPED
    gate.disarm.assert_called_once()


def test_motor_module_state_tracks_controller():
    """Wrapper state reflects the wrapped controller's lifecycle."""
    bus = EventBus()
    controller = MagicMock()
    link = MagicMock()
    module = MotorModule(bus=bus, controller=controller, link=link)
    assert module.state == ModuleState.STOPPED
    module.start()
    assert module.state == ModuleState.RUNNING
    assert module.do_health_check() is True
    module.stop()
    assert module.state == ModuleState.STOPPED
    controller.stop.assert_called_once()
    link.close.assert_called_once()


# --------------------------------------------------------------------------- #
# Backward compatibility: RobotApplication without supervisor
# --------------------------------------------------------------------------- #

def test_robot_application_without_core_mode():
    """RobotApplication works without supervisor (backward compatible)."""
    app = RobotApplication(mode="dev")
    app.start()
    assert app.mode is not None
    assert app.config is not None
    assert app.hardware is not None
    assert app.hardware.motion_available is True
    assert not hasattr(app, "supervisor")  # No supervisor on RobotApplication
    assert not hasattr(app, "hardware_manager")
    assert not hasattr(app, "control_center")
    app.stop()
    assert not app._started

