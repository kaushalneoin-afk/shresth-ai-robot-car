"""Tests for the hardware-test real backends and their safety guards.

These run on the dev host (non-Linux), so they exercise the real backends
against the *simulated* ESP32 link and assert that every hardware construct
REFUSES to build on a non-Linux host (no pin/device access from dev).
"""

from __future__ import annotations

import sys

import pytest

from app.communication.link import Esp32LinkClient, SimulatedEsp32
from app.config.loader import load_hardware_config
from app.config.models import RobotConfig
from app.controllers.registry import build_controllers
from app.hardware.base import SONAR_NO_TARGET_CM, HardwareUnavailableError, MotorState
from app.hardware.factory import build_hardware
from app.hardware.real.backends import (
    Esp32MotorDriver,
    RealBatteryMonitor,
    RealUltrasonic,
)


def _real_link(
    battery_mv: int = 7_500,
    ultrasonic_cm: dict[str, float] | None = None,
) -> Esp32LinkClient:
    sim = SimulatedEsp32(battery_mv=battery_mv, ultrasonic_cm=ultrasonic_cm)
    sim.open()
    link = Esp32LinkClient(sim, retries=1)
    link.open()
    return link


class TestEsp32MotorDriver:
    def test_set_duty_clamps_to_duty_range(self) -> None:
        link = _real_link()
        driver = Esp32MotorDriver(link)
        driver.set_duty(120, -50)
        assert driver.state() == MotorState(100, -50, False, simulated=False)
        assert link.link.last_motor == (100, -50, False)

    def test_stop_sends_brake(self) -> None:
        link = _real_link()
        driver = Esp32MotorDriver(link)
        driver.set_duty(30, 30)
        driver.stop()
        assert driver.state().brake is True
        assert link.link.last_motor == (0, 0, True)

    def test_stop_is_safe_when_link_closed(self) -> None:
        link = _real_link()
        driver = Esp32MotorDriver(link)
        link.close()
        driver.stop()  # must not raise (bundle may be re-stopped after link close)
        assert driver.state().brake is True


class TestRealUltrasonic:
    def test_scan_is_real_and_maps_labels_and_angles(self) -> None:
        link = _real_link()
        array = RealUltrasonic(link)
        assert array.labels == ["front_left", "front_center", "front_right", "rear"]
        scan = array.scan()
        assert scan.simulated is False
        assert scan.samples["front_left"].simulated is False
        assert scan.samples["front_center"].angle_deg == 0.0
        assert scan.samples["front_right"].angle_deg == 45.0
        assert scan.samples["rear"].angle_deg == 180.0
        assert scan.distance("front_center") == 34.0

    def test_scan_passes_real_values_from_link(self) -> None:
        link = _real_link(
            ultrasonic_cm={
                "front_left": 19.0,
                "front_center": 20.0,
                "front_right": 21.0,
                "rear": 17.0,
            }
        )
        scan = RealUltrasonic(link).scan()
        assert scan.front_clearance_cm() == 19.0
        assert scan.rear_clearance_cm() == 17.0

    def test_scan_marks_missing_channels_as_none(self) -> None:
        link = _real_link()
        link.link.ultrasonic_cm = {"front_left": 50.0}  # other three channels absent
        scan = RealUltrasonic(link).scan()
        assert scan.distance("front_left") == 50.0
        assert scan.distance("front_center") is None
        assert scan.distance("front_right") is None
        assert scan.distance("rear") is None

    def test_dead_front_channel_makes_clearance_unknown(self) -> None:
        """A flank nobody has ever heard from is an unknown hazard: no forward.

        This is the no-proof-of-life case, not the empty-beam case. The array was
        just constructed, so `front_right` has not echoed once and there is no way
        to tell "pointing at nothing" from "the echo wire is not connected".
        """
        link = _real_link()
        link.link.ultrasonic_cm = {
            "front_left": 190.0,
            "front_center": 200.0,
            "rear": 150.0,
        }
        scan = RealUltrasonic(link).scan()
        assert scan.distance("front_right") is None
        assert scan.front_clearance_cm() is None

    def test_a_proven_beam_that_goes_quiet_reads_as_open_space(self) -> None:
        """The bench bug of 2026-11-03: an empty front is not a broken front.

        One echo proves the trigger pin, the wire, the 5V->3.3V divider and the
        transducer for that channel, so every silence after it is the beam looking
        past the 400 cm the firmware measures to. The value published is that
        ceiling - the widest clearance the array can honestly claim - and it is
        labelled `no_target` so no sentence can call it a distance that bounced.
        """
        link = _real_link()
        array = RealUltrasonic(link)
        assert array.scan().distance("front_center") == 34.0  # proves itself
        link.link.ultrasonic_cm = {"front_left": 50.0, "front_center": None,
                                   "front_right": 60.0, "rear": 150.0}
        centre = array.scan().samples["front_center"]
        assert centre.distance_cm == SONAR_NO_TARGET_CM
        assert centre.no_target is True
        assert centre.note == "no target within 400 cm"

    def test_a_channel_that_has_never_echoed_is_not_open_space(self) -> None:
        """The half of the rule that keeps the robot from driving blind.

        Same wire answer - no echo - and the opposite meaning. Absence of proof is
        not proof of room, so this channel stays None and the arc stays refused.
        """
        link = _real_link()
        link.link.ultrasonic_cm = {"front_left": 50.0, "front_center": None,
                                   "front_right": 60.0, "rear": 150.0}
        scan = RealUltrasonic(link).scan()
        centre = scan.samples["front_center"]
        assert centre.distance_cm is None
        assert centre.no_target is False
        assert "has not echoed" in centre.note
        assert scan.front_clearance_cm() is None

    def test_proof_of_life_is_per_channel(self) -> None:
        """One long corridor on one face buys nothing for the other three."""
        link = _real_link()
        array = RealUltrasonic(link)
        link.link.ultrasonic_cm = {"front_left": 30.0, "front_center": None,
                                   "front_right": None, "rear": None}
        array.scan()
        assert array.proven == frozenset({"front_left"})
        link.link.ultrasonic_cm = {label: None for label in
                                   ("front_left", "front_center",
                                    "front_right", "rear")}
        scan = array.scan()
        assert scan.samples["front_left"].no_target is True
        for label in ("front_center", "front_right", "rear"):
            assert scan.samples[label].distance_cm is None, label
        assert scan.front_clearance_cm() is None
        assert scan.rear_clearance_cm() is None

    def test_all_front_channels_required_for_a_numeric_clearance(self) -> None:
        link = _real_link()
        link.link.ultrasonic_cm = {
            "front_left": 190.0,
            "front_center": 200.0,
            "front_right": 210.0,
            "rear": 150.0,
        }
        scan = RealUltrasonic(link).scan()
        assert scan.front_clearance_cm() == 190.0


class TestRealBatteryMonitor:
    def test_reads_real_voltage(self) -> None:
        link = _real_link(battery_mv=7_580)
        monitor = RealBatteryMonitor(link, settle_s=0.0)
        assert monitor.read_mv() == 7_580

    def test_settle_runs_once(self) -> None:
        link = _real_link(battery_mv=7_500)
        monitor = RealBatteryMonitor(link, settle_s=0.0)
        monitor.read_mv()
        assert monitor._settled is True

    def test_zero_voltage_reports_unknown(self) -> None:
        # 0 mV is stale/unconnected (EMA never sampled); must be None, not a
        # healthy voltage, so the safety gate refuses motion.
        link = _real_link(battery_mv=0)
        assert RealBatteryMonitor(link, settle_s=0.0).read_mv() is None


class TestHardwareTestGuards:
    @pytest.mark.skipif(
        sys.platform.startswith("linux"),
        reason="asserts the off-Pi refusal; on a real Pi the guard must not fire",
    )
    def test_factory_real_refuses_on_non_linux(self) -> None:
        config = RobotConfig(mode="hardware-test")
        with pytest.raises(HardwareUnavailableError):
            build_hardware(config, load_hardware_config())

    @pytest.mark.skipif(
        sys.platform.startswith("linux"),
        reason="asserts the off-Pi refusal; on a real Pi the guard must not fire",
    )
    def test_registry_real_refuses_on_non_linux(self, tmp_path) -> None:
        config = RobotConfig(mode="hardware-test")
        bundle = object()  # never touched: the host guard fires first
        with pytest.raises(HardwareUnavailableError):
            build_controllers(
                config, load_hardware_config(), bundle, state_dir=tmp_path
            )


class TestUartPortOverride:
    def test_piebot_uart_port_override(self, monkeypatch) -> None:
        monkeypatch.setenv("PIEBOT_UART_PORT", "/dev/ttyACM0")
        hw = load_hardware_config()
        assert hw.controller.uart_port == "/dev/ttyACM0"

    def test_default_port_kept_without_override(self, monkeypatch) -> None:
        monkeypatch.delenv("PIEBOT_UART_PORT", raising=False)
        hw = load_hardware_config()
        assert hw.controller.uart_port == "/dev/ttyS0"
