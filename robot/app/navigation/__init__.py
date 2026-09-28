"""Navigation: motion primitives, obstacle-dodging, and autonomous waypoint
navigation.

Pure decision logic is separated from any I/O so it is unit-testable without
hardware. `MotionPrimitives` is a thin convenience facade over MotorService.
`NavigationEngine` is the phase-5 waypoint/obstacle state machine; its only
motor boundary is the injected MotorController (MISSION -> NAVIGATION -> SAFETY
-> ESP32).
"""

from app.navigation.decider import choose_safe_intent
from app.navigation.engine import NavigationEngine
from app.navigation.models import (
    Direction,
    NavResult,
    NavState,
    ObstacleEvidence,
    Pose,
    SectorMap,
    Waypoint,
)
from app.navigation.obstacles import choose_avoid_action
from app.navigation.primitives import MotionPrimitives

__all__ = [
    "Direction",
    "MotionPrimitives",
    "NavResult",
    "NavState",
    "NavigationEngine",
    "ObstacleEvidence",
    "Pose",
    "SectorMap",
    "Waypoint",
    "choose_avoid_action",
    "choose_safe_intent",
]
