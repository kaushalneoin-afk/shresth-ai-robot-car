"""Tests for autonomous roaming navigation engine and duty calculations.

Verifies:
1. All front clear -> cruise forward at cruise duty (~50%).
2. Front center obstacle with clear flanks -> turns toward clearest flank at high duty (~55%).
3. Front center obstacle with left clear and right blocked -> turns left.
4. Dead end (front & flanks blocked, rear clear) -> reverses away from obstacle.
5. Post-reverse recovery -> executes 180° U-turn escape.
6. All directions blocked -> safe STOPPED state.
7. Motion limits allow 55% turning and reverse duties through DeterministicMotionController.
"""

from __future__ import annotations

from app.config.loader import load_robot_config
from app.config.models import RoamingConfig
from app.hardware.base import DistanceSample, UltrasonicScan
from app.navigation.roaming import RoamingEngine, RoamingState
from app.safety.controller import DeterministicMotionController
from app.safety.models import LinearAngular


def _scan(
    fl: float | None = 200.0,
    fc: float | None = 200.0,
    fr: float | None = 200.0,
    rr: float | None = 200.0,
) -> UltrasonicScan:
    samples = {
        "front_left": DistanceSample("front_left", -45.0, fl, fl is not None),
        "front_center": DistanceSample("front_center", 0.0, fc, fc is not None),
        "front_right": DistanceSample("front_right", 45.0, fr, fr is not None),
        "rear": DistanceSample("rear", 180.0, rr, rr is not None),
    }
    return UltrasonicScan(samples=samples, simulated=True)


class TestRoamingDecisions:
    def setup_method(self) -> None:
        self.config = load_robot_config()
        self.rc = RoamingConfig(
            enabled=True,
            cruise_speed_mps=0.5,
            turn_speed_rps=5.8,
            reverse_speed_mps=0.55,
            clear_clearance_cm=40.0,
            warning_clearance_cm=25.0,
            critical_clearance_cm=16.0,
            turn_duration_s=1.5,
            reverse_duration_s=1.2,
            uturn_duration_s=2.0,
        )
        self.engine = RoamingEngine(self.config, self.rc)
        self.engine.activate()

    def test_all_clear_moves_forward(self) -> None:
        scan = _scan(150.0, 150.0, 150.0, 150.0)
        dec = self.engine.decide(scan, now=10.0)
        assert dec.state == RoamingState.MOVING_FORWARD
        assert dec.target.linear_mps == 0.5
        assert dec.target.angular_rps == 0.0

    def test_obstacle_ahead_turns_to_clearest_flank_right(self) -> None:
        # Front center blocked at 32cm, left=93cm, right=102cm (live bench log scenario)
        scan = _scan(fl=93.0, fc=32.0, fr=102.0, rr=85.0)
        dec = self.engine.decide(scan, now=10.0)
        # Should transition: SCANNING -> EVALUATING_PATH
        assert dec.state == RoamingState.EVALUATING_PATH

        # Next tick in EVALUATING_PATH: right flank (102cm) is larger than left (93cm)
        dec2 = self.engine.decide(scan, now=10.1)
        assert dec2.state == RoamingState.TURNING
        assert dec2.target.linear_mps == 0.0
        assert dec2.target.angular_rps == -5.8  # Turn Right toward 102cm
        assert "right" in dec2.reason

    def test_obstacle_ahead_turns_left_when_right_blocked(self) -> None:
        # Front center blocked at 28cm, left=100cm, right=15cm
        scan = _scan(fl=100.0, fc=28.0, fr=15.0, rr=90.0)
        self.engine.decide(scan, now=10.0)
        dec = self.engine.decide(scan, now=10.1)
        assert dec.state == RoamingState.TURNING
        assert dec.target.linear_mps == 0.0
        assert dec.target.angular_rps == 5.8  # Turn Left toward 100cm
        assert "left" in dec.reason

    def test_dead_end_reverses_then_uturns(self) -> None:
        # All front & flanks blocked, rear wide clear
        scan = _scan(fl=18.0, fc=18.0, fr=18.0, rr=100.0)
        self.engine.decide(scan, now=10.0)
        dec_rev = self.engine.decide(scan, now=10.1)
        # First recovery maneuver: REVERSE away
        assert dec_rev.state == RoamingState.RECOVERING
        assert dec_rev.target.linear_mps == -0.55
        assert dec_rev.target.angular_rps == 0.0

        # After reverse duration expires (now = 10.1 + 1.3 = 11.4), seamless 180° U-turn!
        dec_uturn = self.engine.decide(scan, now=11.4)
        assert dec_uturn.state == RoamingState.UTURN
        assert dec_uturn.target.linear_mps == 0.0
        assert abs(dec_uturn.target.angular_rps) == 5.8
        assert "U-turn" in dec_uturn.reason

    def test_moving_forward_instant_reverse_when_front_busy_and_rear_clear(self) -> None:
        # Robot cruising forward
        scan_clear = _scan(150.0, 150.0, 150.0, 150.0)
        dec_fwd = self.engine.decide(scan_clear, now=10.0)
        assert dec_fwd.state == RoamingState.MOVING_FORWARD

        # Obstacle placed directly in front (fc=22cm, rear=100cm clear)
        scan_blocked = _scan(fl=30.0, fc=22.0, fr=30.0, rr=100.0)
        dec_instant = self.engine.decide(scan_blocked, now=10.1)

        # Instant reflex: skip intermediate zero-motion stop, reverse immediately!
        assert dec_instant.state == RoamingState.RECOVERING
        assert dec_instant.target.linear_mps == -0.55
        assert dec_instant.target.angular_rps == 0.0
        assert "instant reverse" in dec_instant.reason

    def test_reversing_until_front_clears_then_seamless_turn(self) -> None:
        # Establish reversing state
        scan_clear = _scan(150.0, 150.0, 150.0, 150.0)
        self.engine.decide(scan_clear, now=10.0)
        scan_blocked = _scan(fl=25.0, fc=20.0, fr=25.0, rr=90.0)
        self.engine.decide(scan_blocked, now=10.1)
        assert self.engine.ctx.state == RoamingState.RECOVERING

        # Reversing continues while front is obstructed
        dec_rev2 = self.engine.decide(scan_blocked, now=10.2)
        assert dec_rev2.state == RoamingState.RECOVERING

        # Front clears: object cleared, right flank is more open (right=80cm, left=45cm)
        scan_cleared = _scan(fl=45.0, fc=60.0, fr=80.0, rr=85.0)
        dec_turn = self.engine.decide(scan_cleared, now=10.4)

        # Seamless transition directly to turning right without stopping or braking!
        assert dec_turn.state == RoamingState.TURNING
        assert dec_turn.target.linear_mps == 0.0
        assert dec_turn.target.angular_rps == -5.8  # Turn right toward 80cm
        assert "without braking" in dec_turn.reason

    def test_turning_seamless_transition_to_forward_cruise(self) -> None:
        # Robot in turning state
        self.engine.ctx.state = RoamingState.TURNING
        self.engine.ctx.maneuver_started_at = 10.0
        self.engine.ctx.last_turn_direction = "right"

        # After heading change (elapsed=0.5s) and all front sensors clear:
        scan_all_clear = _scan(fl=120.0, fc=150.0, fr=120.0, rr=85.0)
        dec = self.engine.decide(scan_all_clear, now=10.5)

        # Seamless transition into forward cruise without stopping!
        assert dec.state == RoamingState.MOVING_FORWARD
        assert dec.target.linear_mps == 0.5
        assert dec.target.angular_rps == 0.0
        assert "seamless cruise forward" in dec.reason

    def test_all_blocked_safely_stops(self) -> None:
        # All directions blocked
        scan = _scan(fl=10.0, fc=10.0, fr=10.0, rr=10.0)
        self.engine.decide(scan, now=10.0)
        dec = self.engine.decide(scan, now=10.1)
        assert dec.state == RoamingState.STOPPED
        assert dec.target.linear_mps == 0.0
        assert dec.target.angular_rps == 0.0


class TestDutyCalculations:
    def test_turning_duty_exceeds_stiction_threshold(self) -> None:
        config = load_robot_config()
        controller = DeterministicMotionController(config.motion, config.calibration)
        # Pure turn at 5.8 rad/s
        target = LinearAngular(linear_mps=0.0, angular_rps=5.8)
        # Compute duties after settling (dt=0.1)
        cmd = controller.compute(target, dt=0.5)
        # Differential: track_half=0.095, slope=0.01 -> duty ~ 55
        assert abs(cmd.left_duty) >= 50
        assert abs(cmd.right_duty) >= 50
        assert cmd.left_duty == -cmd.right_duty

    def test_reverse_duty_exceeds_stiction_threshold(self) -> None:
        config = load_robot_config()
        controller = DeterministicMotionController(config.motion, config.calibration)
        # Reverse at 0.55 m/s
        target = LinearAngular(linear_mps=-0.55, angular_rps=0.0)
        cmd = controller.compute(target, dt=0.5)
        assert cmd.left_duty <= -50
        assert cmd.right_duty <= -50

    def test_dart_voice_trigger_parsing(self) -> None:
        from app.main import RobotRuntime

        # Test activations
        for phrase in (
            "dart", "hey dart", "dart start", "start dart", "dart drive", "dart go",
            "डार्ट", "डार्ट शुरू",
            # "goal" / "go" phonetic variants
            "goal", "that goal", "by goalie", "by goalie and", "go", "chalo",
        ):
            res = RobotRuntime._parse_roaming_command(None, phrase)
            assert res is not None, f"Failed to parse '{phrase}'"
            active, reason = res
            assert active is True, f"Expected activate for '{phrase}'"

        # Directional commands without explicit roam keywords should not trigger autodrive
        for phrase in ("go left", "go right", "go back"):
            assert RobotRuntime._parse_roaming_command(None, phrase) is None

        # Test deactivations
        for phrase in ("dart stop", "stop dart", "dart halt", "डार्ट रोक", "डार्ट रोको", "डार्ट बंद"):
            res = RobotRuntime._parse_roaming_command(None, phrase)
            assert res is not None, f"Failed to parse '{phrase}'"
            active, reason = res
            assert active is False, f"Expected deactivate for '{phrase}'"

        # Non-roaming phrases return None
        for phrase in ("hello", "what is your battery", "look forward", "status"):
            assert RobotRuntime._parse_roaming_command(None, phrase) is None

    def test_instant_stop_voice_parsing(self) -> None:
        from app.core.commands import CommandKind
        from app.main import RobotRuntime
        from app.voice import CommandParser

        # Test CommandParser.parse directly for stop commands
        stop_phrases = (
            "stop", "stops", "halt", "abort", "cancel",
            "ruko", "roko", "ruk", "rok", "band", "bas",
            "रुको", "रुक", "रुक जाओ", "रुकिए",
            "रोको", "रोक", "रोक दो",
            "बंद", "बंद करो", "बस", "बस करो",
        )
        for phrase in stop_phrases:
            parsed = CommandParser.parse(phrase)
            assert parsed is not None, f"CommandParser failed on {phrase!r}"
            assert parsed.kind is CommandKind.STOP, f"Expected STOP kind for {phrase!r}"
            assert RobotRuntime._is_stop_utterance(phrase, parsed) is True

        # Test RobotRuntime._is_stop_utterance with parsed=None (raw fallback)
        for phrase in (
            "stop", "dart stop", "stop dart", "shresth stop", "stop driving",
            "ruko", "roko", "ruk jao", "rok do",
            "रुको", "रुक जाओ", "रोको", "रोक दो", "डार्ट रोक", "बंद करो",
        ):
            assert RobotRuntime._is_stop_utterance(phrase, None) is True, (
                f"Failed raw match for {phrase!r}"
            )

        # Test non-stop phrases do not trigger stop
        for phrase in ("dart", "forward", "look ahead", "what is the battery"):
            assert RobotRuntime._is_stop_utterance(phrase, None) is False, (
                f"False positive stop on {phrase!r}"
            )


