"""Tests for mission planner, mission memory, and obstacle avoidance."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.ai.intent import UserIntent
from app.config.models import NavigationConfig, RoutePoint, UltrasonicConfig
from app.hardware.base import DistanceSample, UltrasonicScan
from app.missions.memory import MissionMemory
from app.missions.planner import (
    MAX_LAPS,
    MissionPlanner,
    UnsupportedMissionError,
)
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

    def test_search_without_goal_stays_grid_search(self) -> None:
        # A goal-less search is unchanged in intent: grid-search strategy and
        # no params carried through.
        plan = MissionPlanner().plan(UserIntent(action="search", text="search"))
        assert plan.mission == "search"
        assert plan.strategy == "grid-search"
        assert plan.params == {}

    def test_search_goal_word_reaches_the_plan(self) -> None:
        # The thing asked for travels the deterministic intent -> planner path
        # and is shown in the plan summary; only then does the strategy change.
        intent = UserIntent(action="search", text="find the bottle",
                            params={"goal_word": "bottle"})
        plan = MissionPlanner().plan(intent)
        assert plan.params == {"goal_word": "bottle"}
        assert plan.strategy == "object-search"
        assert plan.summary()["params"] == {"goal_word": "bottle"}

    def test_search_goal_does_not_add_waypoints(self) -> None:
        # Waypoint coords are SIMULATED placeholders and must stay untouched: a
        # goal-bearing search still carries no route.
        intent = UserIntent(action="search", params={"goal_word": "chair"})
        plan = MissionPlanner().plan(intent)
        assert plan.waypoints == []


class TestConfiguredPatrolRoute:
    """`navigation.patrol_route` is the only map a patrol is allowed to drive.

    Without it the plan keeps the planner's built-in placeholder coordinates,
    labelled simulated, and the runtime refuses to arm them (AGENTS.md rule 2).
    With it, the metres somebody measured on the floor are used verbatim,
    repeated for the laps asked for.
    """

    def _nav(self, **overrides) -> NavigationConfig:
        points = [
            RoutePoint(label="corner-a", x_m=0.6, y_m=0.0),
            RoutePoint(label="corner-b", x_m=0.6, y_m=0.5),
        ]
        return NavigationConfig(patrol_route=points, **overrides)

    def test_a_configured_route_replaces_the_placeholders(self) -> None:
        plan = MissionPlanner(self._nav()).plan(
            UserIntent(action="patrol", text="start patrol"))
        assert plan.route_source == "configured"
        assert [(w.label, w.x_m, w.y_m, w.source) for w in plan.route] == [
            ("corner-a", 0.6, 0.0, "configured"),
            ("corner-b", 0.6, 0.5, "configured"),
        ]
        # The plan's own waypoint list is what status and records quote, so it
        # names the places the robot will really drive.
        assert plan.waypoints == ["corner-a", "corner-b"]
        assert plan.summary()["route"] == ["corner-a", "corner-b"]

    def test_laps_repeat_the_route_and_are_named_per_pass(self) -> None:
        plan = MissionPlanner(self._nav()).plan(
            UserIntent(action="patrol", params={"laps": 2}))
        assert [w.label for w in plan.route] == [
            "corner-a", "corner-b", "corner-a#2", "corner-b#2"]

    def test_an_absurd_lap_count_is_clamped_not_honoured(self) -> None:
        # The same window the agent tool already applies: "patrol 900 laps" must
        # not queue a day of unattended driving.
        planner = MissionPlanner(self._nav())
        assert len(planner.plan(UserIntent(action="patrol",
                                           params={"laps": 900})).route) == 2 * MAX_LAPS
        assert len(planner.plan(UserIntent(
            action="patrol", params={"laps": "not a number"})).route) == 2

    def test_the_configured_default_applies_when_nothing_is_spoken(self) -> None:
        plan = MissionPlanner(self._nav(laps=3)).plan(UserIntent(action="patrol"))
        assert len(plan.route) == 6

    def test_no_configured_route_keeps_the_simulated_labels_and_says_so(self) -> None:
        plan = MissionPlanner(NavigationConfig()).plan(UserIntent(action="patrol"))
        assert [w.label for w in plan.route] == ["w1", "w2", "w3"]
        assert plan.route_source.startswith("SIMULATED")
        assert all(w.source != "configured" for w in plan.route)

    def test_a_mission_that_reacts_instead_of_driving_gets_no_route(self) -> None:
        # `search` and `follow-me` are not given the patrol map: they look for
        # what the eye reports rather than heading anywhere.
        planner = MissionPlanner(self._nav())
        assert planner.plan(UserIntent(action="search")).route == []
        assert planner.plan(UserIntent(action="follow-me")).route == []

    def test_a_labelless_point_still_gets_a_name(self) -> None:
        nav = NavigationConfig(patrol_route=[RoutePoint(x_m=1.0, y_m=0.0)])
        plan = MissionPlanner(nav).plan(UserIntent(action="patrol"))
        assert [w.label for w in plan.route] == ["p1"]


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
