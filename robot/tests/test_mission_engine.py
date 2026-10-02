"""Tests for complete autonomous mission framework."""
from __future__ import annotations

from pathlib import Path

from app.missions.engine import (
    MissionDefinition,
    MissionEngine,
    MissionState,
    MissionType,
    MissionVerifier,
)
from app.missions.memory import MissionMemory
from app.missions.planner import MissionPlan


class TestMissionDefinition:
    def test_create_mission(self):
        eng = MissionEngine()
        m = eng.create_mission(
            name="patrol_area",
            mission_type=MissionType.PATROL,
            params={"speed": 0.5},
            waypoints=["w1", "w2"],
        )
        assert m.name == "patrol_area"
        assert m.mission_type == MissionType.PATROL
        assert m.params["speed"] == 0.5
        assert m.waypoints == ["w1", "w2"]


class TestMissionQueue:
    def test_enqueue_and_get_queue(self):
        eng = MissionEngine()
        m1 = eng.create_mission("m1", MissionType.NAVIGATE)
        m2 = eng.create_mission("m2", MissionType.SEARCH)
        id1 = eng.enqueue(m1)
        id2 = eng.enqueue(m2)
        assert id1 != id2
        q = eng.get_queue()
        assert len(q) == 2

    def test_clear_queue(self):
        eng = MissionEngine()
        eng.enqueue(eng.create_mission("m1", MissionType.PATROL))
        eng.clear_queue()
        assert len(eng.get_queue()) == 0

    def test_queue_full(self):
        eng = MissionEngine(max_queue_size=2)
        eng.enqueue(eng.create_mission("m1", MissionType.PATROL))
        eng.enqueue(eng.create_mission("m2", MissionType.PATROL))
        try:
            eng.enqueue(eng.create_mission("m3", MissionType.PATROL))
            assert False
        except RuntimeError:
            pass


class TestMissionExecution:
    def test_execute_sync_success(self):
        eng = MissionEngine()
        m = eng.create_mission("test", MissionType.PATROL)
        res = eng.execute_sync(m)
        assert res.state == MissionState.SUCCESS
        assert res.verified
        assert res.duration_s is not None

    def test_execute_with_verification(self):
        class PassVerifier(MissionVerifier):
            def verify(self, mission_id: str, context: dict) -> bool:
                return True

        eng = MissionEngine(verifier=PassVerifier())
        res = eng.execute_sync(eng.create_mission("test", MissionType.SEARCH))
        assert res.state == MissionState.SUCCESS

    def test_verification_fails_triggers_retry(self):
        class FailOnceVerifier(MissionVerifier):
            def __init__(self):
                self.calls = 0

            def verify(self, mission_id: str, context: dict) -> bool:
                self.calls += 1
                return self.calls > 1

        eng = MissionEngine(verifier=FailOnceVerifier(), default_timeout_s=10)
        res = eng.execute_sync(eng.create_mission("test", MissionType.SEARCH, max_retries=2))
        assert res.state == MissionState.SUCCESS
        assert res.retries >= 1

    def test_verification_fails_finally_fails(self):
        class AlwaysFailVerifier(MissionVerifier):
            def verify(self, mission_id: str, context: dict) -> bool:
                return False

        eng = MissionEngine(verifier=AlwaysFailVerifier())
        res = eng.execute_sync(eng.create_mission("test", MissionType.SEARCH, max_retries=1))
        assert res.state == MissionState.FAILED

    def test_pause_resume(self):
        eng = MissionEngine()
        m = eng.create_mission("test", MissionType.PATROL)
        # Pause before executing in practice - just test state changes
        eng.pause()
        assert eng.state == MissionState.PAUSED
        eng.resume()
        assert eng.state != MissionState.PAUSED

    def test_cancel(self):
        eng = MissionEngine()
        eng.enqueue(eng.create_mission("m1", MissionType.PATROL))
        eng.cancel()
        assert eng.state == MissionState.CANCELLED


class TestMissionTypes:
    def test_all_mission_types(self):
        eng = MissionEngine()
        types = [
            MissionType.NAVIGATE,
            MissionType.PATROL,
            MissionType.FOLLOW,
            MissionType.SEARCH,
            MissionType.OBJECT_DETECTION,
            MissionType.OBJECT_COUNTING,
            MissionType.SCENE_INSPECTION,
            MissionType.ROW_INSPECTION,
            MissionType.INVENTORY_ANALYSIS,
            MissionType.SECURITY_INSPECTION,
            MissionType.RETURN_HOME,
            MissionType.RETURN_TO_DOCK,
        ]
        for t in types:
            res = eng.execute_sync(eng.create_mission(f"test_{t.value}", t))
            assert res.state == MissionState.SUCCESS


class TestMissionHistoryAndResults:
    def test_mission_history_persists(self):
        eng = MissionEngine()
        res = eng.execute_sync(eng.create_mission("test", MissionType.PATROL))
        hist = eng.get_history()
        assert len(hist) == 1
        assert hist[0].mission_id == res.mission_id

    def test_get_result(self):
        eng = MissionEngine()
        res = eng.execute_sync(eng.create_mission("test", MissionType.SEARCH))
        retrieved = eng.get_result(res.mission_id)
        assert retrieved is not None
        assert retrieved.mission_id == res.mission_id


class TestMissionFlow:
    def test_full_flow_success(self):
        eng = MissionEngine()
        m = eng.create_mission("test_mission", MissionType.NAVIGATE, max_retries=1)
        res = eng.execute_sync(m)
        # MISSION → PLAN → EXECUTE → VERIFY → SUCCESS
        assert res.state == MissionState.SUCCESS
        assert res.verified is True


class TestMissionWithMemory:
    def test_mission_history_persistent_via_memory(self, tmp_path: Path):
        mem = MissionMemory(tmp_path / "missions.json")
        eng = MissionEngine(memory=mem)
        res = eng.execute_sync(eng.create_mission("test", MissionType.PATROL))
        assert mem.get(res.mission_id) is not None


class TestMissionFromPlanner:
    def test_convert_from_planner_plan(self):
        eng = MissionEngine()
        plan = MissionPlan(
            mission="patrol",
            waypoints=["w1", "w2"],
            retries_allowed=2,
        )
        mdef = eng.convert_from_planner_plan(plan, name="patrol_route")
        assert mdef.mission_type == MissionType.PATROL
        assert mdef.waypoints == ["w1", "w2"]
        assert mdef.max_retries == 2
