"""Tests for mission planner, mission memory, and obstacle avoidance."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.ai.intent import UserIntent
from app.config.models import UltrasonicConfig
from app.hardware.base import DistanceSample, UltrasonicScan
from app.missions.memory import MissionMemory
from app.missions.planner import MissionPlanner, UnsupportedMissionError
from app.navigation.obstacles import choose_avoid_action


def _scan(distances: dict[str, float | None]) -> UltrasonicScan:
    angles = {
        "front_left": -45.0,
        "front_center": 0.0,
        "front_right": 45.0,
        "rear": 180.0,
    }
    return UltrasonicScan(
        samples={
            label: DistanceSample(
                label=label,
                angle_deg=angles[label],
                distance_cm=value,
                simulated=True,
            )
            for label, value in distances.items()
        }
    )


class TestMissionPlanner:
    def test_supported_mission(self) -> None:
        plan = MissionPlanner().plan(UserIntent(action="patrol", text="patrol the yard"))
        assert plan.mission == "patrol"
        assert plan.strategy == "waypoint-loop"
        assert plan.waypoints

    def test_unsupported_mission_raises(self) -> None:
        with pytest.raises(UnsupportedMissionError):
            MissionPlanner().plan(UserIntent(action="dance"))


class TestMissionMemory:
    def test_record_save_reload(self, tmp_path: Path) -> None:
        path = tmp_path / "missions.json"
        memory = MissionMemory(path)
        memory.record("m-1", "patrol", {"room": "lab"})
        memory.mark("m-1", status="ok")

        reloaded = MissionMemory(path)
        assert reloaded.get("m-1") is not None
        assert reloaded.get("m-1").status == "ok"
        assert reloaded.get("m-1").detail == {"room": "lab"}

    def test_record_retry_increments(self, tmp_path: Path) -> None:
        memory = MissionMemory(tmp_path / "m.json")
        memory.record("m-2", "search")
        assert memory.record_retry("m-2") == 1
        assert memory.record_retry("m-2") == 2
        assert memory.get("m-2").status == "retried"

    def test_corrupt_file_raises(self, tmp_path: Path) -> None:
        path = tmp_path / "m.json"
        path.write_text("{not json", encoding="utf-8")
        with pytest.raises(ValueError, match="corrupt"):
            MissionMemory(path)

    def test_atomic_write(self, tmp_path: Path) -> None:
        path = tmp_path / "m.json"
        memory = MissionMemory(path)
        memory.record("m-3", "patrol")
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["missions"][0]["mission_id"] == "m-3"


class TestObstacleAvoidance:
    def test_forward_when_clear(self) -> None:
        scan = _scan({"front_left": 120.0, "front_center": 80.0, "front_right": 90.0})
        action = choose_avoid_action(scan, UltrasonicConfig())
        assert action.linear_mps > 0
        assert action.angular_rps == 0.0

    def test_turns_when_front_blocked(self) -> None:
        scan = _scan({"front_left": 40.0, "front_center": 12.0, "front_right": 60.0})
        action = choose_avoid_action(scan, UltrasonicConfig())
        assert action.linear_mps == 0.0
        assert action.angular_rps != 0.0  # must turn, not drive

    def test_unknown_front_is_treated_as_blocked(self) -> None:
        scan = _scan({"front_center": None, "front_left": 20.0, "front_right": 20.0})
        action = choose_avoid_action(scan, UltrasonicConfig())
        assert action.linear_mps == 0.0
