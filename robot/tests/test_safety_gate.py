"""Tests for the safety gate: estop latch, watchdog, battery, obstacles."""

from __future__ import annotations

import pytest

from app.config.models import RobotConfig
from app.safety.controller import DeterministicMotionController
from app.safety.gate import SafetyGate
from app.safety.models import GateState, LinearAngular, MotorCommand, SafetyContext


def _gate() -> SafetyGate:
    return SafetyGate(RobotConfig())


def _move_cmd(linear: float = 0.4, angular: float = 0.0) -> MotorCommand:
    cfg = RobotConfig()
    return DeterministicMotionController(cfg.motion, cfg.calibration).compute(
        LinearAngular(linear_mps=linear, angular_rps=angular), dt=1.0
    )


class TestLifecycle:
    def test_starts_disarmed(self) -> None:
        assert _gate().state is GateState.DISARMED

    def test_arm(self) -> None:
        gate = _gate()
        gate.arm()
        assert gate.state is GateState.ARMED

    def test_cannot_arm_while_estop_latched(self) -> None:
        gate = _gate()
        gate.arm()
        gate.request_estop("test", "intentional")
        with pytest.raises(RuntimeError, match="E-stop"):
            gate.arm()

    def test_disarmed_rejects_motion(self) -> None:
        gate = _gate()
        decision = gate.filter(_move_cmd(), SafetyContext())
        assert decision.rejected
        assert "cannot move" in decision.reason

    def test_disarmed_permits_brake(self) -> None:
        gate = _gate()
        decision = gate.filter(MotorCommand.stop(source="test"), SafetyContext())
        assert decision.approved


class TestEstop:
    def test_estop_latches_and_rejects(self) -> None:
        gate = _gate()
        gate.arm()
        gate.request_estop("test", "intentional")
        assert gate.state is GateState.ESTOP
        assert gate.filter(_move_cmd(), SafetyContext()).rejected

    def test_estop_wins_over_brake_permission(self) -> None:
        gate = _gate()
        gate.arm()
        gate.request_estop("test", "intentional")
        assert gate.filter(MotorCommand.stop(source="test"), SafetyContext()).rejected

    def test_clear_estop_rearms(self) -> None:
        gate = _gate()
        gate.arm()
        gate.request_estop("t", "r")
        assert gate.clear_estop() is True
        assert gate.state is GateState.ARMED


class TestTelemetryVetoes:
    def test_lost_heartbeat_stops(self) -> None:
        gate = _gate()
        gate.arm()
        decision = gate.filter(_move_cmd(), SafetyContext(heartbeat_ok=False))
        assert decision.rejected
        assert "heartbeat" in decision.reason
        assert gate.state is GateState.ESTOP  # watchdog auto-estop

    def test_low_battery_stops(self) -> None:
        gate = _gate()
        gate.arm()
        decision = gate.filter(_move_cmd(), SafetyContext(battery_ok=False))
        assert decision.rejected
        assert "battery" in decision.reason

    def test_low_battery_advisory_with_protect_motion_off(self) -> None:
        from app.config.models import BatteryConfig

        gate = SafetyGate(RobotConfig(battery=BatteryConfig(protect_motion=False)))
        gate.arm()
        ctx = SafetyContext(battery_ok=False, front_clearance_cm=100.0,
                            rear_clearance_cm=100.0)
        decision = gate.filter(_move_cmd(), ctx)
        assert decision.approved

    def test_forward_obstacle_below_clearance_vetoes(self) -> None:
        gate = _gate()
        gate.arm()
        ctx = SafetyContext(front_clearance_cm=10.0, rear_clearance_cm=300.0)
        decision = gate.filter(_move_cmd(linear=0.4), ctx)
        assert decision.rejected
        assert "obstacle" in decision.reason

    def test_rear_obstacle_below_clearance_vetoes_reverse(self) -> None:
        gate = _gate()
        gate.arm()
        ctx = SafetyContext(rear_clearance_cm=5.0, front_clearance_cm=300.0)
        decision = gate.filter(_move_cmd(linear=-0.3), ctx)
        assert decision.rejected
        assert "obstacle" in decision.reason

    def test_spin_in_place_allowed_when_laterally_tight_but_no_translation(
        self,
    ) -> None:
        gate = _gate()
        gate.arm()
        ctx = SafetyContext(front_clearance_cm=30.0, rear_clearance_cm=20.0)
        decision = gate.filter(_move_cmd(linear=0.0, angular=0.6), ctx)
        # avg duty == 0 -> no net translation -> pure turn is allowed
        assert decision.approved

    def test_unknown_forward_clearance_blocks_motion(self) -> None:
        gate = _gate()
        gate.arm()
        ctx = SafetyContext(front_clearance_cm=None, rear_clearance_cm=300.0)
        decision = gate.filter(_move_cmd(linear=0.4), ctx)
        assert decision.rejected
        assert "sonar" in decision.reason
        assert decision.command.left_duty == 0
        assert decision.command.brake is True

    def test_unknown_rear_clearance_blocks_reverse(self) -> None:
        gate = _gate()
        gate.arm()
        ctx = SafetyContext(front_clearance_cm=300.0, rear_clearance_cm=None)
        decision = gate.filter(_move_cmd(linear=-0.3), ctx)
        assert decision.rejected
        assert "sonar" in decision.reason

    def test_clearance_above_threshold_does_not_veto(self) -> None:
        gate = _gate()
        gate.arm()
        ctx = SafetyContext(front_clearance_cm=200.0, rear_clearance_cm=200.0)
        decision = gate.filter(_move_cmd(linear=0.4), ctx)
        assert decision.approved

    def test_clearance_below_threshold_vetoes(self) -> None:
        gate = _gate()
        gate.arm()
        ctx = SafetyContext(front_clearance_cm=5.0, rear_clearance_cm=200.0)
        decision = gate.filter(_move_cmd(linear=0.4), ctx)
        assert decision.rejected
        assert "obstacle" in decision.reason


class TestApproval:
    def test_clear_path_forwards_approved(self) -> None:
        gate = _gate()
        gate.arm()
        ctx = SafetyContext(
            battery_ok=True,
            heartbeat_ok=True,
            front_clearance_cm=100.0,
            rear_clearance_cm=100.0,
        )
        decision = gate.filter(_move_cmd(linear=0.4), ctx)
        assert decision.approved
        assert decision.reason == "approved"
        assert decision.command.source == "controller"

    def test_reject_returns_stop_command(self) -> None:
        gate = _gate()
        gate.arm()
        decision = gate.filter(_move_cmd(), SafetyContext(battery_ok=False))
        assert decision.command.left_duty == 0
        assert decision.command.right_duty == 0
        assert decision.command.brake is True
