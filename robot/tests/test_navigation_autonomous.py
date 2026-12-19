"""Phase 5 autonomous navigation tests (deterministic, fully simulated).

Covers the 10 required scenarios: obstacle ahead / left / right / behind,
multiple obstacles, sensor failure, stale sensor data, ESP32 comm loss,
emergency stop, and a stuck robot. Everything runs on the engine's decision
path (sonar map -> decider -> state machine -> MotorController boundary) with a
recording fake motor, so assertions verify *intent* never blindly drives
toward or through an obstacle.
"""

from __future__ import annotations

from pathlib import Path

from app.ai.intent import UserIntent
from app.config.loader import load_hardware_config, load_robot_config
from app.config.models import NavigationConfig
from app.controllers.registry import build_controllers
from app.hardware.base import DistanceSample, UltrasonicScan
from app.hardware.factory import build_hardware
from app.missions.planner import MissionPlanner, resolve_route
from app.navigation.decider import choose_safe_intent, front_blocked, most_open_front
from app.navigation.engine import NavigationEngine
from app.navigation.map import build_sector_map
from app.navigation.models import (
    Direction,
    NavState,
    ObstacleEvidence,
    SectorMap,
    Waypoint,
)
from app.safety.models import GateDecision, GateState, LinearAngular, MotorCommand

# --------------------------------------------------------------------------- #
# Harness
# --------------------------------------------------------------------------- #


class FakeMotor:
    """Recording MotorController boundary (the only motor path in tests)."""

    def __init__(self, approve: bool = True) -> None:
        self.commands: list[LinearAngular] = []
        self.estops: list[tuple[str, str]] = []
        self.stops = 0
        self.approve = approve
        self.state = GateState.ARMED

    def set_velocity(self, target: LinearAngular, ctx=None, dt: float = 0.1, *,
                     source: str = "operator", priority=None) -> GateDecision:  # noqa: ARG002
        self.commands.append(target)
        if not self.approve:
            return GateDecision(False, MotorCommand.stop(source="test"), "veto", self.state)
        return GateDecision(True, MotorCommand(source="test"), "approved", self.state)

    def stop(self) -> None:
        self.stops += 1

    def emergency_stop(self, source: str, reason: str) -> None:
        self.estops.append((source, reason))

    def gate_state(self) -> GateState:
        return self.state

    def last_decision(self) -> GateDecision | None:  # noqa: D401
        return None


class Clock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _scan(
    front_left: float | None = 200.0,
    front_center: float | None = 200.0,
    front_right: float | None = 200.0,
    rear: float | None = 200.0,
) -> UltrasonicScan:
    samples = {
        "front_left": DistanceSample("front_left", -45.0, front_left, True),
        "front_center": DistanceSample("front_center", 0.0, front_center, True),
        "front_right": DistanceSample("front_right", 45.0, front_right, True),
        "rear": DistanceSample("rear", 180.0, rear, True),
    }
    return UltrasonicScan(samples=samples, simulated=True)


def _engine(
    clock: Clock | None = None,
    approve: bool = True,
    cfg: NavigationConfig | None = None,
) -> tuple[NavigationEngine, FakeMotor, Clock]:
    clock = clock or Clock()
    motor = FakeMotor(approve=approve)
    engine = NavigationEngine(cfg or NavigationConfig(), motor, clock=clock)
    return engine, motor, clock


def _clear_scan() -> UltrasonicScan:
    return _scan(300.0, 300.0, 300.0, 300.0)


# --------------------------------------------------------------------------- #
# 1) Obstacle directly ahead
# --------------------------------------------------------------------------- #


class TestObstacleAhead:
    def test_never_drives_forward_into_obstacle(self) -> None:
        engine, motor, _ = _engine()
        engine.load_route([Waypoint("wp", 0.5, 0.0)])
        result = engine.tick(_scan(front_center=12.0, front_left=300.0, front_right=300.0))
        assert result.state is NavState.AVOIDING  # turn, not advance
        assert result.target.linear_mps == 0.0
        assert result.target.angular_rps != 0.0
        # A pure turn is commanded toward the open side, never the obstacle.
        assert motor.commands and motor.commands[-1].linear_mps == 0.0
        assert not any(c.linear_mps > 0 for c in motor.commands)

    def test_reverse_when_front_fully_blocked_and_rear_clear(self) -> None:
        engine, motor, _ = _engine()
        engine.load_route([Waypoint("wp", 0.5, 0.0)])
        result = engine.tick(_scan(front_center=12.0, front_left=15.0, front_right=14.0))
        assert result.state is NavState.REVERSING
        assert result.target.linear_mps < 0.0
        assert motor.commands[-1].linear_mps < 0.0


# --------------------------------------------------------------------------- #
# 2) + 3) Obstacle left / right: the robot must NOT steer into them
# --------------------------------------------------------------------------- #


class TestObstacleFlanks:
    def test_obstacle_on_left_does_not_steer_left(self) -> None:
        engine, motor, _ = _engine()
        engine.load_route([Waypoint("wp", 0.5, 0.0)])
        result = engine.tick(_scan(front_center=200.0, front_left=10.0, front_right=200.0))
        assert result.state is NavState.DRIVING  # straight is clear and safe
        assert result.target.linear_mps > 0.0
        assert result.target.angular_rps == 0.0  # no turn into the flank

    def test_obstacle_on_right_does_not_steer_right(self) -> None:
        engine, motor, _ = _engine()
        engine.load_route([Waypoint("wp", 0.5, 0.0)])
        result = engine.tick(_scan(front_center=200.0, front_left=200.0, front_right=10.0))
        assert result.state is NavState.DRIVING
        assert result.target.angular_rps == 0.0


# --------------------------------------------------------------------------- #
# 4) Obstacle behind: reverse is refused, forward stays available
# --------------------------------------------------------------------------- #


class TestObstacleBehind:
    def test_reverse_refused_when_rear_blocked(self) -> None:
        engine, _, _ = _engine()
        engine.load_route([Waypoint("wp", 0.5, 0.0)])
        result = engine.tick(_scan(front_center=12.0, rear=10.0))
        # Rear is blocked: never reverse into it, never drive blindly forward.
        assert result.state in (NavState.AVOIDING, NavState.STUCK, NavState.REVERSING)
        assert result.target.linear_mps <= 0.0
        assert result.state is not NavState.REVERSING  # reverse is blocked by rear sonar

    def test_drives_forward_when_rear_blocked_but_front_clear(self) -> None:
        engine, motor, _ = _engine()
        engine.load_route([Waypoint("wp", 0.5, 0.0)])
        result = engine.tick(_scan(front_center=200.0, rear=10.0))
        assert result.state is NavState.DRIVING
        assert motor.commands[-1].linear_mps > 0.0


# --------------------------------------------------------------------------- #
# 5) Multiple obstacles: pick the only open sector
# --------------------------------------------------------------------------- #


class TestMultipleObstacles:
    def test_turns_right_when_left_and_center_partially_blocked(self) -> None:
        engine, motor, _ = _engine()
        engine.load_route([Waypoint("wp", 0.5, 0.0)])
        result = engine.tick(_scan(front_center=12.0, front_left=11.0, front_right=200.0))
        assert result.state is NavState.AVOIDING
        assert result.target.angular_rps < 0.0  # towards the only open sector (right)
        assert motor.commands[-1].angular_rps < 0.0

    def test_stuck_when_every_sector_occupied(self) -> None:
        engine, _, _ = _engine()
        engine.load_route([Waypoint("wp", 0.5, 0.0)])
        result = engine.tick(_scan(front_center=8.0, front_left=9.0, front_right=7.0, rear=6.0))
        assert result.state is NavState.STUCK
        assert result.target.linear_mps == 0.0 and result.target.angular_rps == 0.0


# --------------------------------------------------------------------------- #
# 6) Sensor failure: unknown reading is a hazard, never "clear"
# --------------------------------------------------------------------------- #


class TestSensorFailure:
    def test_unknown_front_is_treated_as_blocked(self) -> None:
        engine, motor, _ = _engine()
        engine.load_route([Waypoint("wp", 0.5, 0.0)])
        result = engine.tick(_scan(front_center=None, front_left=None, front_right=None))
        assert result.state in (NavState.STUCK, NavState.REVERSING, NavState.AVOIDING)
        assert result.target.linear_mps <= 0.0
        assert not any(c.linear_mps > 0 for c in motor.commands)

    def test_unknown_rear_blocks_reverse(self) -> None:
        engine, motor, _ = _engine()
        engine.load_route([Waypoint("wp", 0.5, 0.0)])
        result = engine.tick(_scan(front_center=12.0, front_left=10.0, front_right=11.0, rear=None))
        # Cannot reverse into unknown territory and cannot advance -> refuse motion.
        assert result.target.linear_mps == 0.0
        assert not any(c.linear_mps != 0 for c in motor.commands)


# --------------------------------------------------------------------------- #
# 7) Stale sensor data: planning refuses to trust old readings
# --------------------------------------------------------------------------- #


class TestStaleSensors:
    def test_decider_refuses_stale_front(self) -> None:
        cfg = NavigationConfig(sensor_max_age_s=1.0)
        clock = Clock()
        sm = SectorMap(simulated=True)
        sm.record(
            Direction.FRONT,
            ObstacleEvidence(source="ultrasonic", distance_cm=8.0, simulated=True),
            clock(),
        )
        clock.advance(2.0)  # reading now older than max_age_s
        # Only the rear sector is fresh; front is stale -> forward must be refused.
        sm.record(
            Direction.REAR,
            ObstacleEvidence(source="ultrasonic", distance_cm=200.0, simulated=True),
            clock(),
        )
        assert front_blocked(sm, clock(), cfg)
        assert most_open_front(sm, clock(), cfg) is Direction.FRONT  # fallback, not trusted

    def test_options_from_an_old_scan_are_never_trusted(self) -> None:
        cfg = NavigationConfig(sensor_max_age_s=1.0)
        clock = Clock()
        # A scan that was taken 5s ago (cached) must not permit motion now.
        stale_map = build_sector_map(
            _clear_scan(), None, now=clock() - 5.0, cfg=cfg, simulated=True
        )
        state, linear, angular, _ = choose_safe_intent(
            stale_map, clock(), cfg, front_blocked_local=False, rear_blocked_local=False
        )
        assert linear <= 0.0  # no forward despite "clear" reading
        assert state in (NavState.STUCK, NavState.REVERSING, NavState.AVOIDING)


# --------------------------------------------------------------------------- #
# 8) ESP32 communication loss + 9) emergency stop
# --------------------------------------------------------------------------- #


class TestCommLossAndEstop:
    def test_heartbeat_loss_estops(self) -> None:
        engine, motor, _ = _engine()
        engine.load_route([Waypoint("wp", 0.5, 0.0)])
        engine.set_safety_state(heartbeat_ok=False, battery_ok=True)
        result = engine.tick(_scan(front_center=50.0))
        assert result.state is NavState.ESTOP
        assert result.target.linear_mps == 0.0 and result.target.angular_rps == 0.0
        assert not any(c.linear_mps != 0 or c.angular_rps != 0 for c in motor.commands)

    def test_battery_low_estops(self) -> None:
        engine, motor, _ = _engine()
        engine.load_route([Waypoint("wp", 0.5, 0.0)])
        engine.set_safety_state(heartbeat_ok=True, battery_ok=False)
        result = engine.tick(_scan(front_center=50.0))
        assert result.state is NavState.ESTOP
        assert not any(c.linear_mps != 0 for c in motor.commands)

    def test_emergency_stop_latches_on_motor_boundary(self) -> None:
        engine, motor, _ = _engine(approve=False)
        engine.load_route([Waypoint("wp", 0.5, 0.0)])
        engine.emergency_stop("test", "simulated hazard")
        assert motor.estops and motor.estops[-1][0] == "test"
        # While the gate vetoes everything, the engine must never push motion.
        result = engine.tick(_clear_scan())
        assert result.target.linear_mps == 0.0 and result.target.angular_rps == 0.0


# --------------------------------------------------------------------------- #
# 10) Stuck robot: recovery then latching stop, no blind attempts
# --------------------------------------------------------------------------- #


class TestStuckRobot:
    def test_recovery_attempts_then_latches_stuck(self) -> None:
        cfg = NavigationConfig(recover_attempts=1, stuck_window_s=0.5, stuck_progress_m=0.01)
        clock = Clock()
        engine, motor, clock = _engine(clock=clock, cfg=cfg)
        engine.load_route([Waypoint("wp", 0.5, 0.0)])
        blocked = _scan(front_center=8.0, front_left=9.0, front_right=7.0, rear=6.0)

        results = []
        for _ in range(60):
            clock.advance(0.2)
            results.append(engine.tick(blocked))
            if engine.fsm.done:
                break
        stuck_or_recovering = [
            r for r in results if r.state in (NavState.STUCK, NavState.RECOVERING)
        ]
        assert stuck_or_recovering
        assert not any(c.linear_mps > 0 for c in motor.commands)  # never plowed forward
        assert any("recover" in r.reason.lower() or "stuck" in r.reason.lower()
                   for r in stuck_or_recovering)

    def test_waypoint_arrival_then_route_done(self) -> None:
        engine, motor, clock = _engine()
        engine.load_route([
            Waypoint("w1", 0.2, 0.0, tolerance_m=0.2),
            Waypoint("w2", 0.4, 0.0, tolerance_m=0.2),
        ])
        states = set()
        for _ in range(200):
            clock.advance(0.1)
            states.add(engine.tick(_clear_scan()).state.value)
            if engine.fsm.done:
                break
        assert NavState.WAYPOINT_ARRIVED.value in states
        assert NavState.ROUTE_DONE.value in states
        assert motor.commands  # intent flowed through the boundary


# --------------------------------------------------------------------------- #
# Mission -> navigation waypoint architecture
# --------------------------------------------------------------------------- #


class TestMissionToNavigation:
    def test_mission_plan_resolves_to_waypoints(self) -> None:
        plan = MissionPlanner().plan(UserIntent(action="patrol", text="patrol the dock"))
        route = resolve_route(plan)
        assert route and all(isinstance(wp, Waypoint) for wp in route)
        assert route[0].label == "w1"

    def test_registry_navigation_exposes_route_tick(self, tmp_path: Path) -> None:
        config = load_robot_config()
        hw_config = load_hardware_config()
        hardware = build_hardware(config, hw_config)
        registry = build_controllers(config, hw_config, hardware, None, tmp_path)
        registry.start()
        registry.navigation.route([Waypoint("w1", 0.3, 0.0)])
        result = registry.navigation.tick()
        assert isinstance(result.state, NavState)
        registry.stop()
        hardware.safe_shutdown()
