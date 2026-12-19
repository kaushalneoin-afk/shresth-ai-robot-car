"""Configuration for Continuous Autonomous Roaming Mode.

All distances in cm, speeds in m/s, times in seconds unless noted.
These thresholds are *configurable* — never hardcode obstacle avoidance
values in source; tune them for the actual chassis dimensions, speed and
stopping distance.
"""

from __future__ import annotations

from pydantic import BaseModel


class RoamingConfig(BaseModel):
    """Autonomous roaming mode parameters.

    The roaming layer NEVER emits motor duty values; it emits velocity
    intent (LinearAngular) that still has to pass the safety gate.
    """

    # --- Mode activation ---------------------------------------------------
    enabled: bool = False          # roaming active only when True

    # --- Movement speeds (m/s) -------------------------------------------
    cruise_speed_mps: float = 0.5  # normal forward cruising speed (~50% duty)
    turn_speed_rps: float = 5.8    # in-place turn rate (~55% duty to overcome stiction)
    reverse_speed_mps: float = 0.55 # reverse for escape maneuvers (~55% duty)

    # --- Clearance thresholds (cm) ---------------------------------------
    # Clear: safe to continue at cruise speed.
    clear_clearance_cm: float = 30.0
    # Warning: slow down, prepare to turn.
    warning_clearance_cm: float = 20.0
    # Critical: must stop or turn immediately (5 cm minimum distance).
    critical_clearance_cm: float = 5.0

    # --- Sensor timing ---------------------------------------------------
    sensor_sample_interval_s: float = 0.1    # how often to re-read sonars
    sensor_max_age_s: float = 1.0            # reading older than this is invalid
    reassess_interval_s: float = 0.1         # decision re-evaluation cadence (fast reflex)
    maneuver_timeout_s: float = 3.0          # max time in turn/reverse before re-check

    # --- Movement limits -------------------------------------------------
    max_forward_speed_mps: float = 1.0
    max_reverse_speed_mps: float = 0.8
    max_turn_speed_rps: float = 6.5
    acceleration_duty_per_s: float = 100.0   # ramp for smooth starts/stops

    # --- Hysteresis -------------------------------------------------------
    # Don't flip left/right on tiny reading changes.
    clearance_hysteresis_cm: float = 5.0

    # --- Recovery ---------------------------------------------------------
    reverse_duration_s: float = 1.2          # how long to reverse when blocked
    turn_duration_s: float = 1.2             # how long to turn when avoiding
    uturn_duration_s: float = 2.0            # how long to turn for 180° escape
    blocked_recheck_interval_s: float = 0.5  # fast recovery when blocked

    class Config:
        validate_default = True
