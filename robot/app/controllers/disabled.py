"""Controllers for a robot with no drive system attached (vision-only mode).

`app.hardware.disabled` refuses at the backend; these classes refuse at the
controller layer, which is where the mission planner, the voice path and the
touchscreen actually call. Both layers say the same sentence, because a refusal
that only exists one layer deep reads as a bug to whoever hits it.

Why not reuse the `Sim*` controllers over the disabled backends? Their
`simulated = True` flag would tell the status UI "that is a mock", when the
truth is "that device is not connected", and a mock controller is exactly what
this mode must never present. AGENTS.md rule 2 and the operator's brief both
forbid simulating a connected controller.
"""

from __future__ import annotations

from app.ai.intent import UserIntent
from app.controllers.interfaces import (
    BatteryMonitor,
    Esp32Controller,
    MissionController,
    MotorController,
    NavigationController,
    UltrasonicController,
)
from app.core.command_arbiter import CommandPriority
from app.diagnostics.battery import BatteryHealth
from app.hardware.base import BatteryMonitor as BatteryBackend
from app.hardware.base import UltrasonicScan
from app.hardware.disabled import MOTION_DISABLED_REASON, MotionDisabledError
from app.missions import MissionPlan, MissionRecord
from app.missions.planner import UnsupportedMissionError
from app.navigation.models import NavResult, NavState, Waypoint
from app.safety.models import (
    GateDecision,
    GateState,
    LinearAngular,
    MotorCommand,
    SafetyContext,
)


class MotionDisabledPlanError(UnsupportedMissionError):
    """Raised in place of a plan: there is no drive system to plan for.

    It subclasses the planner's own refusal type on purpose. Every caller that
    asks for a mission already catches `ValueError` and turns it into "refused",
    so the refusal travels the path the codebase already exercises instead of
    introducing a second way for a mission request to fail.
    """


class DisabledMotorController(MotorController):
    """Every velocity intent is refused, and the refusal is the whole story.

    There is no gate to arm and no link to write to, so the refusal cannot be
    talked around by a mission, a script or a voice command: the object that
    would put a value on the wire does not exist in this process.
    """

    name = "motor"
    simulated = False
    available = False

    def __init__(self) -> None:
        self._last: GateDecision | None = None

    def start(self) -> None:
        return None

    def stop(self) -> None:
        # Halting is already satisfied by the absence of a controller, and this
        # is called from shutdown and watchdog paths that must not raise.
        return None

    def set_velocity(self, target: LinearAngular,
                     ctx: SafetyContext | None = None, dt: float = 0.1,
                     *, source: str = "operator",
                     priority: CommandPriority = CommandPriority.MOVE) -> GateDecision:
        # `source`/`priority` are accepted so the surface matches every other
        # MotorController; there is no gate to arbitrate for.
        decision = GateDecision(
            approved=False,
            command=MotorCommand.stop(source="vision-only"),
            reason=MOTION_DISABLED_REASON,
            state=GateState.DISARMED,
        )
        self._last = decision
        return decision

    def emergency_stop(self, source: str, reason: str) -> None:
        return None

    def clear_estop(self, source: str = "operator") -> bool:
        # Nothing was ever armed, so there is nothing to clear - and answering
        # True would tell the operator a latch had been released.
        return False

    def gate_state(self) -> GateState:
        return GateState.DISARMED

    def disarm(self, reason: str) -> None:
        return None

    def last_decision(self) -> GateDecision | None:
        return self._last


class DisabledEsp32Controller(Esp32Controller):
    """No link was opened. Every question about the chip answers "no contact".

    `heartbeat_ok()` is False rather than True: the watchdog is not fed by a
    mode that never had a chip to watch, and the runtime keys off
    `HardwareBundle.motion_available` instead of pretending the link exists.
    """

    name = "esp32"
    simulated = False
    available = False

    def start(self) -> None:
        return None

    def stop(self) -> None:
        return None

    def ping(self) -> bool:
        return False

    def heartbeat_ok(self) -> bool:
        return False

    def read_battery_mv(self) -> int | None:
        raise RuntimeError(f"no ESP32 link. {MOTION_DISABLED_REASON}")

    def read_sonar(self) -> dict:
        return {"available": False, "reason": MOTION_DISABLED_REASON}

    def request_estop(self) -> None:
        return None


class DisabledUltrasonicController(UltrasonicController):
    """Sonar lives on the ESP32, so this reports unknown distances, never zero."""

    name = "ultrasonic"
    simulated = False
    available = False

    def __init__(self, backend: object) -> None:
        self._backend = backend

    def start(self) -> None:
        return None

    def stop(self) -> None:
        return None

    def scan(self) -> UltrasonicScan:
        return self._backend.scan()

    def front_clearance_cm(self) -> float | None:
        return None

    def rear_clearance_cm(self) -> float | None:
        return None


class DisabledBatteryController(BatteryMonitor):
    """No ADC and no link, so voltage is None and health is not OK."""

    name = "battery"
    simulated = False
    available = False

    def __init__(self, backend: BatteryBackend) -> None:
        self._backend = backend

    def start(self) -> None:
        return None

    def stop(self) -> None:
        return None

    def read_mv(self) -> int | None:
        return None

    def health(self) -> BatteryHealth:
        return BatteryHealth.UNKNOWN

    def ok(self) -> bool:
        return False


class DisabledNavigationController(NavigationController):
    """The route follower for a chassis that is not there.

    Replacing the simulated one here is the point of this class. A
    `SimNavigationController` sitting on disabled backends still *behaves* like a
    navigation engine: it accepts a waypoint list, advances an internal route
    index, and reports progress and a velocity intent for the gate to refuse.
    That is a simulated drive system presented inside a mode whose whole claim is
    that no drive system exists, and it means the last component before the gate
    is a mock. So nothing is accepted and nothing progresses.
    """

    name = "navigation"
    simulated = False
    available = False

    def __init__(self, motor: MotorController) -> None:
        self._motor = motor

    def start(self) -> None:
        return None

    def stop(self) -> None:
        # Halt-tolerant like the motor controller: shutdown and watchdog paths
        # call this, and there is nothing here that could still be moving.
        return None

    def avoid_action(self) -> LinearAngular:
        return LinearAngular(0.0, 0.0)

    def path_clear(self, direction: str) -> bool:
        # "Unknown" is reported as not-clear: no clearance was ever measured, so
        # no direction may be claimed safe.
        return False

    def drive(self, target: LinearAngular,
              ctx: SafetyContext | None = None) -> GateDecision:
        return self._motor.set_velocity(target, ctx)

    def route(self, waypoints: list[Waypoint]) -> None:
        raise MotionDisabledError(
            f"no route accepted: {len(waypoints)} waypoint(s) were requested and "
            f"this robot has nowhere to drive them. {MOTION_DISABLED_REASON}"
        )

    def tick(
        self,
        scan: UltrasonicScan | None = None,
        perception: dict | None = None,
        dt: float = 0.15,
    ) -> NavResult:
        # A cycle that commands nothing, so a caller looping on `tick()` keeps
        # getting the same honest answer instead of a simulated route advance.
        return NavResult(
            state=NavState.STOPPED,
            target=LinearAngular(0.0, 0.0),
            reason=MOTION_DISABLED_REASON,
            waypoint=None,
            progress=0.0,
            simulated=False,
        )


class DisabledMissionController(MissionController):
    """Refuses to plan, and refuses to remember a mission it never planned.

    This is where "motion rejected before planning" actually lands. Both mission
    entry points - `RobotRuntime.submit()` and the AI agent's
    `RuntimeMissionRequester` - call `plan()` before anything else, so a planner
    that cannot produce a `MissionPlan` cannot be walked past by a well-worded
    request. `record()` is refused for the same reason: a stored mission would
    show up on the status board as work in progress, and there is none.
    """

    name = "mission"
    simulated = False
    available = False

    def start(self) -> None:
        return None

    def stop(self) -> None:
        return None

    def plan(self, intent: UserIntent) -> MissionPlan:
        raise MotionDisabledPlanError(MOTION_DISABLED_REASON)

    def record(self, mission_id: str, mission: str,
               detail: dict | None = None) -> MissionRecord:
        raise MotionDisabledPlanError(
            f"mission {mission!r} was not recorded. {MOTION_DISABLED_REASON}"
        )

    def records(self) -> list[MissionRecord]:
        # Read-only and genuinely empty: the honest history of a robot that has
        # never been allowed to plan a mission.
        return []
