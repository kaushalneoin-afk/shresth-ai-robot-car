"""Guard rails for scripts/motor_stand_test.py, proven without any hardware.

Every test here answers one question the operator's safety depends on:
- does the harness refuse when the operator did not name the stand?
- does it refuse in a mode that has no drive system?
- can a CLI flag push a duty/speed/time above the configured ceiling?
- does the sequence always end in the final disarm, even on failure?
- does an unreadable value stay UNVERIFIED instead of becoming a number?
- does the simulated run label every number SIMULATED?
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.config.loader import load_hardware_config
from app.config.models import RobotConfig
from app.controllers.registry import build_controllers
from app.core.modes import RobotMode
from app.hardware.factory import build_hardware
from app.safety.models import GateState
from scripts.motor_stand_test import (
    ACK_PHRASE,
    HarnessError,
    StandTestHarness,
    build_step_plan,
    check_refusals,
    clamp_limits,
    main,
    make_observation,
    motion_ceilings,
    parse_args,
)


def _dev_config() -> RobotConfig:
    return RobotConfig(mode="dev")


class TestRefusals:
    def test_missing_ack_refuses_and_names_the_flag(self) -> None:
        reasons = check_refusals(None, RobotMode.DEV, "test", motion_available=True)
        assert reasons, "no-ack must be a refusal"
        assert any(ACK_PHRASE in reason for reason in reasons)

    def test_wrong_ack_phrase_refuses(self) -> None:
        reasons = check_refusals(
            "wheels-are-probably-on-a-stand", RobotMode.DEV, "test",
            motion_available=True,
        )
        assert reasons and ACK_PHRASE in reasons[0]

    def test_vision_only_mode_refuses_and_prints_the_exact_reason(self) -> None:
        reasons = check_refusals(
            ACK_PHRASE, RobotMode.VISION_ONLY, "the --mode CLI flag",
            motion_available=False,
        )
        assert len(reasons) == 1
        assert "vision-only" in reasons[0]
        assert "motion_available=False" in reasons[0]
        assert "the --mode CLI flag" in reasons[0]

    def test_hardware_and_simulated_modes_pass_the_motion_gate(self) -> None:
        assert check_refusals(
            ACK_PHRASE, RobotMode.DEV, "test", motion_available=True
        ) == []
        assert check_refusals(
            ACK_PHRASE, RobotMode.HARDWARE_TEST, "test", motion_available=True
        ) == []

    def test_main_refuses_without_ack_without_touching_any_runtime(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys
    ) -> None:
        def _explode(*args, **kwargs):
            raise AssertionError("main built a runtime despite a guard refusal")

        monkeypatch.setattr("scripts.motor_stand_test.RobotRuntime", _explode)
        out = tmp_path / "result.json"
        assert main(["--mode", "dev", "--out", str(out)]) == 2
        text = capsys.readouterr().out
        assert "REFUSED" in text and ACK_PHRASE in text
        assert json.loads(out.read_text(encoding="utf-8"))["overall"] == "REFUSED"

    def test_main_refuses_vision_only_even_with_the_ack(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys
    ) -> None:
        def _explode(*args, **kwargs):
            raise AssertionError("main built a runtime in a motion-less mode")

        monkeypatch.setattr("scripts.motor_stand_test.RobotRuntime", _explode)
        out = tmp_path / "result.json"
        code = main(
            ["--ack", ACK_PHRASE, "--mode", "vision-only", "--out", str(out)]
        )
        assert code == 2
        text = capsys.readouterr().out
        assert "vision-only" in text and "motion_available" in text


class TestClamps:
    def test_requested_values_above_ceiling_are_clamped_down_not_accepted(
        self,
    ) -> None:
        config = _dev_config()
        clamped, events = clamp_limits(
            config,
            {
                "linear_mps": 99.0,
                "angular_rps": 99.0,
                "pulse_s": 999.0,
                "step_pause_s": 999.0,
            },
        )
        ceilings = motion_ceilings(config)
        assert clamped == {
            "linear_mps": ceilings["linear_mps"],
            "angular_rps": ceilings["angular_rps"],
            "pulse_s": ceilings["pulse_s"],
            "step_pause_s": ceilings["step_pause_s"],
        }
        assert {event["key"] for event in events} == set(ceilings)
        for event in events:
            assert event["requested"] > event["used"] == event["ceiling"]

    def test_narrowing_requests_pass_through_unchanged(self) -> None:
        config = _dev_config()
        requested = {"linear_mps": 0.2, "angular_rps": 0.4, "pulse_s": 1.0}
        clamped, events = clamp_limits(config, requested)
        assert clamped == requested
        assert events == []

    def test_ceilings_come_from_config_not_constants(self) -> None:
        config = _dev_config()
        config.motion.max_forward_speed_mps = 0.42
        config.commands.move_timeout_s = 3.5
        clamped, events = clamp_limits(config, {"linear_mps": 10.0, "pulse_s": 10.0})
        assert clamped["linear_mps"] == 0.42
        assert clamped["pulse_s"] == 3.5
        assert len(events) == 2

    def test_cli_flags_are_parsed_and_defaults_are_config_derived(self) -> None:
        args = parse_args(["--ack", ACK_PHRASE, "--linear-mps", "0.25"])
        assert args.linear_mps == 0.25
        assert args.pulse_s is None  # resolved from config by main(), not a constant


class TestStepPlan:
    def test_the_sequence_is_fixed_ordered_and_ends_in_the_final_disarm(
        self,
    ) -> None:
        steps = build_step_plan()
        assert [step["id"] for step in steps] == [
            "telemetry",
            "arm_gate",
            "forward_pulse",
            "turn_pulse",
            "brake_stop",
            "estop_latch",
            "watchdog_evidence",
            "final_disarm",
        ]
        assert steps[-1]["id"] == "final_disarm"
        for step in steps:
            assert step["operator_view"], "every step must tell the human what to watch"


class TestObservations:
    def test_unreadable_value_is_unverified_never_invented(self) -> None:
        obs = make_observation(None, simulated=True, reason="serial read failed")
        assert obs["value"] is None
        assert obs["verified"] is False
        assert obs["source"] == "UNVERIFIED"
        assert "serial read failed" in obs["reason"]

    def test_simulated_values_are_labelled_simulated(self) -> None:
        obs = make_observation(7800, simulated=True)
        assert obs["source"] == "SIMULATED" and obs["verified"] is True

    def test_real_values_are_labelled_real(self) -> None:
        obs = make_observation(7800, simulated=False)
        assert obs["source"] == "REAL_HARDWARE"


# --------------------------------------------------------------------------- #
# End-to-end against the simulated backends (this IS the hardware-free run)
# --------------------------------------------------------------------------- #


def _simulated_harness(
    tmp_path: Path, echo=None, watchdog_evidence=None, **limit_overrides
) -> StandTestHarness:
    config = _dev_config()
    hardware_config = load_hardware_config()
    hardware = build_hardware(config, hardware_config)
    registry = build_controllers(
        config, hardware_config, hardware, state_dir=tmp_path
    ).start()
    limits = {"linear_mps": 0.2, "angular_rps": 0.4, "pulse_s": 0.3,
              "step_pause_s": 0.0}
    limits.update(limit_overrides)
    harness = StandTestHarness(
        config=config,
        hardware_config=hardware_config,
        hardware=hardware,
        registry=registry,
        mode=RobotMode.DEV,
        mode_source="unit test",
        limits=limits,
        clamp_events=[],
        step_pause_s=limits["step_pause_s"],
        out_path=tmp_path / "stand_result.json",
        watchdog_evidence=watchdog_evidence,
        echo=echo or (lambda _line: None),
    )
    return harness


class TestSimulatedEndToEnd:
    def test_full_sequence_passes_and_every_number_is_simulated(
        self, tmp_path: Path
    ) -> None:
        lines: list[str] = []
        harness = _simulated_harness(tmp_path, echo=lines.append)
        try:
            result = harness.run()
        finally:
            harness.registry.stop()

        assert result["overall"] == "PASS"
        assert result["backend_label"] == "SIMULATED"
        statuses = [step["status"] for step in result["steps"]]
        assert statuses == ["ok"] * 8

        # Every readable numeric value came from the simulated backends.
        for step in result["steps"]:
            for obs in step["observations"].values():
                if isinstance(obs["value"], (int, float)) and obs["verified"]:
                    assert obs["source"] == "SIMULATED"

        by_id = {step["id"]: step for step in result["steps"]}

        arm = by_id["arm_gate"]["observations"]
        assert arm["initial_state"]["value"] == "armed"
        assert arm["before"]["value"] == "disarmed"
        assert arm["after"]["value"] == "armed"

        forward = by_id["forward_pulse"]["observations"]
        assert forward["approved_frames"]["value"]["approved"] >= 1
        assert forward["encoder_movement"]["verified"] is False
        assert "no encoders" in forward["encoder_movement"]["reason"]
        assert forward["encoder_movement"]["source"] == "UNVERIFIED"

        estop = by_id["estop_latch"]["observations"]
        assert estop["gate_state_after_estop"]["value"] == "estop"
        assert estop["next_move_refused"]["value"]["approved"] is False
        assert estop["cleared"]["value"] is True
        assert estop["gate_state_after_clear"]["value"] == "armed"

        # The Pi-side watchdog evidence is not reachable without the full
        # runtime, and the harness says so instead of inventing it.
        watchdog = by_id["watchdog_evidence"]["observations"]
        assert watchdog["pi_watchdog_armed"]["source"] == "UNVERIFIED"
        assert watchdog["pi_heartbeat_send_ok"]["value"] is True

        assert by_id["final_disarm"]["observations"]["gate_state"]["value"] == "disarmed"
        assert harness.registry.motors.gate_state() is GateState.DISARMED
        assert result["final_stopped"] is True
        assert result["final_gate_state"] == "disarmed"

        # The machine-readable file carries the same truth.
        written = json.loads(
            (tmp_path / "stand_result.json").read_text(encoding="utf-8")
        )
        assert written["overall"] == "PASS"
        encoder_obs = next(
            step for step in written["steps"] if step["id"] == "forward_pulse"
        )["observations"]["encoder_movement"]
        assert encoder_obs["verified"] is False

        printed = "\n".join(lines)
        assert "OPERATOR SHOULD SEE" in printed
        assert "ROBOT MEASURED" in printed

    def test_a_motion_failure_still_ends_stopped_and_disarmed(
        self, tmp_path: Path
    ) -> None:
        harness = _simulated_harness(tmp_path)
        registry = harness.registry
        calls: list[float] = []
        original = registry.motors.set_velocity

        def _boom(target, ctx=None):
            calls.append(target.linear_mps)
            raise RuntimeError("simulated link died mid-pulse")

        registry.motors.set_velocity = _boom  # type: ignore[method-assign]
        try:
            result = harness.run()
        finally:
            registry.motors.set_velocity = original  # type: ignore[method-assign]
            registry.stop()

        by_id = {step["id"]: step for step in result["steps"]}
        assert by_id["forward_pulse"]["status"] == "failed"
        assert by_id["turn_pulse"]["status"] == "skipped"
        # Never retried: one pulse attempt, then only the e-step refusal probe.
        assert calls == [0.2, 0.2]
        assert result["overall"] == "FAIL"
        assert result["final_gate_state"] == "disarmed"
        assert by_id["final_disarm"]["status"] == "ok"
        assert registry.motors.gate_state() is GateState.DISARMED

    def test_a_missing_gate_refuses_instead_of_guessing_an_arm_path(
        self, tmp_path: Path
    ) -> None:
        import types

        harness = _simulated_harness(tmp_path)
        real_registry = harness.registry
        try:
            # A motor controller with no gate handle behind it (the shape a
            # disabled backend has) must be a refusal, never an improvised
            # arm path.
            harness.registry = types.SimpleNamespace(
                motors=types.SimpleNamespace(), simulated=True
            )
            with pytest.raises(HarnessError, match="no SafetyGate"):
                harness._gate()
        finally:
            harness.registry = real_registry
            real_registry.stop()
