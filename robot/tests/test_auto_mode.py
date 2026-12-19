"""One service, two halves: `auto` mode, the drive-fault fallback, battery sense.

These are the rules that decide whether the robot may move, so they are asserted
without hardware: a fake device node, a fake report and a fake probe. What is
checked is the decision, not the wiring.
"""

from __future__ import annotations

import os
import sys

import pytest

from app.config.environment import EnvironmentConfig
from app.config.models import RobotConfig
from app.core.modes import RobotMode, resolve_mode
from app.diagnostics.startup import StartupCheck, StartupDiagnostics, StartupReport
from app.main import RobotRuntime, drive_only_failure


class _Report:
    """Just enough of a StartupReport for the drive-only predicate."""

    def __init__(self, *checks: StartupCheck) -> None:
        self.checks = list(checks)


def _fail(name: str, critical: bool = True) -> StartupCheck:
    return StartupCheck(name, ok=False, critical=critical, detail=name)


def _ok(name: str) -> StartupCheck:
    return StartupCheck(name, ok=True, detail=name)


class TestAutoResolution:
    def test_a_present_node_selects_the_drive_system(self, tmp_path):
        node = tmp_path / "esp32"
        node.write_text("")
        assert resolve_mode("auto", esp32_path=str(node)) is RobotMode.HARDWARE_TEST

    def test_an_absent_node_selects_perception_without_motion(self, tmp_path):
        missing = tmp_path / "gone"
        expected = (
            RobotMode.VISION_ONLY
            if sys.platform.startswith("linux")
            else RobotMode.SIMULATION
        )
        assert resolve_mode("auto", esp32_path=str(missing)) is expected

    def test_a_dangling_symlink_is_not_a_drive_system(self, tmp_path):
        # /dev/esp32 is a udev symlink. When the chip is unplugged the link can
        # survive while its target vanishes, and that must not boot a mode whose
        # controller cannot answer.
        link = tmp_path / "esp32"
        try:
            os.symlink(str(tmp_path / "vanished"), str(link))
        except (OSError, NotImplementedError):  # Windows without dev privileges
            pytest.skip("cannot create symlinks on this host")
        expected = (
            RobotMode.VISION_ONLY
            if sys.platform.startswith("linux")
            else RobotMode.SIMULATION
        )
        assert resolve_mode("auto", esp32_path=str(link)) is expected

    def test_the_configured_port_beats_the_environment(self, tmp_path, monkeypatch):
        node = tmp_path / "real"
        node.write_text("")
        monkeypatch.setenv("PIEBOT_UART_PORT", str(tmp_path / "other"))
        assert resolve_mode("auto", esp32_path=str(node)) is RobotMode.HARDWARE_TEST

    def test_the_environment_is_used_when_no_path_is_passed(self, tmp_path, monkeypatch):
        monkeypatch.setenv("PIEBOT_UART_PORT", str(tmp_path / "absent"))
        expected = (
            RobotMode.VISION_ONLY
            if sys.platform.startswith("linux")
            else RobotMode.SIMULATION
        )
        assert resolve_mode("auto") is expected

    def test_auto_never_reaches_the_runtime_as_a_mode(self, tmp_path):
        resolved = resolve_mode("auto", esp32_path=str(tmp_path))
        assert resolved.value in {"hardware-test", "vision-only"}

    def test_the_error_still_names_every_accepted_value(self, monkeypatch):
        monkeypatch.delenv("ROBOT_MODE", raising=False)
        with pytest.raises(ValueError) as exc:
            resolve_mode("automatik")
        assert "auto" in str(exc.value)


class TestConfigAcceptsAuto:
    def test_the_loader_does_not_reject_an_auto_environment(self, tmp_path, monkeypatch):
        # `$ROBOT_MODE` is written into the config by the loader before anything
        # resolves it, so validation has to carry the word or the boot dies in
        # pydantic instead of in the mode layer.
        from app.config.loader import load_robot_config

        monkeypatch.setenv("ROBOT_MODE", "auto")
        assert load_robot_config().mode == "auto"

    def test_an_unresolved_auto_is_not_a_hardware_mode(self):
        # If `auto` ever leaked into the factory it must fail loudly rather than
        # quietly build simulated backends for a real robot.
        from app.hardware.factory import build_hardware

        with pytest.raises(ValueError):
            build_hardware(RobotConfig(mode="auto"), _hardware_config())

    def test_the_environment_snapshot_carries_auto(self, monkeypatch):
        # The 2026-10-18 crash loop, measured on the board: the merged unit sets
        # ROBOT_MODE=auto and RobotRuntime snapshots $ROBOT_MODE into
        # EnvironmentConfig BEFORE resolve_mode ever sees it. That validator
        # still knew only the four real modes, so the service died in pydantic
        # on every single start and the appliance had no brain. Acceptance at the
        # robot-config layer above did not catch it; both gates have to agree.
        from app.config.environment import load_environment

        monkeypatch.setenv("ROBOT_MODE", "auto")
        assert load_environment().mode == "auto"

    def test_both_command_lines_accept_the_word_the_unit_ships(self):
        from app.cli import build_parser as cli_parser
        from app.main import build_parser as main_parser

        assert main_parser().parse_args(["--mode", "auto"]).mode == "auto"
        assert cli_parser().parse_args(["--mode", "auto", "env"]).mode == "auto"

    @pytest.mark.skipif(
        sys.platform.startswith("linux"),
        reason="asserts the off-Pi host fallback, which must not fire on the Pi",
    )
    def test_auto_is_resolved_before_the_factory_sees_it(self, tmp_path):
        # `auto` must never reach the hardware factory's real-backend path on a
        # non-Linux host. With no ESP32 node present it resolves to simulation
        # and the runtime starts cleanly - that is the proof the resolver ran
        # first and chose simulated backends instead of fabricating hardware.
        from app.config.environment import EnvironmentConfig
        from app.main import RobotRuntime

        env = EnvironmentConfig(mode="auto", state_dir=tmp_path / "state")
        rt = RobotRuntime(env=env)
        assert rt.mode is RobotMode.SIMULATION
        assert rt.hardware.simulated
        rt.shutdown()


def _hardware_config():
    from app.config.loader import load_hardware_config

    return load_hardware_config()


class TestDriveOnlyFailure:
    def test_a_silent_controller_is_alone_a_drive_fault(self):
        assert drive_only_failure(_Report(_ok("config"), _fail("esp32-link"))) is True

    def test_battery_is_part_of_the_same_link(self):
        report = _Report(_ok("config"), _fail("esp32-link"), _fail("battery"))
        assert drive_only_failure(report) is True

    def test_anything_else_is_not_degradable(self):
        # A config or state-dir fault says nothing about the drive system being
        # absent, so falling back would hide a real fault behind a working camera.
        report = _Report(_fail("config"), _fail("esp32-link"))
        assert drive_only_failure(report) is False

    def test_a_healthy_boot_is_not_a_failure(self):
        assert drive_only_failure(_Report(_ok("config"), _ok("esp32-link"))) is False

    def test_non_critical_failures_do_not_trigger_it(self):
        report = _Report(_ok("config"), _fail("battery-sense", critical=False))
        assert drive_only_failure(report) is False


class _Bundle:
    simulated = False
    motion_available = True

    def __bool__(self) -> bool:
        return True


class _Probe:
    _GOOD_SONAR = {"front_left": 120.0, "front_center": 90.0,
                   "front_right": 85.0, "rear": 200.0}

    def __init__(self, mv, sonar=None) -> None:
        self._mv = mv
        self._sonar = self._GOOD_SONAR if sonar is None else sonar
        self.sonar_calls = 0

    def ping(self) -> bool:
        return True

    def read_battery_mv(self):
        if isinstance(self._mv, Exception):
            raise self._mv
        return self._mv

    def read_sonar(self):
        self.sonar_calls += 1
        if isinstance(self._sonar, Exception):
            raise self._sonar
        if isinstance(self._sonar, list):
            # A per-attempt script: the chip samples one sensor per slot and the
            # port open resets it, so early reads legitimately show less.
            return dict(self._sonar[min(self.sonar_calls - 1, len(self._sonar) - 1)])
        return dict(self._sonar)


def _diagnostics(mv, mode: RobotMode = RobotMode.HARDWARE_TEST, sonar=None):
    return StartupDiagnostics(RobotConfig(mode=mode.value), mode, _Bundle(),
                              _Probe(mv, sonar=sonar), state_writable=True)



class TestBatterySense:
    def test_an_implausible_reading_is_a_named_fault(self):
        # Measured on this bench 2026-10-18: the full service booted and reported
        # PASS for a 2S pack reading 1390 mV, which is the divider, not the pack.
        report = _diagnostics(1390).run()
        sense = next(c for c in report.checks if c.name == "battery-sense")
        assert sense.ok is False
        assert "1390 mV" in sense.detail

    def test_the_implausible_reading_does_not_block_the_boot(self):
        # The operator declared the battery advisory on 2026-09-30; a bad sense
        # line must be said out loud without switching the robot off. `failed`
        # lists critical checks only, so the warning text is the proof it was said.
        report = _diagnostics(1390).run()
        assert report.all_ok is True
        assert report.failed == []
        assert any("OUTSIDE the plausible" in text for text in report.warnings)

    def test_a_plausible_reading_passes(self):
        report = _diagnostics(7_800).run()
        assert next(c for c in report.checks
                    if c.name == "battery-sense").ok is True

    def test_no_reading_is_not_judged_for_plausibility(self):
        report = _diagnostics(None).run()
        assert not [c for c in report.checks if c.name == "battery-sense"]

    def test_the_battery_line_states_that_only_the_read_was_checked(self):
        report = _diagnostics(1390).run()
        battery = next(c for c in report.checks if c.name == "battery")
        assert "read 1390 mV" in battery.detail

    def _advisory_report(self, mv, sonar=None):
        """The same boot with the operator's advisory declaration applied."""
        config = RobotConfig(mode=RobotMode.HARDWARE_TEST.value)
        config.battery.protect_motion = False
        return StartupDiagnostics(config, RobotMode.HARDWARE_TEST, _Bundle(),
                                  _Probe(mv, sonar=sonar),
                                  state_writable=True).run()

    def test_an_unsensed_pack_refuses_motion_while_the_interlock_is_on(self):
        # Fail-closed stays fail-closed: with protect_motion true, "not sensed"
        # means the robot that claims to police its pack must not drive it.
        report = _diagnostics(None).run()
        battery = next(c for c in report.checks if c.name == "battery")
        assert battery.ok is False
        assert battery.critical is True
        assert "battery" in report.failed
        assert drive_only_failure(report) is True

    def test_an_unsensed_pack_is_advisory_when_the_operator_declared_it(self):
        # Measured on the bench 2026-10-20: the GPIO9 divider is physically
        # disconnected (the pack is watched with an external meter) and
        # protect_motion is false. The critical battery line then tore down a
        # healthy drive link - PING answered, 4/4 sonars echoed - and rebuilt
        # the process as vision-only, so no motor step could run at all.
        report = self._advisory_report(None)
        battery = next(c for c in report.checks if c.name == "battery")
        assert battery.ok is False
        assert battery.critical is False
        assert report.failed == []
        assert drive_only_failure(report) is False
        assert any("protect_motion is false" in text for text in report.warnings)

    def test_a_raising_battery_read_is_advisory_the_same_way(self):
        report = self._advisory_report(RuntimeError("no plausible reading"))
        battery = next(c for c in report.checks if c.name == "battery")
        assert battery.ok is False
        assert battery.critical is False
        assert "not being sensed" in battery.detail

    def test_a_dead_link_still_ends_the_drive_system_when_battery_is_advisory(self):
        # The advisory override is about the ADC, never about the controller:
        # ping False stays critical, so a silent chip still cannot be driven.
        config = RobotConfig(mode=RobotMode.HARDWARE_TEST.value)
        config.battery.protect_motion = False

        class _Silent(_Probe):
            def ping(self):
                return False

        report = StartupDiagnostics(config, RobotMode.HARDWARE_TEST, _Bundle(),
                                    _Silent(None), state_writable=True).run()
        assert "esp32-link" in report.failed
        assert drive_only_failure(report) is True


def _no_sleep(monkeypatch):
    """`_check_sonar` spaces its reads 0.3 s apart; a test needs no wall clock."""
    monkeypatch.setattr("app.diagnostics.startup.time.sleep", lambda _s: None)


class TestSonarStartup:
    """One dead beam stops the whole drive system, so boot has to name it.

    The firmware holds every motor frame on `sonar_fault_` (fail-closed, and
    correct), and measured on the bench 2026-10-18 `front_right` (trig 18 /
    echo 5) never echoes at all. Before this check the operator's only clue was
    a STATUS bit and a bare NACK, which says a sonar is unhappy and not which
    wire to look at.
    """

    def _sonar(self, report):
        return [c for c in report.checks if c.name == "sonar"]

    def test_four_echoing_beams_pass(self):
        report = _diagnostics(7_800).run()
        check = self._sonar(report)[0]
        assert check.ok is True
        assert "all 4 sonars echo" in check.detail

    def test_a_beam_that_never_echoes_is_named(self):
        report = _diagnostics(7_800, sonar={
            "front_left": 120.0, "front_center": 90.0,
            "front_right": None, "rear": 200.0}).run()
        check = self._sonar(report)[0]
        assert check.ok is False
        assert "front_right" in check.detail
        assert "SONAR_FAULT" in check.detail
        assert "5V->3.3V" in check.detail  # the divider that has to be fixed
        # The other reason a face answers with nothing: an HC-SR04 aimed past its
        # 400 cm ceiling cannot prove it works, so the operator has to be told to
        # put a target in front of it, not only to check the wire.
        assert "400 cm" in check.detail

    def test_a_dead_beam_is_a_warning_not_a_blocked_boot(self):
        report = _diagnostics(7_800, sonar={
            "front_left": 120.0, "front_center": 90.0,
            "front_right": None, "rear": 200.0}).run()
        assert report.all_ok is True
        assert report.failed == []
        assert any("NO ECHO EVER FROM" in text for text in report.warnings)

    def test_a_beam_that_answers_late_is_not_reported_dead(self, monkeypatch):
        _no_sleep(monkeypatch)
        # The port open resets the ESP32 and it samples one sensor per slot, so
        # the first read legitimately holds nothing. Reporting that as a dead
        # sensor would send the operator hunting a wire that is fine.
        report = _diagnostics(7_800, sonar=[
            {"front_left": 120.0, "front_center": 90.0,
             "front_right": None, "rear": None},
            {"front_left": 120.0, "front_center": 90.0,
             "front_right": 85.0, "rear": None},
            {"front_left": 120.0, "front_center": 90.0,
             "front_right": 85.0, "rear": 200.0},
        ]).run()
        check = self._sonar(report)[0]
        assert check.ok is True

    def test_a_valid_reading_inside_the_stop_distance_is_obstacle_stop(self):
        # Measured 2026-10-18: front_left reported a constant 6 cm off its own
        # mount. That is a VALID distance, so the fault check passes and the
        # wheels still never turn - the other half of "why won't it move".
        report = _diagnostics(7_800, sonar={
            "front_left": 6.0, "front_center": 90.0,
            "front_right": 85.0, "rear": 200.0}).run()
        near = next(c for c in report.checks if c.name == "sonar-near-field")
        assert near.ok is False
        assert "front_left at 6 cm" in near.detail
        assert "OBSTACLE_STOP" in near.detail

    def test_a_clear_field_gets_no_near_field_warning(self):
        report = _diagnostics(7_800).run()
        assert not [c for c in report.checks if c.name == "sonar-near-field"]

    def test_a_dead_beam_and_a_near_field_reading_are_both_said(self):
        # The two holds are independent, and on the bench they were simultaneous:
        # front_right blind AND front_left reading its own mount.
        report = _diagnostics(7_800, sonar={
            "front_left": 6.0, "front_center": 90.0,
            "front_right": None, "rear": 8.0}).run()
        names = {c.name: c for c in report.checks}
        assert names["sonar"].ok is False
        assert "front_right" in names["sonar"].detail
        assert names["sonar-near-field"].ok is False
        assert "front_left at 6 cm" in names["sonar-near-field"].detail
        assert "rear at 8 cm" in names["sonar-near-field"].detail

    def test_a_raising_sonar_read_is_reported_as_a_failed_read(self, monkeypatch):
        _no_sleep(monkeypatch)
        report = _diagnostics(7_800, sonar=OSError("device gone")).run()
        check = self._sonar(report)[0]
        assert check.ok is False
        assert "sonar read failed" in check.detail

    def test_a_probe_that_answers_nothing_says_nothing_about_beams(self):
        # A controller with no link (or a simulated one) returns a status dict,
        # not distances. Naming dead beams there would be a fabricated reading.
        report = _diagnostics(7_800, sonar={"available": False}).run()
        check = self._sonar(report)[0]
        assert check.ok is False
        assert "no distance map" in check.detail
        assert "front_left" not in check.detail

    def test_vision_only_asks_the_chip_it_does_not_have(self):
        from app.core.modes import RobotMode as _M

        report = StartupDiagnostics(
            RobotConfig(mode="vision-only"), _M.VISION_ONLY, _Bundle(),
            _Probe(7_800), state_writable=True).run()
        assert self._sonar(report) == []


class _FakeRegistry:
    """Stands in for a controller registry so the fallback can be tested without
    a drive system: it records that the old one was shut down and the new one
    started, and answers the diagnostics probe like an absent chip."""

    def __init__(self) -> None:
        from app.controllers.disabled import DisabledEsp32Controller

        self.esp32 = DisabledEsp32Controller()
        self.starts = 0
        self.shutdowns = 0

    def start(self):
        self.starts += 1
        return self

    def safe_shutdown(self) -> None:
        self.shutdowns += 1


def _no_drive_bundle():
    """The bundle `build_hardware` returns for vision-only, assembled directly
    because `require_hardware_host` refuses to build it off the Pi."""
    from app.hardware.disabled import (
        DisabledBatteryMonitor,
        DisabledMotorDriver,
        DisabledUltrasonicArray,
    )
    from app.hardware.factory import HardwareBundle

    motors = DisabledMotorDriver()
    ultrasonic = DisabledUltrasonicArray()
    battery = DisabledBatteryMonitor()
    return HardwareBundle(motors=motors, ultrasonic=ultrasonic, battery=battery,
                          camera=None, simulated=False, link=None,
                          motion_available=False,
                          names={"motors": motors.name, "ultrasonic": ultrasonic.name,
                                 "battery": battery.name, "camera": "off"})


def _drive_failed_report() -> StartupReport:
    return StartupReport([
        StartupCheck("config", ok=True, detail="robot up", critical=True),
        StartupCheck("esp32-link", ok=False, critical=True,
                     detail="ESP32 not reachable"),
        StartupCheck("battery", ok=False, critical=True, detail="no battery read"),
    ])


def _fallback_runtime(tmp_path, monkeypatch):
    """A running dev runtime whose rebuild paths are replaced by the two backends
    the vision-only factory would have produced on the Pi."""
    env = EnvironmentConfig(state_dir=tmp_path / "state")
    rt = RobotRuntime(env=env)
    bundle = _no_drive_bundle()
    registry = _FakeRegistry()
    monkeypatch.setattr("app.hardware.factory.build_hardware", lambda *_a: bundle)
    monkeypatch.setattr("app.main.build_controllers", lambda *_a, **_kw: registry)
    rt.registry = _FakeRegistry()
    return rt, bundle, registry


class TestDriveFallback:
    def test_a_silent_drive_system_continues_as_vision_only(self, tmp_path, monkeypatch):
        rt, bundle, registry = _fallback_runtime(tmp_path, monkeypatch)
        old = rt.registry
        report = rt._fall_back_to_perception(_drive_failed_report())
        assert report is not None
        assert (rt.mode, rt.config.mode, rt.app.mode) == (
            RobotMode.VISION_ONLY, "vision-only", RobotMode.VISION_ONLY)
        assert rt.hardware is bundle and rt.app.hardware is bundle
        assert rt.drive_faulted is True
        assert old.shutdowns == 1 and registry.starts == 1

    def test_the_fallen_back_boot_is_ready_but_still_reports_the_fault(
            self, tmp_path, monkeypatch):
        # Two truths at once, or the kiosk lies: the perception stack may run, and
        # the drive system is broken. A critical `drive-fallback` would have
        # killed the boot; a passing one would have hidden the fault.
        rt, _bundle, _registry = _fallback_runtime(tmp_path, monkeypatch)
        report = rt._fall_back_to_perception(_drive_failed_report())
        assert report.all_ok is True
        assert report.failed == []
        fallback = next(c for c in report.checks if c.name == "drive-fallback")
        assert fallback.ok is False
        assert fallback.critical is False
        assert "esp32-link" in fallback.detail

    def test_motion_is_unavailable_after_the_fallback(self, tmp_path, monkeypatch):
        rt, bundle, _registry = _fallback_runtime(tmp_path, monkeypatch)
        rt._fall_back_to_perception(_drive_failed_report())
        assert bundle.motion_available is False
        assert rt.hardware.motion_available is False

    def test_the_fallback_drops_the_roaming_controller(self, tmp_path, monkeypatch):
        # Roaming was built around the drive registry that just shut down. If it
        # survived, the main loop would keep ticking a controller holding a dead
        # motor service - and on a boot that never had a drive system the
        # attribute did not exist at all, which killed the loop on tick one.
        rt, _bundle, _registry = _fallback_runtime(tmp_path, monkeypatch)
        assert rt.roaming is not None
        rt._fall_back_to_perception(_drive_failed_report())
        assert rt.roaming is None

    def test_the_health_monitor_is_repointed_at_the_absent_backends(
            self, tmp_path, monkeypatch):
        # The monitor was built with the drive system's own probes. If the
        # fallback left it alone, every later battery and sonar number would come
        # from a serial link that was never opened.
        rt, bundle, _registry = _fallback_runtime(tmp_path, monkeypatch)
        rt._fall_back_to_perception(_drive_failed_report())
        assert rt.health.battery is bundle.battery
        assert rt.health.ultrasonic is bundle.ultrasonic

    def test_a_non_drive_fault_is_never_downgraded(self, tmp_path, monkeypatch):
        # A state-dir or config failure says nothing about the chip. Falling back
        # there would hide the real fault behind a working camera.
        rt, _bundle, registry = _fallback_runtime(tmp_path, monkeypatch)
        before_mode, before_hardware = rt.mode, rt.hardware
        report = StartupReport([StartupCheck(
            "state-dir", ok=False, critical=True, detail="state not writable")])
        assert rt._fall_back_to_perception(report) is None
        assert rt.mode is before_mode
        assert rt.hardware is before_hardware
        assert rt.drive_faulted is False
        assert registry.starts == 0
