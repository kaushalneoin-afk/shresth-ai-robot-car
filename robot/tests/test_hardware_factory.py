"""Tests for the hardware factory (simulated vs real) and mock backends."""

from __future__ import annotations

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
