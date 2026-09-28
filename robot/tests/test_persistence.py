"""Tests for persistent robot state store (atomic JSON, tolerant load)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.core.persistence import EstopRecord, RobotStateStore


class TestRobotStateStore:
    def test_missing_file_loads_defaults(self, tmp_path: Path) -> None:
        store = RobotStateStore(tmp_path / "robot_state.json")
        assert store.value.boot_count == 0
        assert store.value.last_estop is None

    def test_roundtrip(self, tmp_path: Path) -> None:
        path = tmp_path / "robot_state.json"
        store = RobotStateStore(path)
        store.record_boot("dev")
        store.record_shutdown(clean=True, reason="test end")
        store.record_estop("watchdog", "heartbeat lost")

        reloaded = RobotStateStore(path)
        assert reloaded.value.boot_count == 1
        assert reloaded.value.last_boot_mode == "dev"
        assert reloaded.value.last_shutdown_clean is True
        assert reloaded.value.last_estop is not None
        assert reloaded.value.last_estop.source == "watchdog"
        assert reloaded.value.last_estop.reason == "heartbeat lost"

    def test_boot_count_increments(self, tmp_path: Path) -> None:
        path = tmp_path / "robot_state.json"
        store = RobotStateStore(path)
        store.record_boot("dev")
        store.record_boot("simulation")
        assert store.value.boot_count == 2
        assert store.value.last_boot_mode == "simulation"

    def test_estop_and_error_records(self, tmp_path: Path) -> None:
        store = RobotStateStore(tmp_path / "robot_state.json")
        store.record_estop("battery", "critical")
        store.record_error("tick failure: boom")
        assert store.value.last_estop.reason == "critical"
        assert store.value.last_error == "tick failure: boom"

    def test_corrupt_file_raises(self, tmp_path: Path) -> None:
        path = tmp_path / "robot_state.json"
        path.write_text("{ not json !", encoding="utf-8")
        with pytest.raises(ValueError, match="corrupt robot state"):
            RobotStateStore(path)

    def test_estimate_record_defaults(self) -> None:
        record = EstopRecord(source="s", reason="r")
        assert record.at > 0

    def test_save_creates_valid_json_file(self, tmp_path: Path) -> None:
        path = tmp_path / "robot_state.json"
        store = RobotStateStore(path)
        store.record_boot("dev")
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["boot_count"] == 1
        assert data["version"] == 1
