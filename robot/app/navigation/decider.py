"""Safe direction selection: pure, deterministic, unit-testable.

Given the fused SectorMap and navigation config this decides the velocity
intent and navigation sub-state for this cycle. It never touches motors and it
never trusts a *clear* reading as a reason to speed toward an obstacle — the
gate still independently vetoes. Unknown/stale sensors are treated as hazards
(no motion toward them).
"""

from __future__ import annotations

from app.config.models import NavigationConfig
from app.navigation.models import Direction, NavState, ObstacleEvidence, SectorMap


def _closer(ev: ObstacleEvidence, threshold_cm: float) -> bool:
    if ev.distance_cm is None:
        # Invalid/unknown reading can never confirm a clear path (mirrors the
        # safety gate, which refuses motion on unknown sonar).
        return True
    return ev.distance_cm < threshold_cm


def front_blocked(sm: SectorMap, now: float, cfg: NavigationConfig) -> bool:
    """Any usable front sector closer than the nav clearance counts as blocked.

    Unknown/stale front sectors are treated as blocked too (conservative).
    """
    for d in (Direction.FRONT_LEFT, Direction.FRONT, Direction.FRONT_RIGHT):
        pos = sm.readings.get(d.value)
        if pos is None or not sm.fresh(d, now, cfg.sensor_max_age_s):
            return True
        if _closer(pos, cfg.nav_clearance_cm):
            return True
    return False


def rear_blocked(sm: SectorMap, now: float, cfg: NavigationConfig) -> bool:
    pos = sm.readings.get(Direction.REAR.value)
    if pos is None or not sm.fresh(Direction.REAR, now, cfg.sensor_max_age_s):
        return True
    return _closer(pos, cfg.nav_clearance_cm)


def most_open_front(sm: SectorMap, now: float, cfg: NavigationConfig) -> Direction:
    """The front sector with the largest usable clearance, ignoring stale data.

    Falls back to FRONT when no sector is readable/fresh. Deterministic
    tie-break: FRONT beats left/right, then left beats right.
    """
    best: Direction = Direction.FRONT
    best_dist: float = -1.0
    for d in (Direction.FRONT, Direction.FRONT_LEFT, Direction.FRONT_RIGHT):
        if not sm.fresh(d, now, cfg.sensor_max_age_s):
            continue
        pos = sm.readings.get(d.value)
        if pos is None or pos.distance_cm is None:
            continue
        dist = pos.distance_cm
        if dist > best_dist:
            best_dist = dist
            best = d
    return best


def choose_safe_intent(
    sm: SectorMap,
    now: float,
    cfg: NavigationConfig,
    front_blocked_local: bool,
    rear_blocked_local: bool,
) -> tuple[NavState, float, float, str]:
    """Determine (state, linear_mps, angular_rps, reason) from the map.

    Returns the *planned* intent; the caller still routes it through
    MISSION -> NAVIGATION -> SAFETY -> ESP32. `front_blocked_local` /
    `rear_blocked_local` let callers inject E-stop/comm-lost conditions.

    Order of preference (deterministic):
      1. Heartbeat/battery hazard -> ESTOP (no motion).
      2. All front sectors usable (>= nav_clearance) -> DRIVING forward.
      3. Any front sector blocked (conservative: never plow blind): if a flank
         is ACTUALLY open (>= nav_clearance) -> pure AVOIDING turn toward it.
      4. Center remains open while both flanks are tight -> DRIVING straight
         (the gap straight ahead is the safest exit).
      5. All front sectors genuinely blocked -> REVERSING if rear is clear.
      6. Otherwise -> STUCK (never push into a closed sector).
    """
    if front_blocked_local:
        return NavState.ESTOP, 0.0, 0.0, "front blocked by safety state"

    if not front_blocked(sm, now, cfg):
        # Forward is proposed clear; the caller nudges the heading toward the
        # waypoint via bearing steering (never into a blocked sector).
        return NavState.DRIVING, cfg.forward_speed_mps, 0.0, "front clear; driving"

    open_dir = most_open_front(sm, now, cfg)
    open_dist = sm.distance(open_dir) if open_dir is not None else None
    if open_dir is Direction.FRONT_LEFT and open_dist is not None \
            and open_dist >= cfg.nav_clearance_cm:
        return NavState.AVOIDING, 0.0, cfg.turn_speed_rps, (
            f"front blocked; turning left toward open {open_dir.value}")
    if open_dir is Direction.FRONT_RIGHT and open_dist is not None \
            and open_dist >= cfg.nav_clearance_cm:
        return NavState.AVOIDING, 0.0, -cfg.turn_speed_rps, (
            f"front blocked; turning right toward open {open_dir.value}")
    if open_dir is Direction.FRONT and open_dist is not None \
            and open_dist >= cfg.nav_clearance_cm \
            and sm.fresh(open_dir, now, cfg.sensor_max_age_s):
        # Center gap is open; the blockage is off to a flank. Straight ahead
        # is the safest exit — do NOT reverse.
        return NavState.DRIVING, cfg.forward_speed_mps, 0.0, (
            "front flank blocked; center gap open; driving straight")

    # No front sector is genuinely open. Reverse only if that is safe.
    if not rear_blocked(sm, now, cfg):
        return NavState.REVERSING, -cfg.reverse_speed_mps, 0.0, (
            "front fully blocked; reversing clear")
    return NavState.STUCK, 0.0, 0.0, "boxed in (front and rear blocked)"


__all__ = [
    "choose_safe_intent",
    "front_blocked",
    "most_open_front",
    "rear_blocked",
]
