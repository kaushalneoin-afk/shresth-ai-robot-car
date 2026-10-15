"""Mission engine with queue, execution, pause/resume, cancel, retry, timeout,
failure recovery, history, results, and verification.

Supports all mission types: Navigate, Patrol, Follow, Search, Object detection,
Object counting, Scene inspection, Row inspection, Inventory analysis,
Security inspection, Return home, Return to dock.

Follows pattern: MISSION → PLAN → EXECUTE → VERIFY → SUCCESS
with recovery/retry on verification failure, then SAFE STOP → REPORT FAILURE.
"""
from __future__ import annotations

import enum
import time
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Any

from app.missions.memory import MissionMemory
from app.missions.planner import MissionPlan, MissionPlanner


class MissionState(enum.Enum):
    IDLE = "idle"
    QUEUED = "queued"
    PLANNING = "planning"
    EXECUTING = "executing"
    PAUSED = "paused"
    VERIFYING = "verifying"
    RECOVERING = "recovering"
    RETRYING = "retrying"
    SUCCESS = "success"
    FAILED = "failed"
    CANCELLED = "cancelled"
    TIMED_OUT = "timed_out"


class MissionType(enum.Enum):
    NAVIGATE = "navigate"
    PATROL = "patrol"
    FOLLOW = "follow"
    SEARCH = "search"
    OBJECT_DETECTION = "object_detection"
    OBJECT_COUNTING = "object_counting"
    SCENE_INSPECTION = "scene_inspection"
    ROW_INSPECTION = "row_inspection"
    INVENTORY_ANALYSIS = "inventory_analysis"
    SECURITY_INSPECTION = "security_inspection"
    RETURN_HOME = "return_home"
    RETURN_TO_DOCK = "return_to_dock"


@dataclass
class MissionDefinition:
    """Structured mission definition."""

    name: str
    mission_type: MissionType
    params: dict[str, Any] = field(default_factory=dict)
    waypoints: list[str] = field(default_factory=list)
    timeout_s: float | None = None
    max_retries: int = 2
    verification_required: bool = True
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class MissionResult:
    mission_id: str
    name: str
    state: MissionState
    started_at: float
    ended_at: float | None = None
    duration_s: float | None = None
    retries: int = 0
    error: str | None = None
    result_data: dict[str, Any] = field(default_factory=dict)
    verified: bool = False

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["state"] = self.state.value
        return data


@dataclass
class QueuedMission:
    mission_id: str
    definition: MissionDefinition
    enqueued_at: float = field(default_factory=time.time)


class MissionVerifier:
    """Default mission verifier - can be overridden."""

    def verify(self, mission_id: str, context: dict[str, Any]) -> bool:
        """Return True if verification passes. In simulation, default True."""
        return True


class MissionEngine:
    """Complete autonomous mission framework."""

    def __init__(
        self,
        memory: MissionMemory | None = None,
        planner: MissionPlanner | None = None,
        verifier: MissionVerifier | None = None,
        executor: Callable[[MissionDefinition, dict[str, Any]], dict[str, Any]] | None = None,
        recovery: Callable[[MissionDefinition, str], bool] | None = None,
        max_queue_size: int = 10,
        default_timeout_s: float = 120.0,
    ) -> None:
        self.memory = memory
        self.planner = planner or MissionPlanner()
        self.verifier = verifier or MissionVerifier()
        self._executor = executor
        self._recovery = recovery
        self.max_queue_size = max_queue_size
        self.default_timeout_s = default_timeout_s

        self.state = MissionState.IDLE
        self.current_mission: MissionDefinition | None = None
        self.current_mission_id: str | None = None
        self.queue: list[QueuedMission] = []
        self._history: list[MissionResult] = []
        self._results: dict[str, MissionResult] = {}

        self._started_at: float | None = None
        self._paused_at: float | None = None
        self._pause_elapsed: float = 0.0
        self._retries = 0
        self._max_retries = 2
        self._verification_required = True
        self._should_cancel = False
        self._should_pause = False

    def create_mission(
        self,
        name: str,
        mission_type: MissionType,
        params: dict[str, Any] | None = None,
        waypoints: list[str] | None = None,
        timeout_s: float | None = None,
        max_retries: int = 2,
        verification_required: bool = True,
    ) -> MissionDefinition:
        return MissionDefinition(
            name=name,
            mission_type=mission_type,
            params=params or {},
            waypoints=waypoints or [],
            timeout_s=timeout_s or self.default_timeout_s,
            max_retries=max_retries,
            verification_required=verification_required,
        )

    def enqueue(self, mission: MissionDefinition) -> str:
        if len(self.queue) >= self.max_queue_size:
            raise RuntimeError("Mission queue is full")
        mission_id = str(uuid.uuid4())
        self.queue.append(QueuedMission(mission_id=mission_id, definition=mission))
        if self.memory:
            self.memory.record(mission_id, mission.name, {"type": mission.mission_type.value})
        return mission_id

    def clear_queue(self) -> None:
        self.queue.clear()

    def pause(self) -> None:
        if self.state == MissionState.EXECUTING or self.state == MissionState.IDLE:
            self._should_pause = True
            self.state = MissionState.PAUSED
            self._paused_at = time.time()

    def resume(self) -> None:
        if self.state == MissionState.PAUSED:
            self._should_pause = False
            if self._paused_at:
                self._pause_elapsed += time.time() - self._paused_at
            self._paused_at = None
            self.state = MissionState.EXECUTING

    def cancel(self) -> None:
        self._should_cancel = True
        self.state = MissionState.CANCELLED
        if self.current_mission_id:
            self._complete_current(MissionState.CANCELLED)

    def get_current(self) -> tuple[MissionDefinition | None, MissionState]:
        return self.current_mission, self.state

    def get_queue(self) -> list[QueuedMission]:
        return list(self.queue)

    def get_history(self) -> list[MissionResult]:
        return list(self._history)

    def get_results(self) -> dict[str, MissionResult]:
        return dict(self._results)

    def get_result(self, mission_id: str) -> MissionResult | None:
        return self._results.get(mission_id)

    def _default_executor(
        self, mission: MissionDefinition, context: dict[str, Any]
    ) -> dict[str, Any]:
        if self._executor:
            return self._executor(mission, context)
        # Simulated execution - just return success
        time.sleep(0.001)  # minimal sleep for simulation
        return {"success": True, "simulated": True}

    def _default_recovery(self, mission: MissionDefinition, error: str) -> bool:
        if self._recovery:
            return self._recovery(mission, error)
        return True  # Default recovery attempt allowed

    def _complete_current(
        self,
        final_state: MissionState,
        error: str | None = None,
        result_data: dict[str, Any] | None = None,
    ) -> None:
        if not self.current_mission_id or not self.current_mission:
            return
        ended_at = time.time()
        started_at = self._started_at or ended_at
        duration = ended_at - started_at - self._pause_elapsed if self._started_at else None
        result = MissionResult(
            mission_id=self.current_mission_id,
            name=self.current_mission.name,
            state=final_state,
            started_at=started_at,
            ended_at=ended_at,
            duration_s=duration,
            retries=self._retries,
            error=error,
            result_data=result_data or {},
            verified=(final_state == MissionState.SUCCESS),
        )
        self._results[self.current_mission_id] = result
        self._history.append(result)
        if self.memory:
            self.memory.mark(
                self.current_mission_id,
                status="ok" if final_state == MissionState.SUCCESS else "failed",
                detail={"error": error, "result": result_data},
            )
        self.current_mission = None
        self.current_mission_id = None
        self.state = MissionState.IDLE
        self._started_at = None
        self._pause_elapsed = 0.0
        self._retries = 0

    def _execute_single(self, mission: MissionDefinition, mission_id: str) -> MissionResult:
        self.current_mission = mission
        self.current_mission_id = mission_id
        self._max_retries = mission.max_retries
        self._verification_required = mission.verification_required
        self._started_at = time.time()
        self._pause_elapsed = 0.0
        self._retries = 0
        self._should_cancel = False
        self._should_pause = False

        context = {
            "mission_id": mission_id,
            "mission_type": mission.mission_type.value,
            "params": mission.params,
            "waypoints": mission.waypoints,
        }

        attempt = 0
        total_attempts = self._max_retries + 1  # initial + retries

        while attempt < total_attempts:
            if self._should_cancel:
                self.state = MissionState.CANCELLED
                self._complete_current(MissionState.CANCELLED)
                return self._results[mission_id]

            if self._should_pause:
                # Pause state already set; execution resumes externally
                pass

            # Execute
            self.state = MissionState.EXECUTING
            try:
                exec_result = self._default_executor(mission, context)
            except Exception as e:
                error = str(e)
                # Try recovery
                self.state = MissionState.RECOVERING
                recovered = self._default_recovery(mission, error)
                if not recovered or attempt >= total_attempts - 1:
                    self.state = MissionState.FAILED
                    self._complete_current(MissionState.FAILED, error=error)
                    return self._results[mission_id]
                # Retry
                attempt += 1
                self._retries += 1
                self.state = MissionState.RETRYING
                if self.memory:
                    self.memory.record_retry(mission_id)
                continue

            # Check timeout
            elapsed = time.time() - (self._started_at or time.time()) - self._pause_elapsed
            timeout = mission.timeout_s or self.default_timeout_s
            if elapsed > timeout:
                self.state = MissionState.TIMED_OUT
                self._complete_current(MissionState.TIMED_OUT, error="Mission timed out")
                return self._results[mission_id]

            # Verify if required
            if self._verification_required:
                self.state = MissionState.VERIFYING
                try:
                    verified = self.verifier.verify(mission_id, {**context, **exec_result})
                except Exception as e:
                    verified = False
                    error = str(e)
                if not verified:
                    # Verification failed - recover and retry
                    self.state = MissionState.RECOVERING
                    recovered = self._default_recovery(mission, "Verification failed")
                    if not recovered or attempt >= total_attempts - 1:
                        self.state = MissionState.FAILED
                        self._complete_current(
                            MissionState.FAILED,
                            error="Verification failed after retries",
                            result_data=exec_result,
                        )
                        return self._results[mission_id]
                    attempt += 1
                    self._retries += 1
                    self.state = MissionState.RETRYING
                    if self.memory:
                        self.memory.record_retry(mission_id)
                    continue
                else:
                    # Verified successfully
                    self.state = MissionState.SUCCESS
                    self._complete_current(MissionState.SUCCESS, result_data=exec_result)
                    return self._results[mission_id]
            else:
                # No verification required
                self.state = MissionState.SUCCESS
                self._complete_current(MissionState.SUCCESS, result_data=exec_result)
                return self._results[mission_id]

        # Exhausted attempts
        self.state = MissionState.FAILED
        self._complete_current(MissionState.FAILED, error="Max retries exceeded")
        return self._results[mission_id]

    def execute_all(self) -> list[MissionResult]:
        results: list[MissionResult] = []
        while self.queue:
            if self._should_cancel:
                break
            queued = self.queue.pop(0)
            result = self._execute_single(queued.definition, queued.mission_id)
            results.append(result)
        return results

    def execute_next(self) -> MissionResult | None:
        if not self.queue:
            return None
        if self._should_cancel:
            return None
        queued = self.queue.pop(0)
        return self._execute_single(queued.definition, queued.mission_id)

    def execute_sync(self, mission: MissionDefinition) -> MissionResult:
        mission_id = str(uuid.uuid4())
        if self.memory:
            self.memory.record(mission_id, mission.name, {"type": mission.mission_type.value})
        return self._execute_single(mission, mission_id)

    def convert_from_planner_plan(self, plan: MissionPlan, name: str = "") -> MissionDefinition:
        mission_type = self._map_plan_to_type(plan.mission)
        return MissionDefinition(
            name=name or plan.mission,
            mission_type=mission_type,
            params=plan.params,
            waypoints=plan.waypoints,
            max_retries=plan.retries_allowed,
            verification_required=True,
        )

    def _map_plan_to_type(self, mission_str: str) -> MissionType:
        mapping = {
            "patrol": MissionType.PATROL,
            "security": MissionType.SECURITY_INSPECTION,
            "follow-me": MissionType.FOLLOW,
            "row-inventory": MissionType.ROW_INSPECTION,
            "search": MissionType.SEARCH,
            "return-to-dock": MissionType.RETURN_TO_DOCK,
            "navigate": MissionType.NAVIGATE,
            "follow": MissionType.FOLLOW,
            "object_detection": MissionType.OBJECT_DETECTION,
            "object_counting": MissionType.OBJECT_COUNTING,
            "scene_inspection": MissionType.SCENE_INSPECTION,
            "row_inspection": MissionType.ROW_INSPECTION,
            "inventory_analysis": MissionType.INVENTORY_ANALYSIS,
            "security_inspection": MissionType.SECURITY_INSPECTION,
            "return_home": MissionType.RETURN_HOME,
        }
        return mapping.get(mission_str, MissionType.NAVIGATE)


__all__ = [
    "MissionDefinition",
    "MissionEngine",
    "MissionResult",
    "MissionState",
    "MissionType",
    "MissionVerifier",
    "QueuedMission",
]
