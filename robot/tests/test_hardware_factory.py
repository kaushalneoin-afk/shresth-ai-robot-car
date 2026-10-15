"""Tests for the hardware factory (simulated vs real) and mock backends."""

from __future__ import annotations

import sys

import pytest

from app.config.loader import load_hardware_config
from app.config.models import HardwareConfig, RobotConfig
from app.hardware.base import HardwareUnavailableError, MotorState
from app.hardware.factory import build_hardware
from app.hardware.simulation.mock_hardware import (
    MockBatteryMonitor,
    MockCamera,
    MockMotorDriver,
    MockUltrasonicArray,
)


def _hardware_config() -> HardwareConfig:
    return load_hardware_config()


class TestFactory:
    def test_dev_mode_yields_simulated(self) -> None:
        config = RobotConfig(mode="dev")
        bundle = build_hardware(config, _hardware_config())
        assert bundle.simulated is True
        assert bundle.camera is not None

    def test_simulation_mode_yields_simulated(self) -> None:
        config = RobotConfig(mode="simulation")
        bundle = build_hardware(config, _hardware_config())
        assert bundle.simulated is True

    @pytest.mark.skipif(
        sys.platform.startswith("linux"),
        reason="asserts the off-Pi refusal; on a real Pi the guard must not fire",
    )
    def test_hardware_test_refuses_without_bundle(self) -> None:
        config = RobotConfig(mode="hardware-test")
        with pytest.raises(HardwareUnavailableError):
            build_hardware(config, _hardware_config())

    def test_safe_shutdown_stops_motors(self) -> None:
        config = RobotConfig(mode="dev")
        bundle = build_hardware(config, _hardware_config())
        bundle.motors.set_duty(50, 50)
        bundle.safe_shutdown()
        assert bundle.motors.state() == MotorState(left_duty=0, right_duty=0, brake=True)


class TestMockBackends:
    def test_motor_range_enforced(self) -> None:
        driver = MockMotorDriver()
        with pytest.raises(ValueError, match="out of range"):
            driver.set_duty(150, 0)

    def test_motor_history(self) -> None:
        driver = MockMotorDriver()
        driver.set_duty(20, -10)
        assert driver.history[-1]["left"] == 20
        assert driver.history[-1]["right"] == -10
        assert driver.history[-1]["simulated"] is True

    def test_ultrasonic_scan_labeled_simulated(self) -> None:
        array = MockUltrasonicArray(
            {
                "front_left": 120.0,
                "front_center": 40.0,
                "front_right": 85.0,
                "rear": 200.0,
            }
        )
        scan = array.scan()
        assert scan.simulated is True
        assert scan.distance("front_center") == 40.0
        # defaults: front_left 120, front_right 85 -> min is the front-center 40.
        assert scan.front_clearance_cm() == 40.0

    def test_battery_mock_is_simulated_value(self) -> None:
        battery = MockBatteryMonitor(voltage_mv=7_900)
        assert battery.read_mv() == 7_900

    def test_camera_grab_is_labeled_simulated(self) -> None:
        camera = MockCamera(640, 480)
        frame = camera.grab()
        assert frame["source"] == "simulated"
        assert frame["width"] == 640
        assert "SIMULATED" in frame["note"]


class TestBackendSummaryIsTruthful:
    """The boot line is what a reviewer reads to decide what is real.

    `HardwareBundle.__str__` used to print `camera=sim` for any attached camera
    - the ternary asked "is there a camera", not "is it a mock". On the
    2026-10-13 bench it logged `camera=sim` while ov5647 and the USB camera were
    both delivering real frames, so the honest line of that session read as if
    the views were fake.
    """

    def test_a_simulated_bundle_says_so_for_every_backend(self) -> None:
        bundle = build_hardware(RobotConfig(mode="dev"), _hardware_config())
        summary = str(bundle)
        assert "kind=simulated" in summary
        assert "camera=MockCamera" in summary
        assert "camera=sim" not in summary

    def test_a_real_camera_is_never_summarised_as_sim(self) -> None:
        from app.hardware.factory import HardwareBundle

        class _RealCamera:
            def grab(self) -> dict:
                return {"ok": True, "source": "real"}

            def close(self) -> None:
                return None

        bundle = HardwareBundle(
            motors=MockMotorDriver(),
            ultrasonic=MockUltrasonicArray(),
            battery=MockBatteryMonitor(voltage_mv=7_800),
            camera=_RealCamera(),
            simulated=False,
            names={"motors": "Esp32MotorDriver", "ultrasonic": "RealUltrasonic",
                   "battery": "RealBatteryMonitor", "camera": "RealCamera"},
        )
        assert str(bundle) == ("kind=real motors=Esp32MotorDriver "
                               "ultrasonic=RealUltrasonic battery=RealBatteryMonitor "
                               "camera=RealCamera")

    def test_a_missing_camera_is_reported_as_off_not_sim(self) -> None:
        from app.hardware.factory import HardwareBundle

        bundle = HardwareBundle(
            motors=MockMotorDriver(),
            ultrasonic=MockUltrasonicArray(),
            battery=MockBatteryMonitor(voltage_mv=7_800),
            camera=None,
            simulated=False,
            names={"motors": "Esp32MotorDriver", "ultrasonic": "RealUltrasonic",
                   "battery": "RealBatteryMonitor", "camera": "off"},
        )
        assert "camera=off" in str(bundle)
