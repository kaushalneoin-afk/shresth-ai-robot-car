"""Vision-only mode: real perception, and a drive system that does not exist.

The mode exists because the full-robot unit cannot boot without an ESP32, which
left a bench with two working cameras, a working microphone and sub-second ONNX
tiers unable to run the assistant at all (measured on the board 2026-10-16).

Every test here guards one of two failure modes:
- the mode silently *simulating* a connected controller (AGENTS.md rule 2), or
- the mode weakening what `hardware-test` requires of a real robot.
"""

from __future__ import annotations

import sys

import pytest

from app.config.loader import load_hardware_config
from app.config.models import RobotConfig
from app.controllers.disabled import (
    DisabledBatteryController,
    DisabledEsp32Controller,
    DisabledMissionController,
    DisabledMotorController,
    DisabledNavigationController,
    DisabledUltrasonicController,
    MotionDisabledPlanError,
)
from app.controllers.registry import build_controllers
from app.core.modes import RobotMode
from app.hardware.base import HardwareUnavailableError
from app.hardware.disabled import (
    MOTION_DISABLED_REASON,
    DisabledBatteryMonitor,
    DisabledMotorDriver,
    DisabledUltrasonicArray,
    MotionDisabledError,
)
from app.hardware.factory import HardwareBundle, build_hardware
from app.hardware.simulation.mock_hardware import MockCamera
from app.missions.planner import UnsupportedMissionError
from app.navigation.models import NavState, Waypoint
from app.safety.models import GateState, LinearAngular

_off_pi_only = pytest.mark.skipif(
    sys.platform.startswith("linux"),
    reason="asserts the non-Linux refusal, which must not fire on the Pi",
)


def _vision_config() -> RobotConfig:
    return RobotConfig(mode="vision-only")


class TestDisabledBackends:
    def test_motor_refuses_duty_with_the_one_sentence(self) -> None:
        driver = DisabledMotorDriver()
        with pytest.raises(MotionDisabledError) as raised:
            driver.set_duty(40, 40)
        assert str(raised.value) == MOTION_DISABLED_REASON

    def test_motor_stop_is_tolerant_because_it_is_already_stopped(self) -> None:
        # Shutdown paths and the watchdog halt first; a halt must never raise
        # its way into a crash loop on a chassis with no controller.
        assert DisabledMotorDriver().stop() is None

    def test_motor_state_is_unknown_not_zero(self) -> None:
        with pytest.raises(MotionDisabledError):
            DisabledMotorDriver().state()

    def test_sonar_reports_no_channels(self) -> None:
        array = DisabledUltrasonicArray()
        assert array.labels == []
        scan = array.scan()
        assert scan.samples == {}
        assert scan.simulated is False

    def test_empty_scan_is_an_unknown_hazard_not_clear_space(self) -> None:
        # The safety context reads a None clearance as "do not move". If the
        # absent sonar ever started returning a number, that protection died.
        scan = DisabledUltrasonicArray().scan()
        assert scan.front_clearance_cm() is None
        assert scan.rear_clearance_cm() is None

    def test_battery_has_no_voltage(self) -> None:
        assert DisabledBatteryMonitor().read_mv() is None

    def test_disabled_scan_is_not_labelled_simulated(self) -> None:
        # A `simulated=True` scan would put the mock backend's stamp on data that
        # came from no backend at all, and the screen would read it as a mock.
        assert DisabledUltrasonicArray().scan().simulated is False


class TestDisabledControllers:
    def test_velocity_is_refused_and_recorded(self) -> None:
        motor = DisabledMotorController()
        decision = motor.set_velocity(LinearAngular(0.2, 0.0))
        assert decision.approved is False
        assert decision.state is GateState.DISARMED
        assert decision.command.left_duty == 0
        assert decision.command.right_duty == 0
        assert decision.command.brake is True
        assert MOTION_DISABLED_REASON in decision.reason
        assert motor.last_decision() is decision

    def test_every_absent_controller_is_unavailable_and_unlabelled_as_sim(self) -> None:
        controllers = (DisabledMotorController(), DisabledEsp32Controller(),
                       DisabledUltrasonicController(DisabledUltrasonicArray()),
                       DisabledBatteryController(DisabledBatteryMonitor()))
        for controller in controllers:
            assert controller.simulated is False
            assert controller.available is False

    def test_estop_clearance_is_false_not_true(self) -> None:
        # Answering True would tell the operator a latch had been released.
        assert DisabledMotorController().clear_estop() is False

    def test_esp32_has_no_contact(self) -> None:
        esp32 = DisabledEsp32Controller()
        assert esp32.ping() is False
        assert esp32.heartbeat_ok() is False
        assert esp32.read_sonar() == {"available": False, "reason": MOTION_DISABLED_REASON}
        with pytest.raises(RuntimeError, match="no ESP32 link"):
            esp32.read_battery_mv()

    def test_battery_health_is_unknown(self) -> None:
        from app.diagnostics.battery import BatteryHealth

        battery = DisabledBatteryController(DisabledBatteryMonitor())
        assert battery.read_mv() is None
        assert battery.health() is BatteryHealth.UNKNOWN
        assert battery.ok() is False


class TestDisabledNavigationAndMissions:
    """The refusal that matters: nothing is ever planned, recorded or routed.

    The first version of the mode wired `SimNavigationController` and
    `SimMissionController` over the disabled backends. Motion still could not
    happen, but a request could still be *planned* - a route loaded, a mission
    written to the state file, a velocity intent handed to the gate - which made
    the safety of the mode depend on one refusal call at the end of a chain of
    objects that all behaved like a drive system. These tests pin the shape that
    replaced it: the chain does not start.
    """

    def test_a_mission_refuses_as_a_planner_refusal(self) -> None:
        # Both mission call sites already catch ValueError, so refusing with any
        # other type would escape them and turn a refusal into a crash.
        from app.ai.intent import UserIntent

        mission = DisabledMissionController()
        with pytest.raises(ValueError) as raised:
            mission.plan(UserIntent(action="patrol", text="patrol the dock"))
        assert MOTION_DISABLED_REASON in str(raised.value)
        assert isinstance(raised.value, UnsupportedMissionError)
        assert isinstance(raised.value, MotionDisabledPlanError)

    def test_nothing_is_recorded_and_no_history_is_claimed(self) -> None:
        # A stored mission would appear on the status board as work in progress.
        mission = DisabledMissionController()
        assert mission.records() == []
        with pytest.raises(ValueError, match="was not recorded"):
            mission.record("patrol-1", "patrol")

    def test_a_route_is_never_accepted(self) -> None:
        nav = DisabledNavigationController(DisabledMotorController())
        with pytest.raises(MotionDisabledError):
            nav.route([Waypoint(label="wp1", x_m=1.0, y_m=0.0)])

    def test_a_tick_stops_and_is_not_labelled_simulated(self) -> None:
        nav = DisabledNavigationController(DisabledMotorController())
        result = nav.tick()
        assert result.state is NavState.STOPPED
        assert result.target.linear_mps == 0.0
        assert result.target.angular_rps == 0.0
        assert result.progress == 0.0
        assert result.waypoint is None
        assert result.simulated is False
        assert MOTION_DISABLED_REASON in result.reason

    def test_drive_and_avoid_produce_no_motion(self) -> None:
        motor = DisabledMotorController()
        nav = DisabledNavigationController(motor)
        assert nav.drive(LinearAngular(0.4, 0.1)).approved is False
        assert nav.avoid_action().linear_mps == 0.0
        # No clearance was ever measured, so no direction may be called clear.
        assert nav.path_clear("front") is False
        assert nav.path_clear("rear") is False
        assert motor.last_decision() is not None
        assert motor.last_decision().approved is False

    def test_both_are_absent_and_neither_is_simulated(self) -> None:
        for controller in (DisabledNavigationController(DisabledMotorController()),
                           DisabledMissionController()):
            assert controller.simulated is False
            assert controller.available is False

    def test_lifecycle_calls_are_halt_tolerant(self) -> None:
        # Startup and shutdown walk every controller; refusing to move must not
        # mean refusing to stop.
        nav = DisabledNavigationController(DisabledMotorController())
        mission = DisabledMissionController()
        assert nav.start() is None and nav.stop() is None
        assert mission.start() is None and mission.stop() is None


class TestTheAgentCannotBeWalkedAround:
    """The AI layer's own motion path is closed by the same refusal.

    `RuntimeMissionRequester` is the one place the language model can influence
    the robot, and it does not go through `RobotRuntime.submit()` - it calls the
    mission planner directly. So the guard had to live in the objects handed to
    it, not only at the command boundary above: a model that confidently calls
    `navigate_to` in vision-only mode now gets a refusal back, with no plan, no
    record and no route loaded.
    """

    def _requester(self):
        from app.ai.bridge import RuntimeMissionRequester

        return RuntimeMissionRequester(
            DisabledMissionController(),
            DisabledNavigationController(DisabledMotorController()),
        )

    @pytest.mark.parametrize("tool,kwargs", [
        ("navigate_to", {"waypoint": "w2"}),
        ("start_patrol", {"laps": 2}),
        ("return_to_dock", {}),
        ("follow_person", {}),
    ])
    def test_every_motion_tool_refuses(self, tool: str, kwargs: dict) -> None:
        result = getattr(self._requester(), tool)(**kwargs)
        assert result["ok"] is False
        assert "planner refused" in result["reason"]
        assert MOTION_DISABLED_REASON in result["reason"]
        assert "mission_id" not in result

    def test_a_refused_mission_leaves_no_history_to_show(self) -> None:
        requester = self._requester()
        requester.start_patrol(laps=3)
        assert requester._mission.records() == []

    def test_lifecycle_requests_stay_safe_to_answer_verbatim(self) -> None:
        # Pause/resume/cancel touch mission memory only, and with no mission ever
        # planned they report "unknown" rather than pretending to hold something.
        result = self._requester().cancel("patrol-1")
        assert result == {"ok": False, "mission_id": "patrol-1", "status": "unknown"}


class TestFactoryGates:
    @_off_pi_only
    def test_vision_only_still_refuses_a_non_linux_host(self) -> None:
        # The mode opens real capture devices, so the Linux guard still applies:
        # this is not a way to touch hardware from the dev host.
        with pytest.raises(HardwareUnavailableError):
            build_hardware(_vision_config(), load_hardware_config())

    def test_bundle_defaults_to_motion_available(self) -> None:
        # Additive flag: dev and hardware-test keep the chassis they had before.
        bundle = HardwareBundle(motors=None, ultrasonic=None, battery=None,
                                camera=None, simulated=True)
        assert bundle.motion_available is True


class TestRegistryWiring:
    def _bundle(self) -> HardwareBundle:
        return HardwareBundle(
            motors=DisabledMotorDriver(),
            ultrasonic=DisabledUltrasonicArray(),
            battery=DisabledBatteryMonitor(),
            camera=MockCamera(),
            simulated=False,
            link=None,
            motion_available=False,
        )

    def _registry(self, monkeypatch: pytest.MonkeyPatch, tmp_path):
        # The Pi-only host guard is patched out so the wiring can be inspected on
        # the dev host. Nothing in this path opens a device.
        from app.hardware import real as real_package

        monkeypatch.setattr(real_package, "require_hardware_host", lambda what: None)
        return build_controllers(_vision_config(), load_hardware_config(),
                                 self._bundle(), state_dir=tmp_path)

    def test_absent_controllers_are_labelled_absent(self, monkeypatch, tmp_path) -> None:
        registry = self._registry(monkeypatch, tmp_path)
        assert registry.simulated is False
        assert registry.motion_available is False
        backends = registry.backends()
        assert backends["motor"] == "absent"
        assert backends["esp32"] == "absent"
        assert backends["ultrasonic"] == "absent"
        assert backends["battery"] == "absent"
        assert backends["camera"] == "real"

    def test_simulated_and_real_labels_are_unchanged_for_other_modes(
        self, tmp_path
    ) -> None:
        # The three-way label must not disturb the modes that came before it.
        config = RobotConfig(mode="dev")
        registry = build_controllers(config, load_hardware_config(),
                                     build_hardware(config, load_hardware_config()),
                                     state_dir=tmp_path)
        assert registry.backends()["sim-motor"] == "sim"
        assert registry.motion_available is True

    def test_motion_is_refused_through_the_registry(self, monkeypatch, tmp_path) -> None:
        registry = self._registry(monkeypatch, tmp_path).start()
        try:
            decision = registry.motors.set_velocity(LinearAngular(0.3, 0.0))
            assert decision.approved is False
        finally:
            registry.stop()

    def test_camera_controller_is_real_and_available(self, monkeypatch, tmp_path) -> None:
        registry = self._registry(monkeypatch, tmp_path)
        assert registry.camera is not None
        assert registry.camera.simulated is False
        assert registry.camera.available is True

    def test_no_second_vision_controller(self, monkeypatch, tmp_path) -> None:
        # Same as hardware-test: the camera controller is the trusted path, and a
        # second vision wrapper would be a second opinion nobody asked for.
        assert self._registry(monkeypatch, tmp_path).vision is None

    def test_navigation_and_missions_are_the_disabled_pair(
        self, monkeypatch, tmp_path
    ) -> None:
        # The composition root is what a real process gets, so the class check
        # belongs here and not only in the unit tests above: a future edit that
        # reaches for the `Sim*` pair would put a working planner back into a
        # mode that has no chassis to plan for.
        registry = self._registry(monkeypatch, tmp_path)
        assert isinstance(registry.navigation, DisabledNavigationController)
        assert isinstance(registry.mission, DisabledMissionController)
        backends = registry.backends()
        assert backends["navigation"] == "absent"
        assert backends["mission"] == "absent"

    def test_the_reachable_registry_carries_no_planner_to_walk_into(
        self, monkeypatch, tmp_path
    ) -> None:
        # A simulated planner and a mission store are the objects that *can*
        # produce a route. They must not be reachable from this mode at all.
        registry = self._registry(monkeypatch, tmp_path).start()
        try:
            assert not hasattr(registry.mission, "planner")
            assert not hasattr(registry.mission, "memory")
            assert not hasattr(registry.navigation, "engine")
            assert registry.mission.records() == []
        finally:
            registry.stop()

    def test_other_modes_keep_their_planners(self, tmp_path) -> None:
        # The change is scoped to vision-only: dev/simulation still get a real
        # planner, because a simulated chassis is what those modes claim to have.
        config = RobotConfig(mode="dev")
        registry = build_controllers(config, load_hardware_config(),
                                     build_hardware(config, load_hardware_config()),
                                     state_dir=tmp_path)
        assert hasattr(registry.mission, "planner")
        assert hasattr(registry.navigation, "engine")


class TestStartupDiagnostics:
    def _report(self):
        from app.controllers.disabled import DisabledEsp32Controller
        from app.diagnostics.startup import StartupDiagnostics

        motor = DisabledMotorDriver()
        battery = DisabledBatteryMonitor()
        ultrasonic = DisabledUltrasonicArray()
        bundle = HardwareBundle(motors=motor, ultrasonic=ultrasonic, battery=battery,
                                camera=MockCamera(), simulated=False, link=None,
                                motion_available=False,
                                names={"motors": motor.name, "ultrasonic": ultrasonic.name,
                                       "battery": battery.name, "camera": "MockCamera"})
        diagnostics = StartupDiagnostics(_vision_config(), RobotMode.VISION_ONLY,
                                        bundle, DisabledEsp32Controller(),
                                        state_writable=True)
        return diagnostics.run()

    def test_absent_esp32_does_not_block_ready(self) -> None:
        report = self._report()
        assert report.all_ok is True
        assert "esp32-link" not in report.failed
        assert "battery" not in report.failed

    def test_absent_drive_system_is_stated_as_a_warning(self) -> None:
        report = self._report()
        names = {check.name for check in report.checks}
        assert "motion" in names
        assert any(MOTION_DISABLED_REASON in text for text in report.warnings)

    def test_mode_line_says_motion_unavailable(self) -> None:
        report = self._report()
        mode_check = next(c for c in report.checks if c.name == "mode")
        assert "motion=UNAVAILABLE" in mode_check.detail

    def test_hardware_test_still_treats_a_dead_esp32_as_fatal(self) -> None:
        # The regression this guards: making vision-only forgiving must never
        # make the real robot forgiving about a controller it expected to have.
        from app.diagnostics.startup import StartupDiagnostics

        config = RobotConfig(mode="hardware-test")
        motor = DisabledMotorDriver()
        battery = DisabledBatteryMonitor()
        ultrasonic = DisabledUltrasonicArray()
        bundle = HardwareBundle(motors=motor, ultrasonic=ultrasonic, battery=battery,
                                camera=None, simulated=False, link=None,
                                names={"motors": motor.name, "ultrasonic": ultrasonic.name,
                                       "battery": battery.name, "camera": "off"})
        report = StartupDiagnostics(config, RobotMode.HARDWARE_TEST, bundle,
                                   DisabledEsp32Controller(), state_writable=True).run()
        assert report.all_ok is False
        assert "esp32-link" in report.failed
