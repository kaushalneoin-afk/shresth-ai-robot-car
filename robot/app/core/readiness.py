"""Module readiness states for SHRESTH AI CORE.

Module readiness is separate from lifecycle state. A module can be RUNNING
in lifecycle terms but not READY if its dependencies are not satisfied.
Readiness tracks whether a module is actually capable of performing its
function given current dependencies and hardware state.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class ModuleReadiness(str, Enum):
    """Readiness state for an individual module.

    A module can be RUNNING (lifecycle) but not READY if its dependencies
    are unavailable or its hardware resources are not allocated.
    """

    UNKNOWN = "unknown"          # Readiness has not been evaluated yet
    PENDING = "pending"          # Waiting for dependencies or resources
    READY = "ready"              # Module is fully operational
    DEGRADED = "degraded"        # Module is operational but with reduced capability
    UNAVAILABLE = "unavailable"  # Module cannot operate (missing dep/resource)
    FAILED = "failed"            # Module encountered an unrecoverable error


class DependencyType(str, Enum):
    """Type of dependency between modules."""

    REQUIRED = "required"        # Module cannot be READY without this dependency
    OPTIONAL = "optional"        # Module can be READY without this dependency


@dataclass
class ModuleDependency:
    """Describes a dependency relationship between modules."""

    target: str                  # Module name this module depends on
    dep_type: DependencyType = DependencyType.REQUIRED
    satisfied: bool = False      # Whether the dependency is currently satisfied
    satisfied_since: float | None = None  # When the dependency became satisfied


@dataclass
class ModuleReadinessInfo:
    """Readiness information for a module."""

    state: ModuleReadiness = ModuleReadiness.UNKNOWN
    reason: str = ""             # Human-readable reason for current state
    dependencies: dict[str, ModuleDependency] = field(default_factory=dict)
    startup_started_at: float | None = None
    startup_completed_at: float | None = None
    startup_timeout_s: float = 30.0
    startup_timed_out: bool = False
    last_ready_at: float | None = None
    last_unready_at: float | None = None
    transition_count: int = 0


class SystemReadiness(str, Enum):
    """Overall system readiness level.

    BOOTING: System is starting up, no subsystems guaranteed operational
    CORE_READY: Safety, motor, and sensor subsystems are operational;
               autonomous motion is possible
    PARTIAL_READY: Some optional subsystems are unavailable, but core
                   functions are operational
    FULL_READY: All configured subsystems are operational
    DEGRADED: System is operating with reduced capability; some required
              subsystems are unavailable but robot can still function
    FAILED: System cannot operate safely; emergency stop is active
    """

    BOOTING = "booting"
    CORE_READY = "core_ready"
    PARTIAL_READY = "partial_ready"
    FULL_READY = "full_ready"
    DEGRADED = "degraded"
    FAILED = "failed"

    @property
    def is_operational(self) -> bool:
        """True if the system can perform its primary functions."""
        return self in (SystemReadiness.CORE_READY, SystemReadiness.PARTIAL_READY,
                        SystemReadiness.FULL_READY, SystemReadiness.DEGRADED)

    @property
    def is_critical(self) -> bool:
        """True if the system requires immediate attention."""
        return self in (SystemReadiness.FAILED,)


def compute_system_readiness(module_readiness: dict[str, ModuleReadinessInfo],
                             critical_modules: set[str],
                             optional_modules: set[str]) -> SystemReadiness:
    """Compute overall system readiness from per-module readiness states.

    Args:
        module_readiness: Map of module name to its readiness info
        critical_modules: Set of module names that are required for operation
        optional_modules: Set of module names that are optional

    Returns:
        SystemReadiness value describing overall system state
    """
    if not module_readiness:
        return SystemReadiness.BOOTING

    # Check if any critical module has failed
    critical_failed = any(
        module_readiness.get(name, ModuleReadinessInfo()).state == ModuleReadiness.FAILED
        for name in critical_modules
    )
    if critical_failed:
        return SystemReadiness.FAILED

    # Check if any critical module is unavailable
    critical_unavailable = any(
        module_readiness.get(name, ModuleReadinessInfo()).state
        in (ModuleReadiness.UNAVAILABLE, ModuleReadiness.PENDING)
        for name in critical_modules
    )
    if critical_unavailable:
        return SystemReadiness.DEGRADED

    # Check if all critical modules are ready
    critical_all_ready = all(
        module_readiness.get(name, ModuleReadinessInfo()).state == ModuleReadiness.READY
        for name in critical_modules
    )

    # Check optional modules
    optional_all_ready = all(
        module_readiness.get(name, ModuleReadinessInfo()).state == ModuleReadiness.READY
        for name in optional_modules
    )
    optional_any_ready = any(
        module_readiness.get(name, ModuleReadinessInfo()).state == ModuleReadiness.READY
        for name in optional_modules
    )

    if critical_all_ready and optional_all_ready:
        return SystemReadiness.FULL_READY
    if critical_all_ready and optional_any_ready:
        return SystemReadiness.PARTIAL_READY
    if critical_all_ready:
        return SystemReadiness.CORE_READY
    return SystemReadiness.DEGRADED


__all__ = [
    "ModuleReadiness",
    "DependencyType",
    "ModuleDependency",
    "ModuleReadinessInfo",
    "SystemReadiness",
    "compute_system_readiness",
]
