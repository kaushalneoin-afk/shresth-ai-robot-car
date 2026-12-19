"""Tests for the controller registry and the simulated controllers."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from app.config.loader import load_hardware_config, load_robot_config
from app.config.models import RobotConfig
from app.controllers.interfaces import (
    AIController,
    AudioController,
    BatteryMonitor,
    CameraController,
    DisplayController,
    Esp32Controller,
    MissionController,
    MotorController,
    NavigationController,
    UltrasonicController,
)
from app.controllers.registry import ControllerRegistry, build_controllers
from app.core.event_bus import EventBus
from app.hardware.base import HardwareUnavailableError
from app.hardware.factory import HardwareBundle, build_hardware
from app.safety.models import GateState, LinearAngular


def build_registry(
    tmp_path: Path, mode: str = "dev", start_kick: bool | None = None,
) -> tuple[ControllerRegistry, RobotConfig]:
    config = load_robot_config()
    config.mode = mode
    if start_kick is not None:
        # The kick contract is tested with the kick explicitly on or off, so a
        # change to the shipped profile cannot silently void these assertions.
        config.motion.start_kick_enabled = start_kick
    hardware_config = load_hardware_config()
    hardware: HardwareBundle = build_hardware(config, hardware_config)
    bus = EventBus()
    registry = build_controllers(config, hardware_config, hardware, bus, tmp_path)
    registry.start()
    return registry, config


class TestRegistryComposition:
    def test_ten_interfaces_present(self, tmp_path: Path) -> None:
        registry, _ = build_registry(tmp_path)
        assert isinstance(registry.motors, MotorController)
        assert isinstance(registry.ultrasonic, UltrasonicController)
        assert isinstance(registry.battery, BatteryMonitor)
        assert isinstance(registry.camera, CameraController)
        assert isinstance(registry.audio, AudioController)
        assert isinstance(registry.display, DisplayController)
        assert isinstance(registry.esp32, Esp32Controller)
        assert isinstance(registry.navigation, NavigationController)
        assert isinstance(registry.mission, MissionController)
        assert isinstance(registry.ai, AIController)
        registry.stop()

    def test_all_controllers_simulated(self, tmp_path: Path) -> None:
        registry, _ = build_registry(tmp_path)
        assert registry.simulated is True
        assert all(controller.simulated for controller in registry._controllers)
        registry.stop()

    @pytest.mark.skipif(
        sys.platform.startswith("linux"),
        reason="asserts the off-Pi refusal; on a real Pi the guard must not fire",
    )
    def test_hardware_mode_refuses_on_non_linux(self, tmp_path: Path) -> None:
        config = load_robot_config()
        config.mode = "hardware-test"
        hardware_config = load_hardware_config()
        with pytest.raises(HardwareUnavailableError, match="Linux host"):
            build_hardware(config, hardware_config)


def _expected_first_frame(config: RobotConfig, kick: int) -> set[int]:
    """Duty set expected on the FIRST frame of a start, from the config.

    Staggered start holds one pair off so the two driver bridges do not take
    starting current in the same instant (bench 2026-10-26: an equal-duty
    command left one pair sitting still although both duties were on the wire).
    Asserting the set, not the tuple, keeps the test blind to which side leads.
    """
    return {kick, 0} if config.motion.staggered_start_enabled else {kick}


class TestMotorController:
    def test_move_approved_and_stop(self, tmp_path: Path) -> None:
        registry, config = build_registry(tmp_path, start_kick=True)
        decision = registry.motors.set_velocity(LinearAngular(linear_mps=0.3))
        assert decision.approved
        assert registry.motors.gate_state() is GateState.ARMED
        # Start kick: 0.3 m/s -> 30 duty requested, but a stopped wheel is
        # kicked to start_kick_duty to break stiction, then settles. Read the
        # value from the config so tuning the kick does not break this test.
        kick = config.motion.start_kick_duty
        left, right, brake = registry.esp32.last_motor
        # A channel held off by the stagger COASTS; it is never braked.
        assert brake is False
        assert {left, right} == _expected_first_frame(config, kick)
        registry.motors.stop()
        registry.stop()

    def test_both_channels_drive_together_once_the_stagger_elapses(
        self, tmp_path: Path
    ) -> None:
        """The stagger is a start order, not a turn-taking scheme.

        This is the property the bench was missing: after the delay, one frame
        must carry the SAME live duty on both channels, so a `move forward`
        command drives four wheels instead of two.
        """
        registry, _config = build_registry(tmp_path)
        # Enough cycles for the stagger to expire AND the ramp to settle: the
        # leading pair decays off its start kick while the held pair ramps up
        # from coast, so they meet at the commanded duty a second or so later.
        for _ in range(30):
            registry.motors.set_velocity(LinearAngular(linear_mps=0.3))
        left, right, brake = registry.esp32.last_motor
        assert brake is False
        assert left == right > 0
        assert registry.motors.service.controller.stagger_active is False
        registry.stop()

    def test_estop_latches_gate(self, tmp_path: Path) -> None:
        registry, _ = build_registry(tmp_path)
        registry.motors.emergency_stop("test", "obstacle")
        assert registry.motors.gate_state() is GateState.ESTOP
        decision = registry.motors.set_velocity(LinearAngular(linear_mps=0.3))
        assert not decision.approved
        registry.stop()

    def test_obstacle_veto(self, tmp_path: Path) -> None:
        registry, _ = build_registry(tmp_path)
        registry.ultrasonic.backend.set_scenario({"front_center": 5.0})
        decision = registry.motors.set_velocity(LinearAngular(linear_mps=0.3))
        assert not decision.approved
        assert "obstacle" in decision.reason
        registry.stop()

    def test_veto_does_not_transmit_a_start_kick(self, tmp_path: Path) -> None:
        """A safety veto must brake without ever sending the kick duty."""
        registry, _ = build_registry(tmp_path, start_kick=True)
        registry.ultrasonic.backend.set_scenario({"front_center": 5.0})
        registry.motors.set_velocity(LinearAngular(linear_mps=0.1))
        assert registry.esp32.last_motor == (0, 0, True)
        assert registry.motors.service.controller.kick_active is False

    def test_veto_clears_kick_state_so_it_cannot_fire_later(
        self, tmp_path: Path
    ) -> None:
        """After a veto, reopening the gate must not replay an armed kick."""
        registry, config = build_registry(tmp_path, start_kick=True)
        registry.ultrasonic.backend.set_scenario({"front_center": 5.0})
        registry.motors.set_velocity(LinearAngular(linear_mps=0.1))
        assert not registry.motors.service.controller.kick_active

        # Clear the obstacle; the next request starts from a clean controller.
        registry.ultrasonic.backend.set_scenario({"front_center": 200.0})
        registry.motors.set_velocity(LinearAngular(linear_mps=0.1))
        assert registry.motors.service.controller.kick_active is True
        kick = config.motion.start_kick_duty
        left, right, brake = registry.esp32.last_motor
        assert brake is False
        assert {left, right} == _expected_first_frame(config, kick)
        registry.stop()


class TestSensorControllers:
    def test_ultrasonic_scan(self, tmp_path: Path) -> None:
        registry, _ = build_registry(tmp_path)
        scan = registry.ultrasonic.scan()
        assert scan.front_clearance_cm() is not None
        assert feed_labels(registry) == 4
        registry.stop()

    def test_battery_reading(self, tmp_path: Path) -> None:
        registry, config = build_registry(tmp_path)
        # Asserted against the configured window, not a literal millivolt value:
        # this bench's live pack was re-dimensioned from 2S to 3S, and a test that
        # pins one chemistry fails on a board configured for the other. What the
        # test owes is that the simulated pack presents as a READABLE, HEALTHY one.
        mv = registry.battery.read_mv()
        batt = config.battery
        assert batt.plausible_min_mv < mv < batt.plausible_max_mv
        assert registry.battery.ok() is True
        registry.stop()

    def test_camera_grab_is_simulated(self, tmp_path: Path) -> None:
        registry, _ = build_registry(tmp_path)
        frame = registry.camera.grab()
        assert frame["source"] == "simulated"
        assert frame["ok"] is True
        registry.stop()

    def test_esp32_controller(self, tmp_path: Path) -> None:
        registry, config = build_registry(tmp_path)
        assert registry.esp32.ping() is True
        assert registry.esp32.heartbeat_ok() is True
        # Same reason as test_battery_reading: the window, not a literal voltage.
        assert registry.esp32.read_battery_mv() < config.battery.plausible_max_mv
        assert registry.esp32.read_battery_mv() > 0
        assert set(registry.esp32.read_sonar()) == {"front_left", "front_center",
                                                    "front_right", "rear"}
        registry.stop()


class TestAudioDisplay:
    def test_announce_and_listen(self, tmp_path: Path) -> None:
        registry, _ = build_registry(tmp_path)
        registry.audio.announce("hello")
        registry.display.show("hello")
        assert registry.audio.listen() is None
        registry.stop()


class TestNavigationController:
    def test_avoid_and_path_clear(self, tmp_path: Path) -> None:
        registry, _ = build_registry(tmp_path)
        assert registry.navigation.path_clear("front") is True
        registry.ultrasonic.backend.set_scenario({"front_center": 5.0, "front_left": 3.0})
        assert registry.navigation.path_clear("front") is False
        decision = registry.navigation.drive(LinearAngular(linear_mps=0.2))
        assert not decision.approved
        registry.stop()

    def test_unknown_clearance_is_never_called_clear(self, tmp_path: Path) -> None:
        # The regression: `path_clear` used to answer True for a beam that never
        # echoed, which made the Pi plan a move the ESP32 would refuse.
        registry, _ = build_registry(tmp_path)
        registry.ultrasonic.backend.set_scenario({"front_center": None})
        assert registry.navigation.path_clear("front") is False
        registry.ultrasonic.backend.set_scenario({"rear": None})
        assert registry.navigation.path_clear("rear") is False
        registry.stop()

    def test_has_route_is_false_until_a_route_is_loaded(self, tmp_path: Path) -> None:
        from app.navigation.models import Waypoint

        registry, _ = build_registry(tmp_path)
        assert registry.navigation.has_route() is False
        registry.navigation.route([Waypoint(label="kitchen", x_m=1.0, y_m=0.0)])
        assert registry.navigation.has_route() is True
        registry.navigation.engine.fsm.reset()  # LOST/STUCK clears the plan
        assert registry.navigation.has_route() is False
        registry.stop()

    def test_avoid_action_returns_intent(self, tmp_path: Path) -> None:
        registry, _ = build_registry(tmp_path)
        intent = registry.navigation.avoid_action()
        assert isinstance(intent, LinearAngular)
        registry.stop()


class TestMissionAndAI:
    def test_mission_plan_and_record(self, tmp_path: Path) -> None:
        registry, _ = build_registry(tmp_path)
        plan = registry.mission.plan(registry.ai.understand("patrol the dock"))
        assert plan.mission in ("patrol", "mission")
        record = registry.mission.record("rec-1", "patrol")
        assert record.mission == "patrol"
        assert len(registry.mission.records()) == 1
        registry.stop()

    def test_ai_understand_and_generate(self, tmp_path: Path) -> None:
        registry, _ = build_registry(tmp_path)
        intent = registry.ai.understand("emergency stop now")
        assert intent.action == "estop"
        # TEXT ONLY: generation is guarded by intent re-parse, never motor output.
        # A stub keeps the test hermetic (no local Ollama dependency).
        from app.ai.intent import IntentProcessor
        from app.controllers.simulated import SimAIController

        class StubOllama:
            def ping(self) -> None:
                return None

            def generate(self, *args, **kwargs) -> str:
                return "pillow said: beep"

            def list_models(self) -> list[str]:
                return ["pillow"]

        ai = SimAIController(IntentProcessor(), ollama=StubOllama())
        assert ai.understand("emergency stop now").action == "estop"
        assert ai.generate("say hello") == "pillow said: beep"
        registry.stop()


def feed_labels(registry: ControllerRegistry) -> int:
    return len(registry.ultrasonic.scan().samples)
