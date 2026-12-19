"""Stand test: one fixed, observable sequence through the REAL production chain.

This is the "today, on the stand" harness. It drives every wheel command
through the same path production uses —

    CommandValidator -> MotorController (velocity target)
      -> DeterministicMotionController -> SafetyGate -> protocol encode
      -> the ESP32 link the factory/registry built

— and never touches the serial transport itself. There is no raw duty or
raw frame path in this file (tests/test_script_motor_hygiene.py enforces
that repository-wide), and motion is commanded only as `LinearAngular`
velocity targets handed to the controller the registry hands out.

Guards (all of them refuse with the exact reason, never a guess):
- refuses unless `--ack WHEELS_ON_STAND` is passed verbatim: the operator
  must name the physical setup (wheels OFF the ground, on a stand) before
  any motion leaves the Pi;
- refuses if the resolved mode's `motion_available` is False (vision-only),
  printing which source (CLI flag > $ROBOT_MODE > config file) picked it;
- every limit (speed, yaw, pulse duration, sonar wait, loop cadence,
  heartbeat budget, gate ceilings, pins, port) is read from
  configs/robot.default.yaml and configs/hardware.yaml through the loader.
  CLI flags may only NARROW a configured value; anything above the ceiling
  is clamped down and the clamp is reported;
- battery voltage is advisory only (the GPIO9 divider is known-unreliable;
  see docs/HARDWARE_BASELINE.md): it is recorded, labelled, and never
  trusted here beyond what the gate itself does;
- there are no encoders in this build ("no motion feedback anywhere",
  docs/HARDWARE_BASELINE.md). Encoder readback is therefore reported as
  UNVERIFIED every time; commanded duty and the ESP32 frame echo/ACK are
  the only evidence, and the operator's eyes close the loop.

Safety guarantees:
- ALWAYS leaves the robot stopped and the gate DISARMED at the end,
  including on any exception or Ctrl-C;
- never retries a motion command after a failure: a gate refusal, a link
  error or any exception stops the motion sequence (remaining motion steps
  are marked skipped; stop/e-stop/watchdog/disarm still run).

Truthfulness:
- every number written to the result JSON carries a source label:
  `SIMULATED` (dev/simulation backends — how this script is unit-tested on
  the Windows dev host), `REAL_HARDWARE` (hardware-test on the Pi), or
  `UNVERIFIED` (could not be read; the value is absent, never invented);
- if hardware-test cannot start (host or device absent), the script prints
  the exact refusal and exits; it does NOT silently substitute simulation
  into a hardware run. Run `--mode simulation` to exercise the chain
  against simulated backends explicitly.

Usage (dev host, fully simulated):
    python scripts/motor_stand_test.py --mode simulation --ack WHEELS_ON_STAND

Usage (Pi, real chassis on a STAND, merged service stopped):
    ROBOT_MODE=hardware-test PIEBOT_UART_PORT=/dev/esp32 \
        python3 scripts/motor_stand_test.py --ack WHEELS_ON_STAND
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from app.communication.protocol import DiagCommand, StatusFlags  # noqa: E402
from app.config.loader import (  # noqa: E402
    load_hardware_config,
    load_robot_config,
    resolve_state_dir,
)
from app.config.models import HardwareConfig, RobotConfig  # noqa: E402
from app.controllers.registry import ControllerRegistry  # noqa: E402
from app.core.commands import CommandValidator, RobotCommand  # noqa: E402
from app.core.modes import RobotMode, resolve_mode  # noqa: E402
from app.hardware.factory import HardwareBundle  # noqa: E402
from app.main import RobotRuntime, blocking_faults  # noqa: E402
from app.safety.models import GateState, LinearAngular  # noqa: E402

ACK_PHRASE = "WHEELS_ON_STAND"

ENCODER_ABSENT_REASON = (
    "no encoders or motion feedback exist in this build (docs/HARDWARE_BASELINE.md); "
    "commanded duty and the ESP32 frame echo are the only evidence, "
    "the operator's eyes close the loop"
)

SOURCE_SIMULATED = "SIMULATED"
SOURCE_REAL = "REAL_HARDWARE"
SOURCE_UNVERIFIED = "UNVERIFIED"

_MOTION_STEP_IDS = ("forward_pulse", "turn_pulse")


class HarnessError(RuntimeError):
    """The harness cannot proceed on this registry (no gate, no link, ...)."""


# --------------------------------------------------------------------------- #
# Pure guard rails (unit-tested without hardware)
# --------------------------------------------------------------------------- #


STEP_PLAN: tuple[dict[str, str], ...] = (
    {
        "id": "telemetry",
        "title": "read-only telemetry",
        "operator_view": "Nothing moves. Watch that the wheels stay still while "
                         "the robot reads battery, sonar, encoder state and gate "
                         "state off the chain.",
    },
    {
        "id": "arm_gate",
        "title": "arm the safety gate",
        "operator_view": "Nothing moves. Arming only opens the gate; it is not a "
                         "motion command. Confirm the printed state change.",
    },
    {
        "id": "forward_pulse",
        "title": "short bounded forward pulse",
        "operator_view": "BOTH WHEELS should turn forward briefly, then stop. "
                         "If anything moves when this prints, reach for the "
                         "e-stop button.",
    },
    {
        "id": "turn_pulse",
        "title": "short bounded turn pulse",
        "operator_view": "The chassis should pivot in place (one wheel back, one "
                         "forward) briefly, then stop.",
    },
    {
        "id": "brake_stop",
        "title": "brake / stop behaviour",
        "operator_view": "Wheels must hold still (active brake). Verify they do "
                         "not coast.",
    },
    {
        "id": "estop_latch",
        "title": "e-stop, refusal proof, explicit clear",
        "operator_view": "The robot e-stops itself, proves the latched gate "
                         "refuses the next move, then clears the latch "
                         "explicitly (ESP32 RESET first, Pi gate second).",
    },
    {
        "id": "watchdog_evidence",
        "title": "heartbeat / watchdog evidence",
        "operator_view": "Nothing moves. The harness reports what the ESP32 saw "
                         "(last heartbeat, watchdog flag, counters) and whether "
                         "the Pi-side watchdog armed.",
    },
    {
        "id": "final_disarm",
        "title": "final disarm",
        "operator_view": "Nothing moves. The gate ends DISARMED and the robot "
                         "ends stopped; that is the state it must ship back in.",
    },
)


def build_step_plan() -> list[dict[str, str]]:
    """The fixed ordered sequence. The last step is always the final disarm."""
    return [dict(step) for step in STEP_PLAN]


def check_refusals(
    ack: str | None,
    mode: RobotMode,
    mode_source: str,
    motion_available: bool,
) -> list[str]:
    """Every guard-rail refusal as an exact sentence. Empty list means allowed."""
    reasons: list[str] = []
    if ack != ACK_PHRASE:
        reasons.append(
            f"no acknowledgement of the physical setup: this test moves the wheels, "
            f"so pass --ack {ACK_PHRASE} (verbatim) to confirm the chassis is on a "
            f"stand with the wheels OFF the ground. "
            f"(got: {ack!r})"
        )
    if not motion_available:
        reasons.append(
            f"mode '{mode.value}' (resolved from {mode_source}) has "
            f"motion_available=False: this mode has no drive system to test, so "
            f"a stand test cannot run in it"
        )
    return reasons


def motion_ceilings(config: RobotConfig) -> dict[str, float]:
    """The configured ceilings a CLI flag may narrow but never raise."""
    return {
        "linear_mps": float(config.motion.max_forward_speed_mps),
        "angular_rps": math.radians(float(config.motion.max_yaw_deg_s)),
        "pulse_s": float(config.commands.move_timeout_s),
        "step_pause_s": float(config.commands.default_timeout_s),
    }


def clamp_limits(
    config: RobotConfig, requested: dict[str, float]
) -> tuple[dict[str, float], list[dict[str, float]]]:
    """Clamp every requested value down to its configured ceiling.

    Returns (clamped, clamp_events). A requested value above the ceiling is
    never accepted: it is reduced and the reduction is reported.
    """
    ceilings = motion_ceilings(config)
    clamped: dict[str, float] = {}
    events: list[dict[str, float]] = []
    for key, requested_value in requested.items():
        ceiling = ceilings.get(key)
        value = abs(float(requested_value))
        if ceiling is not None and value > ceiling:
            events.append(
                {"key": key, "requested": value, "ceiling": ceiling, "used": ceiling}
            )
            value = ceiling
        clamped[key] = value
    return clamped, events


def make_observation(
    value: Any,
    *,
    simulated: bool,
    reason: str | None = None,
    source: str | None = None,
) -> dict[str, Any]:
    """One measured value with an honest label. None never becomes a number."""
    if value is None:
        return {
            "value": None,
            "verified": False,
            "source": SOURCE_UNVERIFIED,
            "reason": reason or "value could not be read; not fabricated",
        }
    return {
        "value": value,
        "verified": True,
        "source": source or (SOURCE_SIMULATED if simulated else SOURCE_REAL),
        "reason": reason or "",
    }


def resolve_mode_and_source(
    cli_mode: str | None, uart_port: str, config_mode: str
) -> tuple[RobotMode, str]:
    """Precedence (CLI flag > $ROBOT_MODE > config file) with the source named."""
    if cli_mode:
        return resolve_mode(cli_mode, esp32_path=uart_port), "the --mode CLI flag"
    if os.environ.get("ROBOT_MODE"):
        return resolve_mode(None, esp32_path=uart_port), "the $ROBOT_MODE environment"
    return resolve_mode(config_mode, esp32_path=uart_port), "configs/robot.default.yaml"


# --------------------------------------------------------------------------- #
# The harness
# --------------------------------------------------------------------------- #


class StandTestHarness:
    """Runs STEP_PLAN against a wired ControllerRegistry and records the truth."""

    def __init__(
        self,
        *,
        config: RobotConfig,
        hardware_config: HardwareConfig,
        hardware: HardwareBundle,
        registry: ControllerRegistry,
        mode: RobotMode,
        mode_source: str,
        limits: dict[str, float],
        clamp_events: list[dict[str, float]],
        step_pause_s: float,
        out_path: Path,
        watchdog_evidence: Callable[[], bool] | None = None,
        tick: Callable[[float], None] | None = None,
        echo: Callable[[str], None] = print,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self.config = config
        self.hardware_config = hardware_config
        self.hardware = hardware
        self.registry = registry
        self.mode = mode
        self.mode_source = mode_source
        self.limits = limits
        self.clamp_events = clamp_events
        self.step_pause_s = step_pause_s
        self.out_path = out_path
        self.watchdog_evidence = watchdog_evidence
        # When the full runtime is present, waits ride `runtime.tick()` so the
        # heartbeat watchdog arms and feeds exactly like production. Without it
        # (unit tests over a bare registry) the harness only sleeps.
        self.tick = tick
        self.echo = echo
        self._sleep = sleep
        self._monotonic = monotonic
        self.simulated = bool(registry.simulated)
        # Loop cadence and sonar-wait budget come from config, never constants.
        # Each velocity call feeds the heartbeat through the controller's own
        # context provider, so the cadence rides the faster of the two configured
        # intervals; the ESP32-side watchdog stays satisfied regardless.
        self.loop_period_s = max(
            0.01,
            min(config.esp32.heartbeat_interval_s, config.ultrasonic.sample_interval_s),
        )
        self.sonar_wait_s = config.commands.default_timeout_s
        self.backend_label = SOURCE_SIMULATED if self.simulated else SOURCE_REAL
        self._motion_blocked = False
        self._aborted = False
        self._crash: str | None = None

    # -- plumbing ---------------------------------------------------------- #

    def _obs(
        self, value: Any, reason: str | None = None, source: str | None = None
    ) -> dict[str, Any]:
        return make_observation(
            value, simulated=self.simulated, reason=reason, source=source
        )

    def _gate(self):
        service = getattr(self.registry.motors, "service", None)
        gate = getattr(service, "gate", None) if service is not None else None
        if gate is None:
            raise HarnessError(
                "the motor controller handed out by the registry exposes no "
                "SafetyGate to arm (motion-disabled backend?); refusing to guess "
                "at an arm path"
            )
        return gate

    def _link(self):
        link = getattr(self.registry.esp32, "link", None)
        if link is None:
            raise HarnessError("the esp32 controller holds no link client")
        return link

    def _safe(self, read: Callable[[], Any]) -> tuple[Any, str | None]:
        try:
            return read(), None
        except Exception as exc:  # noqa: BLE001 - unreadable is reported, not faked
            return None, f"{type(exc).__name__}: {exc}"

    def _advance(self, seconds: float) -> None:
        """Wait like production: through the runtime tick when one is wired."""
        if self.tick is not None:
            self.tick(seconds)
        else:
            self._sleep(seconds)

    def _motor_state_obs(self) -> dict[str, Any]:
        state, error = self._safe(self.hardware.motors.state)
        if state is None:
            return self._obs(None, error or "motor backend gave no state")
        return self._obs(
            {
                "left_duty": state.left_duty,
                "right_duty": state.right_duty,
                "brake": state.brake,
            },
            reason=error or "",
        )

    def _esp32_last_frame_obs(self) -> dict[str, Any]:
        last, error = self._safe(lambda: self.registry.esp32.last_motor)
        if last is None:
            return self._obs(
                None,
                error
                or "the ESP32 did not report the last motor frame it accepted "
                   "(no readback on this link); UNVERIFIED, not zero",
            )
        left, right, brake = last
        return self._obs({"left_duty": left, "right_duty": right, "brake": brake})

    def _status_flags(self) -> tuple[int | None, int | None, str | None]:
        try:
            flags, uptime = self._link().read_status()
            return flags, uptime, None
        except Exception as exc:  # noqa: BLE001
            return None, None, f"{type(exc).__name__}: {exc}"

    # -- the sequence ------------------------------------------------------- #

    def run(self) -> dict[str, Any]:
        record: dict[str, Any] = {
            "tool": "motor_stand_test",
            "schema_version": 1,
            "started_at": datetime.now(timezone.utc).isoformat(),
            "finished_at": None,
            "mode": self.mode.value,
            "mode_source": self.mode_source,
            "acknowledgement": ACK_PHRASE,
            "backend_label": self.backend_label,
            "uart_port": self.hardware_config.controller.uart_port,
            "config_ceilings": motion_ceilings(self.config),
            "clamped_limits": self.clamp_events,
            "battery_advisory": not self.config.battery.protect_motion,
            "steps": [],
            "overall": None,
            "aborted": False,
            "crash": None,
            "cleanup_notes": [],
            "final_gate_state": None,
            "final_stopped": False,
        }
        handlers = {
            "telemetry": self._step_telemetry,
            "arm_gate": self._step_arm_gate,
            "forward_pulse": self._step_forward_pulse,
            "turn_pulse": self._step_turn_pulse,
            "brake_stop": self._step_brake_stop,
            "estop_latch": self._step_estop_latch,
            "watchdog_evidence": self._step_watchdog_evidence,
            "final_disarm": self._step_final_disarm,
        }
        try:
            for index, step in enumerate(build_step_plan(), start=1):
                step_record = {
                    "index": index,
                    "id": step["id"],
                    "title": step["title"],
                    "operator_view": step["operator_view"],
                    "status": "ok",
                    "observations": {},
                    "error": None,
                }
                record["steps"].append(step_record)
                if self._motion_blocked and step["id"] in _MOTION_STEP_IDS:
                    step_record["status"] = "skipped"
                    step_record["error"] = (
                        "an earlier motion step failed; motion is never retried"
                    )
                    self._emit_step(step_record)
                    continue
                self._emit_header(step_record)
                try:
                    handlers[step["id"]](step_record)
                except KeyboardInterrupt:
                    step_record["status"] = "aborted"
                    raise
                except Exception as exc:  # noqa: BLE001 - report, never retry motion
                    step_record["status"] = "failed"
                    step_record["error"] = f"{type(exc).__name__}: {exc}"
                    if step["id"] in _MOTION_STEP_IDS or step["id"] == "arm_gate":
                        self._motion_blocked = True
                self._emit_step(step_record)
                if step["id"] != build_step_plan()[-1]["id"] and self.step_pause_s > 0:
                    self._advance(self.step_pause_s)
        except KeyboardInterrupt:
            self._aborted = True
            self.echo("!! Ctrl-C: aborting; running the stop/disarm cleanup now")
        except Exception as exc:  # noqa: BLE001 - the cleanup must still run
            self._crash = f"{type(exc).__name__}: {exc}"
        finally:
            self._cleanup(record)
        statuses = {step["status"] for step in record["steps"]}
        if self._aborted or "aborted" in statuses:
            record["overall"] = "ABORTED"
        elif self._crash or statuses - {"ok"}:
            record["overall"] = "FAIL"
        else:
            record["overall"] = "PASS"
        record["finished_at"] = datetime.now(timezone.utc).isoformat()
        self.write_result(record)
        return record

    # -- individual steps ---------------------------------------------------- #

    def _step_telemetry(self, record: dict[str, Any]) -> None:
        obs = record["observations"]
        mv, err = self._safe(self.registry.battery.read_mv)
        obs["battery_mv"] = self._obs(
            mv, err or self._battery_note(mv)
        )
        scan, scan_error = self._safe(self.registry.ultrasonic.scan)
        if scan is None:
            obs["sonar_cm"] = self._obs(None, scan_error or "no sonar scan returned")
            obs["front_clearance_cm"] = self._obs(None, "scan failed")
            obs["rear_clearance_cm"] = self._obs(None, "scan failed")
        else:
            obs["sonar_cm"] = self._obs(
                {label: sample.distance_cm for label, sample in scan.samples.items()},
                scan_error,
            )
            obs["front_clearance_cm"] = self._obs(scan.front_clearance_cm())
            obs["rear_clearance_cm"] = self._obs(scan.rear_clearance_cm())
        obs["encoder_movement"] = self._obs(None, ENCODER_ABSENT_REASON)
        obs["motor_backend_state"] = self._motor_state_obs()
        obs["gate_state"] = self._obs(self.registry.motors.gate_state().value)
        ping, ping_error = self._safe(self.registry.esp32.ping)
        obs["esp32_ping"] = self._obs(ping, ping_error)

    def _battery_note(self, mv: int | None) -> str:
        cfg = self.config.battery
        if mv is None:
            return "battery unreadable (advisory path)"
        notes = []
        if not cfg.protect_motion:
            notes.append("battery is ADVISORY only (protect_motion=false)")
        if mv < cfg.plausible_min_mv or mv > cfg.plausible_max_mv:
            notes.append(
                f"outside plausible window {cfg.plausible_min_mv}..{cfg.plausible_max_mv} "
                "mV — the GPIO9 sense path is known-unreliable, trust the external meter"
            )
        return "; ".join(notes)

    def _step_arm_gate(self, record: dict[str, Any]) -> None:
        gate = self._gate()
        obs = record["observations"]
        initial = gate.state.value
        if gate.state is GateState.ARMED:
            gate.disarm("stand test always starts from a known disarmed state")
        obs["initial_state"] = self._obs(initial)
        obs["before"] = self._obs(gate.state.value)
        gate.arm()
        obs["after"] = self._obs(gate.state.value)
        if obs["after"]["value"] != GateState.ARMED.value:
            raise HarnessError(f"gate did not arm: state is {gate.state.value}")

    def _step_forward_pulse(self, record: dict[str, Any]) -> None:
        self._pulse(
            record,
            LinearAngular(linear_mps=self.limits["linear_mps"], angular_rps=0.0),
            expect="BOTH WHEELS turning forward briefly, then stopping",
        )

    def _step_turn_pulse(self, record: dict[str, Any]) -> None:
        self._pulse(
            record,
            LinearAngular(linear_mps=0.0, angular_rps=self.limits["angular_rps"]),
            expect="pivot in place: one wheel forward, the other back, then stop",
        )

    def _wait_sonar_ready(self) -> dict[str, Any]:
        """Bounded wait for a known front clearance; the gate refuses unknowns."""
        start = self._monotonic()
        deadline = start + self.sonar_wait_s
        while True:
            scan, error = self._safe(self.registry.ultrasonic.scan)
            clearance = None if scan is None else scan.front_clearance_cm()
            if clearance is not None:
                return {"ready": True, "clearance_cm": clearance,
                        "waited_s": round(self._monotonic() - start, 2),
                        "error": error}
            if self._monotonic() >= deadline:
                return {"ready": False, "clearance_cm": None,
                        "waited_s": round(self._monotonic() - start, 2),
                        "error": error or "front clearance stayed unknown"}
            self._advance(self.loop_period_s)

    def _pulse(self, record: dict[str, Any], target: LinearAngular, *, expect: str) -> None:
        obs = record["observations"]
        obs["target"] = self._obs(
            {"linear_mps": target.linear_mps, "angular_rps": target.angular_rps},
            source="TARGET",
        )
        if target.linear_mps > 0:
            sonar = self._wait_sonar_ready()
            obs["sonar_ready"] = self._obs(
                sonar, None if sonar["ready"] else f"sonar not ready: {sonar['error']}"
            )
            if not sonar["ready"]:
                raise HarnessError(
                    f"front clearance stayed unknown for {self.sonar_wait_s:.1f}s; "
                    "the gate would only refuse — not moving, not retrying"
                )
        # The production validator runs over every velocity the same way
        # RobotRuntime.submit() does; a target it refuses is a hard error here.
        validator = CommandValidator(self.config)
        validated = validator.validate(RobotCommand.move(
            linear_mps=target.linear_mps, angular_rps=target.angular_rps
        ))
        velocity = LinearAngular(
            linear_mps=float(validated.payload["linear_mps"]),
            angular_rps=float(validated.payload["angular_rps"]),
        )
        iterations = max(1, round(self.limits["pulse_s"] / self.loop_period_s))
        approved = 0
        last_decision = None
        for _ in range(iterations):
            decision = self.registry.motors.set_velocity(velocity)
            if decision.approved:
                approved += 1
                last_decision = decision
            else:
                obs["gate_refusal"] = self._obs(
                    {"reason": decision.reason, "gate_state": decision.state.value},
                    "the safety gate refused this motion; aborting the pulse, "
                    "never retrying",
                )
                self.registry.motors.stop()
                raise HarnessError(f"gate refused motion: {decision.reason}")
            self._advance(self.loop_period_s)
        self.registry.motors.stop()
        commanded = (
            None
            if last_decision is None
            else {
                "left_duty": last_decision.command.left_duty,
                "right_duty": last_decision.command.right_duty,
                "brake": last_decision.command.brake,
            }
        )
        obs["approved_frames"] = self._obs({"approved": approved, "of": iterations})
        obs["last_commanded_duties"] = self._obs(
            commanded, "no MOTOR decision was approved; nothing was commanded"
        )
        obs["esp32_last_frame_echo"] = self._esp32_last_frame_obs()
        obs["motor_backend_state"] = self._motor_state_obs()
        obs["encoder_movement"] = self._obs(None, ENCODER_ABSENT_REASON)
        obs["operator_expectation"] = self._obs(expect, source="NOTE")

    def _step_brake_stop(self, record: dict[str, Any]) -> None:
        obs = record["observations"]
        self.registry.motors.stop()
        obs["stop_issued_through"] = self._obs(
            "MotorController -> MotorService -> SafetyGate -> protocol",
            source="NOTE",
        )
        obs["esp32_last_frame_echo"] = self._esp32_last_frame_obs()
        obs["motor_backend_state"] = self._motor_state_obs()
        obs["gate_state"] = self._obs(self.registry.motors.gate_state().value)
        echo = obs["esp32_last_frame_echo"]["value"]
        if echo is not None and not (echo["left_duty"] == 0 and echo["right_duty"] == 0):
            raise HarnessError(f"ESP32 echo shows a non-stopped frame after stop: {echo}")

    def _step_estop_latch(self, record: dict[str, Any]) -> None:
        obs = record["observations"]
        motors = self.registry.motors
        motors.emergency_stop("stand-test", "operator-initiated stand e-stop check")
        state_after = motors.gate_state()
        obs["gate_state_after_estop"] = self._obs(state_after.value)
        refusal = motors.set_velocity(LinearAngular(
            linear_mps=self.limits["linear_mps"], angular_rps=0.0
        ))
        obs["next_move_refused"] = self._obs(
            {"approved": refusal.approved, "reason": refusal.reason,
             "gate_state": refusal.state.value},
            None if refusal.approved is False else "the latched gate ACCEPTED a "
            "move — that is a chain failure",
        )
        if refusal.approved:
            raise HarnessError("e-stopped gate accepted a motion command")
        flags, uptime, flags_error = self._status_flags()
        obs["esp32_status_flags"] = self._obs(
            None if flags is None else {
                "flags_hex": hex(flags),
                "estop_latched": bool(flags & int(StatusFlags.ESTOP_LATCHED)),
                "watchdog_stop": bool(flags & int(StatusFlags.WATCHDOG_STOP)),
                "uptime_ms": uptime,
            },
            flags_error,
        )
        # Explicit clear: ESP32 RESET first (the chassis holds until it takes it),
        # then the Pi gate — the same order as RobotRuntime.recover_estop().
        if flags is not None:
            blocking = blocking_faults(flags)
            if blocking:
                raise HarnessError(
                    f"ESP32 still reports {', '.join(blocking)}; refusing to clear "
                    "the e-stop while a live fault is present"
                )
        try:
            self._link().reset()
        except Exception as exc:  # noqa: BLE001 - refused RESET means still held
            raise HarnessError(f"ESP32 refused RESET: {exc}") from exc
        cleared = motors.clear_estop("stand-test-operator")
        obs["cleared"] = self._obs(cleared, None if cleared else "gate refused to clear")
        obs["gate_state_after_clear"] = self._obs(motors.gate_state().value)
        if not cleared:
            raise HarnessError("the Pi gate refused to clear the e-stop latch")

    def _step_watchdog_evidence(self, record: dict[str, Any]) -> None:
        obs = record["observations"]
        # One tick so the Pi-side heartbeat watchdog has had its chance to arm
        # on first contact, exactly as the production loop does.
        self._advance(self.loop_period_s)
        hb_ok, hb_error = self._safe(self.registry.esp32.heartbeat_ok)
        obs["pi_heartbeat_send_ok"] = self._obs(hb_ok, hb_error)
        inner = getattr(self._link(), "link", None)
        seq = getattr(inner, "last_heartbeat_seq", None)
        obs["esp32_last_heartbeat_seq"] = self._obs(
            seq,
            None if seq is not None else
            "the firmware exposes no last-heartbeat-sequence readback over the "
            "link; the STATUS WATCHDOG_STOP flag below is the ESP32-side evidence",
        )
        flags, uptime, flags_error = self._status_flags()
        obs["esp32_watchdog_stop_flag"] = self._obs(
            None if flags is None else bool(flags & int(StatusFlags.WATCHDOG_STOP)),
            flags_error,
        )
        obs["esp32_uptime_ms"] = self._obs(uptime, flags_error)
        stats, stats_error = self._safe(
            lambda: self._link().diagnostic(DiagCommand.STATS)[1]
        )
        obs["esp32_diag_stats"] = self._obs(stats, stats_error)
        watchdog_cfg, watchdog_cfg_error = self._safe(
            lambda: self._link().diagnostic(DiagCommand.WATCHDOG_CFG)[1]
        )
        obs["esp32_diag_watchdog_cfg"] = self._obs(watchdog_cfg, watchdog_cfg_error)
        if self.watchdog_evidence is None:
            obs["pi_watchdog_armed"] = self._obs(
                None,
                "harness ran without the full runtime, so the Pi-side heartbeat "
                "watchdog state is not readable from here",
            )
        else:
            armed, armed_error = self._safe(self.watchdog_evidence)
            obs["pi_watchdog_armed"] = self._obs(armed, armed_error)
        obs["configured_heartbeats"] = self._obs({
            "esp32_watchdog_timeout_s": self.config.esp32.heartbeat_timeout_s,
            "hardware_watchdog_timeout_s": self.hardware_config.controller.watchdog_timeout_s,
            "heartbeat_interval_s": self.config.esp32.heartbeat_interval_s,
        }, source="CONFIG")

    def _step_final_disarm(self, record: dict[str, Any]) -> None:
        obs = record["observations"]
        self.registry.motors.stop()
        self.registry.motors.disarm("stand test complete")
        obs["gate_state"] = self._obs(self.registry.motors.gate_state().value)
        if self.registry.motors.gate_state() is not GateState.DISARMED:
            raise HarnessError("the gate did not end DISARMED")

    # -- cleanup / output ------------------------------------------------------ #

    def _cleanup(self, record: dict[str, Any]) -> None:
        motors = self.registry.motors
        try:
            if motors.gate_state() is GateState.ESTOP:
                # Disarm first: a latched gate would reject even the brake frame.
                motors.disarm("stand test cleanup (latch records kept by the gate)")
            motors.stop()
            motors.disarm("stand test cleanup: robot must always end stopped "
                          "and disarmed")
            record["final_stopped"] = True
        except Exception as exc:  # noqa: BLE001 - report, the operator must know
            record["cleanup_notes"].append(f"stop/disarm cleanup failed: {exc}")
        try:
            record["final_gate_state"] = motors.gate_state().value
        except Exception as exc:  # noqa: BLE001
            record["final_gate_state"] = None
            record["cleanup_notes"].append(f"gate state unreadable: {exc}")
        if record["final_gate_state"] != GateState.DISARMED.value:
            record["cleanup_notes"].append(
                f"FINAL GATE STATE IS {record['final_gate_state']!r}, not disarmed"
            )

    def _emit_header(self, step: dict[str, Any]) -> None:
        self.echo("")
        self.echo(f"[step {step['index']}/8] {step['id']} — {step['title']}")
        self.echo(f"  OPERATOR SHOULD SEE: {step['operator_view']}")

    def _emit_step(self, step: dict[str, Any]) -> None:
        self.echo(f"  ROBOT MEASURED ({step['status']}):")
        for name, observation in step["observations"].items():
            if isinstance(observation, dict) and "source" in observation:
                value = observation.get("value")
                suffix = f" [{observation['source']}]"
                if observation.get("reason"):
                    suffix += f" ({observation['reason']})"
                self.echo(f"    {name} = {_fmt(value)}{suffix}")
            else:
                self.echo(f"    {name} = {_fmt(observation)}")
        if step.get("error"):
            self.echo(f"    error: {step['error']}")

    def write_result(self, record: dict[str, Any]) -> None:
        self.out_path.parent.mkdir(parents=True, exist_ok=True)
        self.out_path.write_text(
            json.dumps(record, indent=2, default=str), encoding="utf-8"
        )
        self.echo("")
        self.echo(f"RESULT JSON: {self.out_path}")

    def human_summary(self, record: dict[str, Any]) -> list[str]:
        lines = [
            f"motor_stand_test overall: {record['overall']}",
            f"mode: {record['mode']} ({record['mode_source']}), "
            f"backend label: {record['backend_label']}",
            f"final state: stopped={record['final_stopped']} "
            f"gate={record['final_gate_state']}",
        ]
        for step in record["steps"]:
            unverified = [
                name for name, obs in step["observations"].items()
                if isinstance(obs, dict) and not obs.get("verified", True)
            ]
            extra = f" (UNVERIFIED: {', '.join(unverified)})" if unverified else ""
            lines.append(f"  step {step['index']} {step['id']}: {step['status']}{extra}")
        if record["clamped_limits"]:
            lines.append(
                "clamped CLI limits: "
                + ", ".join(
                    f"{event['key']} {event['requested']} -> {event['used']} "
                    f"(ceiling)"
                    for event in record["clamped_limits"]
                )
            )
        for note in record["cleanup_notes"]:
            lines.append(f"  CLEANUP NOTE: {note}")
        return lines


def _fmt(value: Any) -> str:
    if isinstance(value, (dict, list)):
        return json.dumps(value, default=str)
    return str(value)


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="motor_stand_test",
        description=(
            "Fixed observable motor sequence on a STAND, through the full "
            "production safety chain. Refuses without --ack "
            f"{ACK_PHRASE} and in modes whose motion_available is false."
        ),
    )
    parser.add_argument(
        "--ack", default=None,
        help=f"confirm the physical setup verbatim: {ACK_PHRASE}",
    )
    parser.add_argument(
        "--mode", default=None,
        help="dev | simulation | hardware-test | vision-only | auto "
             "(default: $ROBOT_MODE, else the config file)",
    )
    parser.add_argument(
        "--linear-mps", type=float, default=None,
        help="forward speed for the pulses; may only narrow "
             "motion.max_forward_speed_mps",
    )
    parser.add_argument(
        "--angular-rps", type=float, default=None,
        help="turn rate for the turn pulse; may only narrow "
             "motion.max_yaw_deg_s converted to rad/s",
    )
    parser.add_argument(
        "--pulse-s", type=float, default=None,
        help="pulse duration; may only narrow commands.move_timeout_s",
    )
    parser.add_argument(
        "--step-pause-s", type=float, default=None,
        help="pause between steps so a human can watch; defaults to "
             "ui.status_read_interval_s, may only narrow "
             "commands.default_timeout_s",
    )
    parser.add_argument(
        "--out", default=None,
        help="result JSON path (default: <state dir>/motor_stand_test_result.json)",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    config = load_robot_config()
    hardware_config = load_hardware_config()
    uart = hardware_config.controller.uart_port
    mode, mode_source = resolve_mode_and_source(args.mode, uart, config.mode)

    requested = {
        "linear_mps": (
            args.linear_mps if args.linear_mps is not None
            else config.navigation.forward_speed_mps
        ),
        "angular_rps": (
            args.angular_rps if args.angular_rps is not None
            else config.navigation.turn_speed_rps
        ),
        "pulse_s": (
            args.pulse_s if args.pulse_s is not None
            else config.navigation.recover_time_s
        ),
        "step_pause_s": (
            args.step_pause_s if args.step_pause_s is not None
            else config.ui.status_read_interval_s
        ),
    }
    clamped, clamp_events = clamp_limits(config, requested)
    out_path = (
        Path(args.out) if args.out
        else resolve_state_dir() / "motor_stand_test_result.json"
    )

    refusals = check_refusals(
        args.ack, mode, mode_source, mode.motion_available
    )
    if refusals:
        print("REFUSED — the stand test did not run:")
        for reason in refusals:
            print(f"  - {reason}")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            json.dumps(
                {
                    "tool": "motor_stand_test",
                    "schema_version": 1,
                    "overall": "REFUSED",
                    "mode": mode.value,
                    "mode_source": mode_source,
                    "refusal_reasons": refusals,
                    "steps": [],
                    "started_at": datetime.now(timezone.utc).isoformat(),
                    "finished_at": datetime.now(timezone.utc).isoformat(),
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        print(f"RESULT JSON: {out_path}")
        return 2

    for event in clamp_events:
        print(
            f"CLAMPED --{event['key']} {event['requested']} exceeds the configured "
            f"ceiling {event['ceiling']}; using {event['used']}"
        )
    print(
        f"motor_stand_test: mode={mode.value} ({mode_source}), "
        f"uart={uart} (from config), limits={clamped}"
    )
    if not config.motion_ready:
        print(
            "note: motion_ready=false in config, so the runtime boots with the "
            "gate DISARMED; step 2 of this stand test arms it explicitly, as the "
            "acknowledged operator action it is"
        )

    try:
        runtime = RobotRuntime(mode=mode)
        runtime.start()
    except Exception as exc:  # noqa: BLE001 - exact reason, never a guess
        print(f"STARTUP FAILED — no chain to test: {type(exc).__name__}: {exc}")
        print(
            "the harness will NOT substitute simulation into a hardware run; "
            "run with --mode simulation explicitly to exercise the chain against "
            "the simulated backends"
        )
        return 2

    harness = StandTestHarness(
        config=runtime.config,
        hardware_config=hardware_config,
        hardware=runtime.hardware,
        registry=runtime.registry,
        mode=mode,
        mode_source=mode_source,
        limits=clamped,
        clamp_events=clamp_events,
        step_pause_s=clamped["step_pause_s"],
        out_path=out_path,
        watchdog_evidence=lambda: runtime.watchdogs.heartbeat.armed,
        tick=runtime.tick,
    )
    try:
        result = harness.run()
        for line in harness.human_summary(result):
            print(line)
    finally:
        try:
            runtime.shutdown(clean=True, reason="motor stand test complete")
        except Exception as exc:  # noqa: BLE001
            print(f"shutdown note: {exc}")
    return 0 if result["overall"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
