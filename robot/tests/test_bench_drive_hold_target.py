"""Tests for the unequal-duty target the bench builds for a combined hold."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.config.environment import EnvironmentConfig
from app.core.commands import CommandKind, CommandValidationError
from app.main import RobotRuntime
from app.navigation.models import Waypoint

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "bench_drive_hold.py"


def _load():
    spec = importlib.util.spec_from_file_location("bench_drive_hold", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _runtime():
    return SimpleNamespace(
        config=SimpleNamespace(
            calibration=SimpleNamespace(
                duty_to_speed_slope_mps=0.01, track_width_m=0.19),
            motion=SimpleNamespace(
                max_yaw_deg_s=302.0, max_reverse_speed_mps=1.0,
                max_forward_speed_mps=1.0),
        )
    )


def test_angular_target_splits_duties_unevenly():
    bench = _load()
    target, expected, label = bench._channel_target(
        _runtime(), "both", 60, -0.6, 4.2105263157894735)

    assert round(target.linear_mps, 3) == -0.6
    assert round((target.linear_mps - target.angular_rps * 0.095) / 0.01) == -100
    assert round((target.linear_mps + target.angular_rps * 0.095) / 0.01) == -20
    assert expected == 100
    assert "UNEQUAL" in label


def test_no_angular_keeps_straight_line_and_both_duties_equal():
    bench = _load()
    target, expected, label = bench._channel_target(_runtime(), "both", 60, -0.6)

    assert target.angular_rps == 0.0
    assert expected == 60
    assert label == "REVERSE"


@pytest.fixture
def sequence_runtime(tmp_path):
    runtime = RobotRuntime(env=EnvironmentConfig(state_dir=tmp_path / "state"))
    runtime.config.motion_ready = True
    runtime.start()
    yield runtime
    runtime.shutdown(clean=True, reason="test teardown")


class TestNamedMoveMode:
    """The named-MOVE bench mode must reproduce the shipped production startup."""

    def test_forward_leads_right_then_joins_at_full_duty(
        self, sequence_runtime, monkeypatch, capsys
    ) -> None:
        bench = _load()
        clock = [0.0]
        monkeypatch.setattr(bench.time, "monotonic", lambda: clock[0])
        monkeypatch.setattr(
            bench.time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds),
        )
        assert bench._named_move(sequence_runtime, "forward", 0.05, 20.0) == 0
        out = capsys.readouterr().out
        assert "SIMULATED" in out
        assert "SUBMIT True" in out
        assert "PROFILE_RELEASED" in out
        # LEFT coasts at 0 while RIGHT ramps to the profile duty, then both
        # channels reach the commanded full duty inside the hold window.
        assert "(0, 60)" in out and "(100, 100)" in out
        assert "L= +0 R=" in out
        assert "HALT EVENT" not in out
        assert sequence_runtime.registry.esp32.last_motor == (0, 0, True)

    @pytest.mark.parametrize("direction", ["backward", "left", "right"])
    def test_other_directions_never_arm_the_forward_profile(
        self, sequence_runtime, monkeypatch, capsys, direction
    ) -> None:
        bench = _load()
        clock = [0.0]
        monkeypatch.setattr(bench.time, "monotonic", lambda: clock[0])
        monkeypatch.setattr(
            bench.time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds),
        )
        assert bench._named_move(sequence_runtime, direction, 0.05, 20.0) == 0
        out = capsys.readouterr().out
        assert "SUBMIT True" in out
        assert "startup profile never armed" in out
        assert "HALT EVENT" not in out
        assert sequence_runtime.registry.esp32.last_motor == (0, 0, True)

    def test_named_move_refuses_to_combine_with_a_single_channel(self, monkeypatch) -> None:
        bench = _load()
        monkeypatch.setattr(
            sys, "argv", ["bench_drive_hold.py", "--named-move", "forward",
                          "--channel", "left"])
        with pytest.raises(SystemExit):
            bench._parse_args()


def test_sequence_submits_once_per_side_and_stops(sequence_runtime, monkeypatch, capsys):
    bench = _load()
    clock = [0.0]
    monkeypatch.setattr(bench.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(
        bench.time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds),
    )
    commands = []
    intents = []
    real_submit = sequence_runtime.submit

    def submit(command):
        commands.append(command)
        result = real_submit(command)
        intents.append(dict(sequence_runtime._forward_side_speeds))
        return result

    monkeypatch.setattr(sequence_runtime, "submit", submit)
    assert bench._forward_side_sequence(sequence_runtime, 0.05) == 0
    assert [command.kind for command in commands] == [
        CommandKind.FORWARD_SIDE, CommandKind.FORWARD_SIDE, CommandKind.STOP,
    ]
    assert [command.payload.get("side") for command in commands[:2]] == ["right", "left"]
    assert intents[0]["left"] == 0.0 < intents[0]["right"]
    assert intents[1]["left"] == intents[1]["right"] > 0.0
    assert intents[2] == {"left": 0.0, "right": 0.0}
    assert sequence_runtime.registry.esp32.last_motor == (0, 0, True)
    # The right phase is capped at 1 s and the combined phase runs one hold
    # window, so the bound follows the configured duration instead of a frozen
    # constant that production tuning would silently break.
    assert clock[0] <= 1.0 + sequence_runtime.config.commands.move_duration_s + 0.05
    assert "SIMULATED" in capsys.readouterr().out


def test_sequence_gate_veto_never_submits_second_side(sequence_runtime, monkeypatch):
    bench = _load()
    sequence_runtime.registry.motors.emergency_stop("test", "bench veto")
    commands = []
    real_submit = sequence_runtime.submit

    def submit(command):
        commands.append(command)
        return real_submit(command)

    monkeypatch.setattr(sequence_runtime, "submit", submit)
    assert bench._forward_side_sequence(sequence_runtime, 0.05) == 2
    assert [command.kind for command in commands] == [CommandKind.FORWARD_SIDE, CommandKind.STOP]
    assert sequence_runtime._forward_side_speeds == {"left": 0.0, "right": 0.0}


def test_sequence_refuses_loaded_route_without_motion(sequence_runtime):
    bench = _load()
    sequence_runtime.registry.navigation.route([Waypoint(label="desk", x_m=1.0, y_m=0.0)])
    before = sequence_runtime.registry.esp32.last_motor
    assert bench._forward_side_sequence(sequence_runtime, 0.05) == 2
    assert sequence_runtime.registry.esp32.last_motor == before


def test_full_duty_keeps_lead_in_yaw_limited(sequence_runtime, monkeypatch, capsys):
    bench = _load()
    clock = [0.0]
    monkeypatch.setattr(bench.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(
        bench.time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds),
    )
    targets = []
    real_submit = sequence_runtime.submit

    def submit(command):
        result = real_submit(command)
        if command.kind is CommandKind.FORWARD_SIDE:
            assert result.ok, result.detail
            targets.append((command.payload, sequence_runtime._move_hold))
        return result

    monkeypatch.setattr(sequence_runtime, "submit", submit)
    assert bench._forward_side_sequence(sequence_runtime, 0.05, combined_duty=100) == 0
    assert len(targets) == 3
    assert targets[0][0]["side"] == "right"
    assert targets[0][0]["speed_mps"] == pytest.approx(
        sequence_runtime.validator.max_angular_rps()
        * sequence_runtime.config.calibration.track_width_m,
    )
    assert targets[1][0] == {"side": "left", "enabled": True, "speed_mps": 1.0}
    assert targets[2][0] == {"side": "right", "enabled": True, "speed_mps": 1.0}
    assert targets[2][1].linear_mps == 1.0
    assert targets[2][1].angular_rps == 0.0
    assert all(abs(target.angular_rps) <= sequence_runtime.validator.max_angular_rps()
               for _, target in targets)
    assert "chassis (100, 100, False)" in capsys.readouterr().out
    assert sequence_runtime.registry.esp32.last_motor == (0, 0, True)


@pytest.mark.parametrize("duty", [0, -100, 101])
def test_full_duty_out_of_range_never_sends_motion(sequence_runtime, duty):
    bench = _load()
    before = sequence_runtime.registry.esp32.last_motor
    assert bench._forward_side_sequence(sequence_runtime, 0.05, combined_duty=duty) == 2
    assert sequence_runtime.registry.esp32.last_motor == before


def test_full_duty_respects_lower_forward_ceiling(sequence_runtime):
    bench = _load()
    sequence_runtime.config.motion.max_forward_speed_mps = 0.9
    before = sequence_runtime.registry.esp32.last_motor
    with pytest.raises(CommandValidationError, match="forward limit"):
        bench._forward_side_sequence(sequence_runtime, 0.05, combined_duty=100)
    assert sequence_runtime.registry.esp32.last_motor == before
