"""Obstacle-avoidance decision logic (pure, deterministic, unit-testable).

Current policy is deliberately simple and transparent; more sophisticated
behavioural layers arrive with autonomy phases. The important property: this
returns a *LinearAngular intent* — it can never drive motors by itself.
"""

from __future__ import annotations

from app.config.models import UltrasonicConfig
from app.hardware.base import UltrasonicScan
from app.safety.models import LinearAngular


def _front_clear(scan: UltrasonicScan, clearance_cm: float) -> bool:
    """Unknown is never clear: a missing/failed front reading refuses forward."""
    clearance = scan.front_clearance_cm()
    return clearance is not None and clearance >= clearance_cm


def _rear_clear(scan: UltrasonicScan, clearance_cm: float) -> bool:
    clearance = scan.rear_clearance_cm()
    return clearance is not None and clearance >= clearance_cm


def choose_avoid_action(
    scan: UltrasonicScan,
    cfg: UltrasonicConfig,
    forward_speed: float = 0.4,
    turn_speed: float = 0.6,
) -> LinearAngular:
    """Return the safest deterministic avoidance intent for the current scan."""
    if _front_clear(scan, cfg.front_clearance_cm):
        return LinearAngular(linear_mps=forward_speed, angular_rps=0.0)

    best = scan.most_open_front()
    # Turn toward the most open lateral sensor. Steering prime: the far sensor
    # being open means the opening is to its side.
    if best == "front_left":
        angular = +turn_speed  # CCW / left
    elif best == "front_right":
        angular = -turn_speed  # CW / right
    else:
        # equally blocked ahead: prefer the side that was open when scanning
        left = scan.distance("front_left") or 0.0
        right = scan.distance("front_right") or 0.0
        angular = turn_speed if left >= right else -turn_speed
    return LinearAngular(linear_mps=0.0, angular_rps=angular)
