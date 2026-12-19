"""Core runtime: modes, event bus, lifecycle, state machine, commands,
watchdogs, persistent robot state, supervisor, modules, and lifecycle states.
"""

from app.core.commands import (
    CommandKind,
    CommandResult,
    CommandValidationError,
    CommandValidator,
    RobotCommand,
)
from app.core.event_bus import EventBus
from app.core.lifecycle import RobotApplication
from app.core.managed_module import ManagedModule, ModuleHealth, ModuleInfo
from app.core.modes import RobotMode, resolve_mode
from app.core.module_lifecycle import (
    VALID_TRANSITIONS,
    ModuleState,
    is_valid_transition,
)
from app.core.persistence import EstopRecord, RobotPersistentState, RobotStateStore
from app.core.state import InvalidStateTransition, RobotState, RobotStateMachine
from app.core.supervisor import ModuleRegistration, Supervisor
from app.core.watchdog import CommandWatchdog, HeartbeatWatchdog, WatchdogSuite

__all__ = [
    "CommandKind",
    "CommandResult",
    "CommandValidationError",
    "CommandValidator",
    "CommandWatchdog",
    "EstopRecord",
    "EventBus",
    "HeartbeatWatchdog",
    "InvalidStateTransition",
    "ManagedModule",
    "ModuleHealth",
    "ModuleInfo",
    "ModuleRegistration",
    "ModuleState",
    "RobotApplication",
    "RobotCommand",
    "RobotMode",
    "RobotPersistentState",
    "RobotState",
    "RobotStateMachine",
    "RobotStateStore",
    "Supervisor",
    "VALID_TRANSITIONS",
    "WatchdogSuite",
    "is_valid_transition",
    "resolve_mode",
]
