"""SHRESTH AI CORE — Central Supervisor.

The supervisor is the single authority responsible for managing every software
module in the SHRESTH AI robot platform. It owns the lifecycle of all modules,
mediates hardware access through hardware managers, and dispatches events
through the central event bus.

Key design principles:
  - The supervisor creates, starts, stops, and monitors every module.
  - Modules never start themselves, restart themselves, or interfere with each other.
  - Hardware is exclusively owned: camera, mic, speaker, ESP32 serial, motors.
  - All inter-module communication goes through the event bus.
  - Module states are strictly guarded (DISABLED → STOPPED → INITIALIZING → ...).
  - Crash recovery with bounded restart backoff; no infinite restart loops.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from app.core.event_bus import EventBus
from app.core.managed_module import ManagedModule, ModuleHealth, ModuleInfo, ModuleState
from app.core.readiness import (
    DependencyType,
    ModuleReadiness,
    ModuleReadinessInfo,
    SystemReadiness,
    compute_system_readiness,
)
from app.hardware.manager import HardwareManager

logger = logging.getLogger("shresth.core.supervisor")


@dataclass
class ModuleRegistration:
    """Records how a module is managed by the supervisor."""

    module: ManagedModule
    info: ModuleInfo
    auto_start: bool = True          # Start automatically at boot
    restart_on_failure: bool = True  # Attempt restart when module fails
    max_restart_attempts: int = 5    # Bounded restart limit
    restart_backoff_s: float = 2.0   # Base backoff between restarts
    restart_count: int = 0           # Current restart attempts
    last_restart_at: float | None = None
    restart_backoff_until: float = 0.0  # When the next restart is allowed


@dataclass
class SystemReadinessInfo:
    """Overall system readiness information."""

    state: SystemReadiness = SystemReadiness.BOOTING
    reason: str = ""
    critical_modules: set[str] = field(default_factory=set)
    optional_modules: set[str] = field(default_factory=set)
    module_readiness: dict[str, ModuleReadinessInfo] = field(default_factory=dict)
    startup_started_at: float | None = None
    startup_completed_at: float | None = None
    last_evaluated_at: float | None = None


class Supervisor:
    """Central supervisor for SHRESTH AI CORE.

    Manages the complete lifecycle of all robot modules. Created once at boot
    and lives for the lifetime of the process.

    Usage:
        supervisor = Supervisor(bus)
        supervisor.register_module(voice_module)
        supervisor.register_module(vision_module)
        supervisor.start_all()          # Start all auto-start modules
        supervisor.stop_all()           # Stop everything on shutdown
        supervisor.run_health_cycle()   # Called periodically by the main loop
    """

    def __init__(
        self,
        bus: EventBus | None = None,
        hardware_manager: HardwareManager | None = None,
    ) -> None:
        self.bus = bus or EventBus()
        self._lock = threading.RLock()
        self._modules: dict[str, ModuleRegistration] = {}
        self._start_order: list[str] = []  # Dependency-resolved start order
        self._running = False
        self._shutdown_requested = False
        self._health_cycle_s: float = 1.0
        self._last_health_cycle: float = 0.0
        self._started_at: float | None = None

        # System readiness tracking
        self.system_readiness = SystemReadinessInfo()
        self._critical_modules: set[str] = set()
        self._optional_modules: set[str] = set()

        # Hardware manager for exclusive resource ownership
        self.hardware_manager = hardware_manager or HardwareManager()

        # Subscribe to module state changes and errors
        self.bus.subscribe("module.state.changed", self._on_module_state_changed)
        self.bus.subscribe("module.error", self._on_module_error)
        self.bus.subscribe("module.readiness.changed", self._on_module_readiness_changed)

    # -- module registration ---------------------------------------------- #

    def register_module(
        self,
        module: ManagedModule,
        *,
        auto_start: bool = True,
        restart_on_failure: bool = True,
        max_restart_attempts: int = 5,
        restart_backoff_s: float = 2.0,
    ) -> None:
        """Register a module with the supervisor.

        Modules are not started here; use start_module() or start_all().
        """
        with self._lock:
            name = module.info.name
            if name in self._modules:
                raise ValueError(f"module {name} is already registered")
            reg = ModuleRegistration(
                module=module,
                info=module.info,
                auto_start=auto_start,
                restart_on_failure=restart_on_failure,
                max_restart_attempts=max_restart_attempts,
                restart_backoff_s=restart_backoff_s,
            )
            self._modules[name] = reg
            logger.info(
                "supervisor: registered module %s (auto_start=%s, max_restarts=%d)",
                name, auto_start, max_restart_attempts,
            )

    def get_module(self, name: str) -> ManagedModule | None:
        """Get a registered module by name."""
        with self._lock:
            reg = self._modules.get(name)
            return reg.module if reg else None

    def module_state(self, name: str) -> ModuleState | None:
        """Get the current state of a module."""
        with self._lock:
            reg = self._modules.get(name)
            return reg.module.state if reg else None

    def module_health(self, name: str) -> ModuleHealth | None:
        """Get the current health of a module."""
        with self._lock:
            reg = self._modules.get(name)
            return reg.module.health if reg else None

    def all_modules(self) -> dict[str, ModuleInfo]:
        """Return info for all registered modules."""
        with self._lock:
            return {name: reg.info for name, reg in self._modules.items()}

    def module_status_dict(self) -> dict[str, dict[str, Any]]:
        """Return full status dicts for all modules (for the System Control Center UI)."""
        with self._lock:
            return {name: reg.module.to_dict() for name, reg in self._modules.items()}

    # -- dependency resolution ------------------------------------------- #

    def _resolve_start_order(self) -> list[str]:
        """Topological sort of modules by dependencies.

        Returns module names in an order where dependencies come first.
        """
        names = list(self._modules.keys())
        visited: set[str] = set()
        temp: set[str] = set()
        order: list[str] = []

        def visit(name: str) -> None:
            if name in visited:
                return
            if name in temp:
                raise ValueError(
                    f"circular dependency detected involving module {name}"
                )
            temp.add(name)
            reg = self._modules[name]
            for dep in reg.info.dependencies:
                if dep not in self._modules:
                    logger.warning(
                        "supervisor: module %s depends on unknown module %s",
                        name, dep,
                    )
                else:
                    visit(dep)
            temp.discard(name)
            visited.add(name)
            order.append(name)

        for name in names:
            visit(name)

        return order

    # -- module lifecycle operations ------------------------------------- #

    def start_module(self, name: str) -> bool:
        """Start a specific module. Returns True on success.

        Modules are started only after all REQUIRED dependencies are READY.
        OPTIONAL dependencies that are not ready do not block startup but are
        recorded in the module's readiness state.
        """
        now = time.monotonic()
        with self._lock:
            reg = self._modules.get(name)
            if reg is None:
                logger.error("supervisor: unknown module %s", name)
                return False
            if not reg.module.state.can_start:
                logger.warning(
                    "supervisor: module %s cannot start from state %s",
                    name, reg.module.state.value,
                )
                return False

            # Validate required dependencies are READY
            for dep_name in reg.info.dependencies:
                dep_mod = self._modules.get(dep_name)
                if dep_mod is None:
                    logger.error(
                        "supervisor: module %s depends on missing module %s",
                        name, dep_name,
                    )
                    reg.module.record_error(f"missing dependency: {dep_name}")
                    reg.module.update_readiness(
                        ModuleReadiness.UNAVAILABLE,
                        f"missing dependency: {dep_name}",
                    )
                    return False

                dep_type = reg.info.dependency_types.get(
                    dep_name, DependencyType.REQUIRED
                )
                dep_readiness = dep_mod.module.readiness

                if dep_type == DependencyType.REQUIRED:
                    if dep_readiness.state != ModuleReadiness.READY:
                        logger.warning(
                            "supervisor: module %s dependency %s not ready "
                            "(state=%s)",
                            name, dep_name, dep_readiness.state.value,
                        )
                        reg.module.record_error(f"dependency {dep_name} not ready")
                        reg.module.update_readiness(
                            ModuleReadiness.PENDING,
                            f"waiting for dependency: {dep_name}",
                            {
                                dep_name: dep_readiness.state
                            },
                        )
                        return False

            # Mark startup started
            reg.module._readiness.startup_started_at = now
            reg.module._readiness.startup_timed_out = False

            # Allocate hardware resources for this module
            hw_allocated: list[str] = []
            for res_name in reg.info.hardware_resources:
                if not self.hardware_manager.request_resource(
                    res_name, reg.info.name,
                    lease_timeout_s=reg.info.startup_timeout_s,
                    metadata={"module": reg.info.name},
                ):
                    # Allocation failed - release any already-allocated resources
                    for released_res in hw_allocated:
                        self.hardware_manager.release_resource(released_res, name)
                    reg.module.record_error(
                        f"hardware resource {res_name} not available"
                    )
                    reg.module.update_readiness(
                        ModuleReadiness.UNAVAILABLE,
                        f"hardware resource {res_name} not available",
                    )
                    return False
                hw_allocated.append(res_name)

        # Start the module outside the lock to avoid deadlocks
        try:
            reg.module.start()
        except Exception as exc:  # noqa: BLE001
            # Release hardware resources on start failure
            with self._lock:
                for res_name in reg.info.hardware_resources:
                    self.hardware_manager.release_resource(res_name, name)
            reg.module.record_error(f"start rejected: {exc}", exc)
            reg.module.update_readiness(
                ModuleReadiness.FAILED,
                f"start failed: {exc}",
            )
            return False

        # After start, evaluate readiness based on dependency states
        now = time.monotonic()
        with self._lock:
            dep_states = {}
            for dep_name in reg.info.dependencies:
                dep_mod = self._modules.get(dep_name)
                if dep_mod is not None:
                    dep_states[dep_name] = dep_mod.module.readiness.state

            reg.module.update_dependency_state_all(dep_states)
            reg.module._readiness.startup_completed_at = now

            # Update system readiness
            self._evaluate_system_readiness()

            return reg.module.state.is_active

    def stop_module(self, name: str) -> bool:
        """Stop a specific module. Returns True on success."""
        with self._lock:
            reg = self._modules.get(name)
            if reg is None:
                logger.error("supervisor: unknown module %s", name)
                return False
            if not reg.module.state.can_stop:
                logger.warning(
                    "supervisor: module %s cannot stop from state %s",
                    name, reg.module.state.value,
                )
                return False

            # Check if any active module depends on this one
            dependent_names = []
            for other_name, other_reg in self._modules.items():
                if other_name == name:
                    continue
                if name in other_reg.info.dependencies:
                    other_state = other_reg.module.state
                    if other_state.is_active:
                        logger.warning(
                            "supervisor: cannot stop %s; module %s depends on it",
                            name, other_name,
                        )
                        return False
                    dependent_names.append(other_name)

            try:
                reg.module.stop()
            except Exception as exc:  # noqa: BLE001
                reg.module.record_error(f"stop rejected: {exc}", exc)
                return False

            # Release hardware resources held by this module
            for res_name in reg.info.hardware_resources:
                self.hardware_manager.release_resource(res_name, name)

            # Notify dependent modules that this dependency is no longer satisfied
            for dep_name in dependent_names:
                dep_mod = self._modules.get(dep_name)
                if dep_mod is not None:
                    dep_mod.module.update_dependency_state(name, False)

            return reg.module.state == ModuleState.STOPPED

    def restart_module(self, name: str) -> bool:
        """Restart a specific module."""
        with self._lock:
            reg = self._modules.get(name)
            if reg is None:
                return False
            try:
                reg.module.restart()
                reg.restart_count += 1
                reg.last_restart_at = time.monotonic()
                reg.info.last_restart = reg.last_restart_at
                reg.info.restart_count = reg.restart_count
                return True
            except Exception as exc:  # noqa: BLE001
                reg.module.record_error(f"restart failed: {exc}", exc)
                return False

    def enable_module(self, name: str) -> bool:
        """Enable a disabled module (DISABLED → STOPPED)."""
        with self._lock:
            reg = self._modules.get(name)
            if reg is None:
                return False
            if reg.module.state != ModuleState.DISABLED:
                return True  # Already enabled
            try:
                reg.module.set_state(ModuleState.STOPPED, "enabled by supervisor")
                return True
            except Exception as exc:  # noqa: BLE001
                reg.module.record_error(f"enable failed: {exc}", exc)
                return False

    def disable_module(self, name: str) -> bool:
        """Disable a module (stops it first, then DISABLED)."""
        with self._lock:
            reg = self._modules.get(name)
            if reg is None:
                return False
            if reg.module.state.is_active:
                if not self.stop_module(name):
                    return False
            try:
                reg.module.set_state(ModuleState.DISABLED, "disabled by supervisor")
                return True
            except Exception as exc:  # noqa: BLE001
                reg.module.record_error(f"disable failed: {exc}", exc)
                return False

    def start_all(self) -> None:
        """Start all auto-start modules in dependency order."""
        with self._lock:
            self._running = True
            self._started_at = time.monotonic()
        order = self._resolve_start_order()
        for name in order:
            if not self._running:
                break
            reg = self._modules[name]
            if reg.auto_start:
                logger.info("supervisor: starting module %s", name)
                self.start_module(name)

    def stop_all(self) -> None:
        """Stop all modules in reverse dependency order."""
        with self._lock:
            self._running = False
            self._shutdown_requested = True
        order = list(reversed(self._resolve_start_order()))
        for name in order:
            reg = self._modules[name]
            if reg.module.state.can_stop:
                logger.info("supervisor: stopping module %s", name)
                self.stop_module(name)

    def mark_critical(self, name: str) -> bool:
        """Mark a module as critical (required for system operation)."""
        with self._lock:
            reg = self._modules.get(name)
            if reg is None:
                return False
            self._critical_modules.add(name)
            self._optional_modules.discard(name)
            self._evaluate_system_readiness()
            return True

    def mark_optional(self, name: str) -> bool:
        """Mark a module as optional (not required for core operation)."""
        with self._lock:
            reg = self._modules.get(name)
            if reg is None:
                return False
            self._optional_modules.add(name)
            self._critical_modules.discard(name)
            self._evaluate_system_readiness()
            return True

    def _evaluate_system_readiness(self) -> None:
        """Evaluate overall system readiness from module readiness states."""
        module_readiness = {}
        for name, reg in self._modules.items():
            module_readiness[name] = reg.module.readiness

        self.system_readiness.state = compute_system_readiness(
            module_readiness, self._critical_modules, self._optional_modules
        )
        self.system_readiness.last_evaluated_at = time.monotonic()

        # Build reason string
        if self.system_readiness.state == SystemReadiness.FAILED:
            failed = [
                name for name in self._critical_modules
                if self._modules.get(name, None) and
                self._modules[name].module.readiness.state == ModuleReadiness.FAILED
            ]
            self.system_readiness.reason = f"critical modules failed: {', '.join(failed)}"
        elif self.system_readiness.state == SystemReadiness.DEGRADED:
            unavailable = [
                name for name in self._critical_modules
                if self._modules.get(name, None) and
                self._modules[name].module.readiness.state
                in (ModuleReadiness.UNAVAILABLE, ModuleReadiness.PENDING)
            ]
            self.system_readiness.reason = (
                f"critical modules unavailable: {', '.join(unavailable)}"
                if unavailable else "system degraded"
            )
        elif self.system_readiness.state == SystemReadiness.FULL_READY:
            self.system_readiness.reason = "all modules ready"
        elif self.system_readiness.state == SystemReadiness.PARTIAL_READY:
            self.system_readiness.reason = "core ready, some optional modules unavailable"
        elif self.system_readiness.state == SystemReadiness.CORE_READY:
            self.system_readiness.reason = "core modules ready, optional modules pending"
        else:
            self.system_readiness.reason = "booting"

        self.system_readiness.module_readiness = {
            name: reg.module.readiness for name, reg in self._modules.items()
        }

    def get_system_readiness(self) -> SystemReadinessInfo:
        """Get the current system readiness information."""
        with self._lock:
            return self.system_readiness

    def is_system_ready(self) -> bool:
        """Return True if the system is in an operational state."""
        return self.system_readiness.state.is_operational()

    def is_critical(self) -> bool:
        """Return True if the system is in a critical fault state."""
        return self.system_readiness.state.is_critical()

    # -- health cycle ------------------------------------------------------ #

    def run_health_cycle(self, now: float | None = None) -> None:
        """Run health checks and failure recovery. Call periodically from main loop."""
        now = now if now is not None else time.monotonic()
        with self._lock:
            if not self._running:
                return
            if now - self._last_health_cycle < self._health_cycle_s:
                return
            self._last_health_cycle = now

        # Check each module's health
        for _name, reg in list(self._modules.items()):
            if not self._running:
                break
            module = reg.module
            state = module.state

            # Skip disabled modules
            if state == ModuleState.DISABLED:
                continue

            # Run health check on active modules
            if state in (ModuleState.RUNNING, ModuleState.DEGRADED):
                try:
                    healthy = module.health_check()
                    if not healthy and state == ModuleState.RUNNING:
                        module.set_state(ModuleState.DEGRADED, "health check failed")
                except Exception as exc:  # noqa: BLE001
                    module.record_error(f"health check exception: {exc}", exc)
                    module.set_state(ModuleState.FAILED, f"health check exception: {exc}")

            # Handle FAILED modules with bounded restart
            if state == ModuleState.FAILED and reg.restart_on_failure:
                self._attempt_restart(reg, now)

    def _attempt_restart(self, reg: ModuleRegistration, now: float) -> None:
        """Attempt to restart a failed module with bounded backoff."""
        if now < reg.restart_backoff_until:
            return  # Still in backoff window
        if reg.restart_count >= reg.max_restart_attempts:
            logger.error(
                "supervisor: module %s exceeded max restart attempts (%d)",
                reg.info.name, reg.max_restart_attempts,
            )
            return
        # Compute exponential backoff
        backoff = reg.restart_backoff_s * (2 ** reg.restart_count)
        reg.restart_backoff_until = now + backoff
        reg.restart_count += 1
        reg.info.restart_count = reg.restart_count
        reg.info.last_restart = now
        logger.warning(
            "supervisor: restarting module %s (attempt %d/%d, backoff %.1fs)",
            reg.info.name, reg.restart_count, reg.max_restart_attempts, backoff,
        )
        try:
            reg.module.set_state(ModuleState.STOPPED, "preparing restart")
            reg.module.start()
            if reg.module.state.is_active:
                reg.restart_backoff_until = 0.0  # Reset backoff on success
                logger.info(
                    "supervisor: module %s restarted successfully", reg.info.name
                )
        except Exception as exc:  # noqa: BLE001
            reg.module.record_error(f"restart failed: {exc}", exc)

    # -- event handlers ---------------------------------------------------- #

    def _on_module_state_changed(self, topic: str, payload: dict[str, Any]) -> None:
        """React to module state changes."""
        module_name = payload.get("module")
        new_state = payload.get("state")
        if module_name is None or new_state is None:
            return
        # Log state transitions for diagnostics
        logger.debug(
            "supervisor: module %s transitioned to %s", module_name, new_state
        )

    def _on_module_error(self, topic: str, payload: dict[str, Any]) -> None:
        """React to module errors."""
        module_name = payload.get("module")
        error = payload.get("error")
        if module_name is None or error is None:
            return
        logger.warning("supervisor: module %s reported error: %s", module_name, error)
        # If a critical module fails, we could trigger system-level responses here

    def _on_module_readiness_changed(self, topic: str, payload: dict[str, Any]) -> None:
        """React to module readiness changes."""
        module_name = payload.get("module")
        readiness_state = payload.get("readiness")
        if module_name is None or readiness_state is None:
            return
        reg = self._modules.get(module_name)
        if reg is None:
            return
        # Update system readiness when any module readiness changes
        self._evaluate_system_readiness()

    # -- status ------------------------------------------------------------ #

    def status(self) -> dict[str, Any]:
        """Return supervisor status for diagnostics/UI."""
        with self._lock:
            return {
                "running": self._running,
                "shutdown_requested": self._shutdown_requested,
                "started_at": self._started_at,
                "uptime_s": (
                    time.monotonic() - self._started_at
                    if self._started_at is not None
                    else None
                ),
                "module_count": len(self._modules),
                "modules": self.module_status_dict(),
            }

    def is_running(self) -> bool:
        with self._lock:
            return self._running

    def request_shutdown(self) -> None:
        with self._lock:
            self._shutdown_requested = True
            self._running = False


__all__ = ["Supervisor", "ModuleRegistration"]
