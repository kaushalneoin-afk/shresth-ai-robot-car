"""Managed module base class for SHRESTH AI CORE.

Every module (Voice, Vision, Drive, Motor, Navigation, AI, STT, TTS, Camera,
Audio, Sensor, Safety, Diagnostics) wraps its existing implementation and is
managed by the central supervisor. The supervisor owns the lifecycle; modules
never start, restart, or interfere with each other independently.
"""

from __future__ import annotations

import logging
import threading
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

from app.core.event_bus import EventBus
from app.core.module_lifecycle import (
    ModuleState,
    is_valid_transition,
)
from app.core.readiness import (
    DependencyType,
    ModuleDependency,
    ModuleReadiness,
    ModuleReadinessInfo,
)

logger = logging.getLogger("shresth.core.module")


@dataclass
class ModuleInfo:
    """Static metadata about a managed module."""

    name: str                    # e.g. "voice", "vision", "drive"
    display_name: str            # Human-readable name for the UI
    description: str
    category: str                # "perception" | "motion" | "cognition" | "hardware" | "system"
    dependencies: list[str] = field(default_factory=list)  # Module names this depends on
    dependency_types: dict[str, DependencyType] = field(default_factory=dict)  # Per-dep type
    hardware_resources: list[str] = field(default_factory=list)  # e.g. ["camera", "mic", "esp32"]
    cpu_percent: float | None = None
    memory_mb: float | None = None
    last_restart: float | None = None
    restart_count: int = 0
    error_message: str | None = None
    error_count: int = 0
    initialized_at: float | None = None
    startup_timeout_s: float = 30.0  # Max time for startup to complete


@dataclass
class ModuleHealth:
    """Runtime health snapshot for a module."""

    state: ModuleState = ModuleState.STOPPED
    healthy: bool = False
    message: str = ""
    last_check: float = 0.0
    cpu_percent: float | None = None
    memory_mb: float | None = None
    uptime_s: float | None = None


class ManagedModule(ABC):
    """Base class for every module managed by SHRESTH AI CORE.

    Subclasses implement the module-specific logic (start, stop, health_check,
    etc.). The supervisor calls these methods and owns the state transitions.

    Key rules:
    - A module never starts itself; the supervisor calls `start()`.
    - A module never stops itself; the supervisor calls `stop()`.
    - State transitions go through `set_state()` which validates them.
    - Errors are recorded via `record_error()` which transitions to FAILED.
    - Resource cleanup must happen in `stop()` or `cleanup()`.
    """

    def __init__(
        self,
        info: ModuleInfo,
        bus: EventBus | None = None,
    ) -> None:
        self.info = info
        self.bus = bus
        self._state = ModuleState.STOPPED
        self._lock = threading.RLock()
        self._health = ModuleHealth(state=ModuleState.STOPPED)
        self._readiness = ModuleReadinessInfo()
        self._started_at: float | None = None
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        # Build dependency map with types
        self._deps: dict[str, DependencyType] = {}
        for dep_name in info.dependencies:
            self._deps[dep_name] = info.dependency_types.get(
                dep_name, DependencyType.REQUIRED
            )

    # -- state management -------------------------------------------------- #

    @property
    def state(self) -> ModuleState:
        with self._lock:
            return self._state

    def set_state(self, new_state: ModuleState, reason: str = "") -> None:
        """Transition to a new state with validation and logging."""
        with self._lock:
            if not is_valid_transition(self._state, new_state):
                logger.error(
                    "module %s: invalid state transition %s -> %s (%s)",
                    self.info.name, self._state.value, new_state.value, reason,
                )
                raise ValueError(
                    f"invalid transition {self._state.value} -> {new_state.value}"
                )
            old = self._state
            self._state = new_state
            self._health.state = new_state
            self._health.last_check = time.monotonic()
            if new_state == ModuleState.RUNNING:
                self._health.healthy = True
                self._started_at = time.monotonic()
            elif new_state == ModuleState.STOPPED:
                self._health.healthy = False
                self._started_at = None
            elif new_state == ModuleState.FAILED:
                self._health.healthy = False
            elif new_state == ModuleState.STOPPING:
                self._health.healthy = False
            logger.info(
                "module %s: %s -> %s (%s)",
                self.info.name, old.value, new_state.value, reason,
            )
            self._publish_state()

    def _publish_state(self) -> None:
        """Publish state change to the event bus."""
        if self.bus is None:
            return
        try:
            self.bus.publish(
                "module.state.changed",
                {
                    "module": self.info.name,
                    "state": self._state.value,
                    "timestamp": time.monotonic(),
                    "reason": "",
                },
            )
        except Exception:  # noqa: BLE001
            logger.exception("module %s: failed to publish state", self.info.name)

    # -- health ------------------------------------------------------------ #

    @property
    def health(self) -> ModuleHealth:
        with self._lock:
            h = ModuleHealth(
                state=self._state,
                healthy=self._health.healthy,
                message=self._health.message,
                last_check=self._health.last_check,
                cpu_percent=self._health.cpu_percent,
                memory_mb=self._health.memory_mb,
                uptime_s=(
                    time.monotonic() - self._started_at
                    if self._started_at is not None
                    else None
                ),
            )
            return h

    @property
    def readiness(self) -> ModuleReadinessInfo:
        """Get the module's readiness information."""
        with self._lock:
            return self._readiness

    def update_readiness(
        self,
        state: ModuleReadiness,
        reason: str = "",
        dependency_states: dict[str, ModuleReadiness] | None = None,
    ) -> None:
        """Update module readiness state and reason."""
        with self._lock:
            old_state = self._readiness.state
            self._readiness.state = state
            self._readiness.reason = reason
            self._readiness.last_check = time.monotonic()
            self._readiness.transition_count += 1

            if dependency_states is not None:
                for dep_name, dep_state in dependency_states.items():
                    if dep_name in self._readiness.dependencies:
                        self._readiness.dependencies[dep_name].satisfied = (
                            dep_state == ModuleReadiness.READY
                        )
                        dep = self._readiness.dependencies[dep_name]
                        if dep.satisfied:
                            dep.satisfied_since = time.monotonic()

            if state == ModuleReadiness.READY:
                self._readiness.last_ready_at = time.monotonic()
            elif state in (ModuleReadiness.FAILED, ModuleReadiness.UNAVAILABLE):
                self._readiness.last_unready_at = time.monotonic()

            if old_state != state:
                logger.info(
                    "module %s: readiness %s -> %s (%s)",
                    self.info.name, old_state.value, state.value, reason,
                )
                self._publish_readiness()

    def _publish_readiness(self) -> None:
        """Publish readiness change to the event bus."""
        if self.bus is None:
            return
        try:
            self.bus.publish(
                "module.readiness.changed",
                {
                    "module": self.info.name,
                    "readiness": self._readiness.state.value,
                    "reason": self._readiness.reason,
                    "timestamp": time.monotonic(),
                },
            )
        except Exception:  # noqa: BLE001
            logger.exception("module %s: failed to publish readiness", self.info.name)

    def update_dependency_state(self, dep_name: str, satisfied: bool) -> None:
        """Update the satisfied state of a dependency."""
        with self._lock:
            if dep_name in self._readiness.dependencies:
                self._readiness.dependencies[dep_name].satisfied = satisfied
                if satisfied:
                    self._readiness.dependencies[dep_name].satisfied_since = time.monotonic()
                self._evaluate_readiness()

    def _evaluate_readiness(self) -> None:
        """Re-evaluate readiness based on dependency states and lifecycle state."""
        with self._lock:
            # If lifecycle is not running, readiness cannot be READY
            if self._state not in (ModuleState.RUNNING, ModuleState.DEGRADED):
                if self._readiness.state != ModuleReadiness.UNKNOWN:
                    self._readiness.state = ModuleReadiness.UNKNOWN
                    self._readiness.reason = f"lifecycle is {self._state.value}"
                return

            # Check required dependencies
            all_required_satisfied = True

            for dep_name, dep_type in self._deps.items():
                dep_info = self._readiness.dependencies.get(dep_name)
                if dep_info is None:
                    # Dependency not tracked yet
                    dep_info = ModuleDependency(target=dep_name, dep_type=dep_type)
                    self._readiness.dependencies[dep_name] = dep_info

                if dep_type == DependencyType.REQUIRED and not dep_info.satisfied:
                    all_required_satisfied = False

            # Determine readiness
            if not all_required_satisfied:
                unsatisfied = [
                    name for name, dep_type in self._deps.items()
                    if dep_type == DependencyType.REQUIRED
                    and not self._readiness.dependencies.get(name, ModuleDependency(name)).satisfied
                ]
                self._readiness.state = ModuleReadiness.PENDING
                self._readiness.reason = f"waiting for dependencies: {', '.join(unsatisfied)}"
            elif self._state == ModuleState.DEGRADED:
                self._readiness.state = ModuleReadiness.DEGRADED
                self._readiness.reason = "running in degraded mode"
            elif all_required_satisfied:
                self._readiness.state = ModuleReadiness.READY
                self._readiness.reason = "all dependencies satisfied"
                self._readiness.last_ready_at = time.monotonic()

    def get_dependency_state(self, dep_name: str) -> ModuleDependency | None:
        """Get the dependency state for a named dependency."""
        with self._lock:
            return self._readiness.dependencies.get(dep_name)

    def set_dependency_state(self, dep_name: str, satisfied: bool) -> None:
        """Public method to update a dependency's satisfied state."""
        self.update_dependency_state(dep_name, satisfied)

    def update_dependency_state_all(self, dep_states: dict[str, ModuleReadiness]) -> None:
        """Update multiple dependency states at once and re-evaluate readiness."""
        with self._lock:
            for dep_name, dep_state in dep_states.items():
                if dep_name not in self._readiness.dependencies:
                    # Register the dependency if not already tracked
                    dep_type = self._deps.get(dep_name, DependencyType.REQUIRED)
                    self._readiness.dependencies[dep_name] = ModuleDependency(
                        target=dep_name, dep_type=dep_type
                    )
                self._readiness.dependencies[dep_name].satisfied = (
                    dep_state == ModuleReadiness.READY
                )
                if self._readiness.dependencies[dep_name].satisfied:
                    self._readiness.dependencies[dep_name].satisfied_since = time.monotonic()
            self._evaluate_readiness()

    def set_health(
        self,
        healthy: bool,
        message: str = "",
        cpu_percent: float | None = None,
        memory_mb: float | None = None,
    ) -> None:
        """Update module health metrics."""
        with self._lock:
            self._health.healthy = healthy
            self._health.message = message
            self._health.cpu_percent = cpu_percent
            self._health.memory_mb = memory_mb
            self._health.last_check = time.monotonic()

    # -- error handling ---------------------------------------------------- #

    def record_error(self, message: str, exception: Exception | None = None) -> None:
        """Record an error and transition to FAILED if appropriate."""
        with self._lock:
            self.info.error_message = message
            self.info.error_count += 1
            logger.error("module %s: error: %s", self.info.name, message)
            if exception is not None:
                logger.exception("module %s: exception detail", self.info.name)
            self._publish_error(message)

    def _publish_error(self, message: str) -> None:
        if self.bus is None:
            return
        try:
            self.bus.publish(
                "module.error",
                {
                    "module": self.info.name,
                    "error": message,
                    "timestamp": time.monotonic(),
                },
            )
        except Exception:  # noqa: BLE001
            pass

    # -- lifecycle API (called by supervisor) ------------------------------ #

    @abstractmethod
    def do_start(self) -> None:
        """Module-specific start logic. Called when transitioning STOPPED -> INITIALIZING."""
        raise NotImplementedError

    @abstractmethod
    def do_stop(self) -> None:
        """Module-specific stop logic. Called when transitioning RUNNING/DEGRADED -> STOPPING."""
        raise NotImplementedError

    @abstractmethod
    def do_health_check(self) -> bool:
        """Return True if the module is healthy, False otherwise."""
        raise NotImplementedError

    def do_cleanup(self) -> None:  # noqa: B027 - optional hook, not abstract
        """Optional cleanup after stop. Default no-op."""

    def do_pause(self) -> None:  # noqa: B027 - optional hook, not abstract
        """Optional pause logic. Default no-op."""

    def do_resume(self) -> None:  # noqa: B027 - optional hook, not abstract
        """Optional resume logic. Default no-op."""

    # -- supervisor-facing operations -------------------------------------- #

    def start(self) -> None:
        """Start the module: STOPPED -> INITIALIZING -> RUNNING/DEGRADED/FAILED."""
        with self._lock:
            if not self.state.can_start:
                raise ValueError(
                    f"module {self.info.name}: cannot start from {self.state.value}"
                )
            self.set_state(ModuleState.INITIALIZING, "start requested")
        try:
            self.do_start()
            # Subclass sets final state via set_state
        except Exception as exc:  # noqa: BLE001
            self.record_error(f"start failed: {exc}", exc)
            self.set_state(ModuleState.FAILED, f"start failed: {exc}")
            raise

    def stop(self) -> None:
        """Stop the module: RUNNING/DEGRADED/INITIALIZING -> STOPPING -> STOPPED."""
        with self._lock:
            if not self.state.can_stop:
                raise ValueError(
                    f"module {self.info.name}: cannot stop from {self.state.value}"
                )
            self.set_state(ModuleState.STOPPING, "stop requested")
        try:
            self.do_stop()
            self.do_cleanup()
            self.set_state(ModuleState.STOPPED, "stopped")
        except Exception as exc:  # noqa: BLE001
            self.record_error(f"stop failed: {exc}", exc)
            self.set_state(ModuleState.FAILED, f"stop failed: {exc}")
            raise

    def health_check(self) -> bool:
        """Run module health check. Returns True if healthy."""
        try:
            healthy = self.do_health_check()
            self.set_health(healthy, "ok" if healthy else "unhealthy")
            return healthy
        except Exception as exc:  # noqa: BLE001
            self.record_error(f"health check failed: {exc}", exc)
            self.set_health(False, str(exc))
            return False

    def restart(self) -> None:
        """Restart the module: stop then start."""
        self.stop()
        self.start()

    # -- info -------------------------------------------------------------- #

    def to_dict(self) -> dict[str, Any]:
        """Serialize module info for the System Control Center UI."""
        with self._lock:
            return {
                "name": self.info.name,
                "display_name": self.info.display_name,
                "description": self.info.description,
                "category": self.info.category,
                "state": self.state.value,
                "healthy": self._health.healthy,
                "message": self._health.message,
                "last_check": self._health.last_check,
                "cpu_percent": self._health.cpu_percent,
                "memory_mb": self._health.memory_mb,
                "uptime_s": (
                    time.monotonic() - self._started_at
                    if self._started_at is not None
                    else None
                ),
                "dependencies": self.info.dependencies,
                "hardware_resources": self.info.hardware_resources,
                "last_restart": self.info.last_restart,
                "restart_count": self.info.restart_count,
                "error_message": self.info.error_message,
                "error_count": self.info.error_count,
                "initialized_at": self.info.initialized_at,
                "readiness": {
                    "state": self._readiness.state.value,
                    "reason": self._readiness.reason,
                    "dependencies": {
                        name: {
                            "satisfied": dep.satisfied,
                            "dep_type": dep.dep_type.value,
                            "satisfied_since": dep.satisfied_since,
                        }
                        for name, dep in self._readiness.dependencies.items()
                    },
                },
            }

    def __repr__(self) -> str:
        return f"ManagedModule({self.info.name}, state={self.state.value})"


__all__ = [
    "ManagedModule",
    "ModuleDependency",
    "ModuleHealth",
    "ModuleInfo",
    "ModuleReadiness",
    "ModuleReadinessInfo",
    "ModuleState",
]
