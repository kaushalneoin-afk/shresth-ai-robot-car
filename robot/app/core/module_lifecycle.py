"""Module lifecycle states for SHRESTH AI CORE.

Every module managed by the central supervisor has a well-defined lifecycle.
States are strict: transitions are guarded and logged.

States:
  DISABLED   - Module is disabled by configuration; will not start
  STOPPED    - Module is enabled but not running; can be started
  INITIALIZING - Module is starting up; validating dependencies
  RUNNING    - Module is operational and healthy
  DEGRADED   - Module is running but with reduced functionality
  FAILED     - Module encountered an error; needs intervention or retry
  STOPPING   - Module is shutting down; releasing resources
"""

from __future__ import annotations

from enum import Enum


class ModuleState(str, Enum):
    """Lifecycle states for every managed module."""

    DISABLED = "disabled"
    STOPPED = "stopped"
    INITIALIZING = "initializing"
    RUNNING = "running"
    DEGRADED = "degraded"
    FAILED = "failed"
    STOPPING = "stopping"

    @property
    def is_terminal(self) -> bool:
        """True when no further action is expected without external intervention."""
        return self in (ModuleState.DISABLED, ModuleState.FAILED)

    @property
    def is_active(self) -> bool:
        """True when the module is providing service (even if degraded)."""
        return self in (ModuleState.RUNNING, ModuleState.DEGRADED)

    @property
    def can_start(self) -> bool:
        """True when a start request is valid from this state."""
        return self in (ModuleState.STOPPED, ModuleState.FAILED, ModuleState.DEGRADED)

    @property
    def can_stop(self) -> bool:
        """True when a stop request is valid from this state."""
        return self in (
            ModuleState.RUNNING,
            ModuleState.DEGRADED,
            ModuleState.INITIALIZING,
            ModuleState.STOPPING,
        )


# Guarded transition map: state -> set of valid next states
VALID_TRANSITIONS: dict[ModuleState, frozenset[ModuleState]] = {
    ModuleState.DISABLED: frozenset({ModuleState.STOPPED}),  # re-enable
    ModuleState.STOPPED: frozenset(
        {ModuleState.INITIALIZING, ModuleState.DISABLED}
    ),
    ModuleState.INITIALIZING: frozenset(
        {ModuleState.RUNNING, ModuleState.DEGRADED, ModuleState.FAILED,
         ModuleState.STOPPED, ModuleState.STOPPING}
    ),
    ModuleState.RUNNING: frozenset(
        {ModuleState.STOPPING, ModuleState.DEGRADED, ModuleState.FAILED}
    ),
    ModuleState.DEGRADED: frozenset(
        {ModuleState.RUNNING, ModuleState.STOPPING, ModuleState.FAILED}
    ),
    ModuleState.FAILED: frozenset(
        {ModuleState.STOPPED, ModuleState.INITIALIZING}  # retry
    ),
    ModuleState.STOPPING: frozenset(
        {ModuleState.STOPPED, ModuleState.FAILED}
    ),
}


def is_valid_transition(from_state: ModuleState, to_state: ModuleState) -> bool:
    """Check if a state transition is permitted."""
    return to_state in VALID_TRANSITIONS.get(from_state, frozenset())


__all__ = ["ModuleState", "is_valid_transition", "VALID_TRANSITIONS"]
