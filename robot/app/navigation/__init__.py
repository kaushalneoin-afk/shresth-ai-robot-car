"""Navigation: motion primitives and obstacle-dodging decisions.

Pure decision logic is separated from any I/O so it is unit-testable without
hardware. `MotionPrimitives` is a thin convenience facade over MotorService.
"""

from app.navigation.obstacles import choose_avoid_action
from app.navigation.primitives import MotionPrimitives

__all__ = ["MotionPrimitives", "choose_avoid_action"]
