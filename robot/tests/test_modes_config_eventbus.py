"""Tests for modes, config loading, and the event bus."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from app.config.loader import load_hardware_config, load_robot_config, resolve_state_dir
from app.config.models import RobotConfig
from app.core.event_bus import EventBus
from app.core.modes import RobotMode, resolve_mode


class TestModes:
    def test_default_is_dev(self) -> None:
        assert resolve_mode(None) is RobotMode.DEV

    def test_explicit_mode(self) -> None:
        assert resolve_mode("simulation") is RobotMode.SIMULATION
        assert resolve_mode("hardware-test") is RobotMode.HARDWARE_TEST

    def test_env_override(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("ROBOT_MODE", "simulation")
        assert resolve_mode(None) is RobotMode.SIMULATION

    def test_cli_wins_over_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("ROBOT_MODE", "simulation")
        assert resolve_mode("dev") is RobotMode.DEV

    def test_unknown_mode_raises(self) -> None:
        with pytest.raises(ValueError, match="unknown robot mode"):
            resolve_mode("flying")

    def test_is_hardware_flag(self) -> None:
        assert RobotMode.HARDWARE_TEST.is_hardware
        assert not RobotMode.DEV.is_hardware
        assert RobotMode.DEV.is_simulated

    def test_vision_only_is_resolvable(self) -> None:
        assert resolve_mode("vision-only") is RobotMode.VISION_ONLY

    def test_vision_only_opens_real_perception_without_motion(self) -> None:
        # The whole point of the mode: real capture, and no drive system to
        # command. Both halves must hold or the mode is either useless or unsafe.
        assert RobotMode.VISION_ONLY.has_real_perception
        assert RobotMode.VISION_ONLY.motion_available is False

    def test_vision_only_does_not_claim_hardware_mode(self) -> None:
        # `is_hardware` gates the ESP32 link, motor frames and the GPIO page. A
        # mode with no controller must never acquire those privileges.
        assert RobotMode.VISION_ONLY.is_hardware is False
        assert RobotMode.HARDWARE_TEST.is_hardware is True
        assert RobotMode.HARDWARE_TEST.motion_available is True

    def test_real_perception_modes_matches_the_camera_gate(self) -> None:
        from app.core.modes import REAL_PERCEPTION_MODES

        assert set(REAL_PERCEPTION_MODES) == {m.value for m in RobotMode
                                              if m.has_real_perception}


class TestConfig:
    def test_default_robot_config_loads(self) -> None:
        config = load_robot_config()
        assert isinstance(config, RobotConfig)
        assert config.robot_name
        assert config.motion.max_duty > 0
        assert config.esp32.baudrate == 115200

    def test_hardware_config_loads(self) -> None:
        hardware = load_hardware_config()
        assert hardware.controller.motor_driver.left.en.pin > 0
        assert len(hardware.controller.ultrasonic) == 4
        assert hardware.camera.width > 0

    def test_state_dir_created_then_cleanup(self, tmp_path: Path) -> None:
        os.environ["ROBOT_STATE_DIR"] = str(tmp_path / "nested" / "state")
        try:
            path = resolve_state_dir()
            assert path.is_dir()
        finally:
            del os.environ["ROBOT_STATE_DIR"]

    def test_defaults_are_safe(self) -> None:
        config = load_robot_config()
        assert config.motion.max_forward_speed_mps >= 0.1
        assert config.ultrasonic.front_clearance_cm >= 10
        assert config.battery.critical_voltage_mv < config.battery.full_voltage_mv


class TestEventBus:
    def test_publish_delivers(self) -> None:
        bus = EventBus()
        seen: list[str] = []
        bus.subscribe("telemetry", lambda topic, payload: seen.append(payload["x"]))
        bus.publish("telemetry", {"x": "1"})
        assert seen == ["1"]

    def test_unsubscribe_removes_handler(self) -> None:
        bus = EventBus()
        seen: list[int] = []
        unsubscribe = bus.subscribe("t", lambda _t, _p: seen.append(1))
        unsubscribe()
        bus.publish("t", {})
        assert seen == []

    def test_isolated_failure(self) -> None:
        bus = EventBus()
        seen: list[str] = []
        bus.subscribe("t", lambda _t, _p: (_ for _ in ()).throw(RuntimeError("boom")))
        bus.subscribe("t", lambda _t, _p: seen.append("ok"))
        bus.publish("t", {})  # must not raise
        assert seen == ["ok"]
