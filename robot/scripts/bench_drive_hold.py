"""Bench: hold ONE velocity target continuously and print the duty actually sent.

`bench_motor.py` pulses, which hides the failure this exists to find: if the
safety service vetoes mid-window it sends a BRAKE frame (see
`app/safety/service.py`), and the firmware counts a brake in `motor_cmds` just
like a drive frame. So a run can look fully accepted while the wheels see
`100 -> 0 -> 100 -> 0` and only buzz. This script holds one direction for the
whole window and records every gate decision and every duty value, so an
interrupted drive is visible instead of inferred.

It is still the sanctioned chain only: `MotorController -> MotorService ->
SafetyGate -> protocol -> ESP32 -> BTS7960`. There is no raw duty path, no raw
frame path, and nothing here opens the gate, disarms the watchdog or clears an
interlock -- it only reports what they did.

REQUIRES: on the Pi, wheels OFF the ground, supervised by an operator at the
bench. See docs/HARDWARE_BASELINE.md and docs/ESP32_FIRMWARE.md section 6.

Usage (from robot/):
    ROBOT_MODE=hardware-test PIEBOT_UART_PORT=/dev/esp32 \
        venv/bin/python scripts/bench_drive_hold.py --linear-mps 1.0 --hold-s 10
"""

from __future__ import annotations

import argparse
import math
import sys
import time
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from app.core.commands import CommandKind, RobotCommand  # noqa: E402
from app.core.modes import RobotMode  # noqa: E402
from app.main import RobotRuntime  # noqa: E402
from app.safety.models import LinearAngular  # noqa: E402


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--named-move", choices=("forward", "backward", "left", "right"), default=None,
        help="submit ONE production named MOVE (the same payload a spoken or UI "
             "command carries) and let the runtime's own move hold drive it. Unlike "
             "--linear-mps this goes through the direction resolver AND the real "
             "scheduler tick, so the shipped startup profile is exercised exactly as "
             "voice and the UI will exercise it.",
    )
    parser.add_argument(
        "--forward-side-sequence", action="store_true",
        help="submit RIGHT, then LEFT without clearing RIGHT; use configured hold windows",
    )
    parser.add_argument(
        "--combined-duty", type=int, default=None,
        help="final duty for both sides in --forward-side-sequence; lead-in stays yaw-limited",
    )
    parser.add_argument(
        "--linear-mps", type=float, default=1.0,
        help="signed velocity target held for the whole window "
             "(duty ~= mps / 0.01); +1.0 -> duty +100 forward, -1.0 -> reverse",
    )
    parser.add_argument("--hold-s", type=float, default=10.0, help="hold window (s)")
    parser.add_argument(
        "--interval-s", type=float, default=0.05,
        help="seconds between commanded frames",
    )
    parser.add_argument(
        "--channel", choices=("both", "left", "right"), default="both",
        help="drive ONE driver side and let the other coast. One side is one "
             "chassis SIDE, and on this bench each side has its front and rear "
             "motor wired in parallel to the same OUT pair -- so `left` is front-"
             "left AND rear-left together, never one wheel. A single side is "
             "reached with an arc target whose inner duty lands exactly on 0, so "
             "this stays a velocity request through the same gate -- there is no "
             "per-channel raw duty path.",
    )
    parser.add_argument(
        "--wheel-duty", type=int, default=60,
        help="duty for the driven channel in --channel left|right mode (default "
             "60, the duty these wheels are on record as turning at). Negative "
             "means REVERSE, which this chassis caps lower than forward.",
    )
    parser.add_argument(
        "--angular-rps", type=float, default=None,
        help="hold an explicit turn rate alongside --linear-mps so the two sides "
             "get DIFFERENT nonzero duties. Only valid with --channel both. This "
             "is still a velocity target through the controller and the gate, not "
             "a per-channel duty path: the split is left = v - w*track_half, "
             "right = v + w*track_half, and the gate clamps it as usual.",
    )
    args = parser.parse_args()
    if args.named_move and (
        args.channel != "both" or args.angular_rps is not None
        or args.forward_side_sequence or args.combined_duty is not None
    ):
        parser.error(
            "--named-move submits one whole named target; it cannot be combined "
            "with --channel, --angular-rps or --forward-side-sequence"
        )
    if args.combined_duty is not None and not args.forward_side_sequence:
        parser.error("--combined-duty requires --forward-side-sequence")
    if args.forward_side_sequence and (
        not math.isfinite(args.interval_s) or args.interval_s <= 0.0
    ):
        parser.error("--interval-s must be finite and positive")
    return args


def _channel_target(
    runtime: RobotRuntime, channel: str, wheel_duty: int, linear_mps: float,
    angular_rps: float | None = None,
) -> tuple[LinearAngular, int, str]:
    """(target, expected duty, label) for a one-channel hold.

    Differential drive splits a target as `v -+ w*track_half`, so commanding
    `v = mps/2` and `w = -+(mps/2)/track_half` puts the whole motion on one
    side and exactly 0 on the other. That needs 3.158 r/s at duty 60, which is
    181 deg/s -- over the declared `max_yaw_deg_s: 180`. So the yaw is clamped
    to the configured limit and `v` is derived FROM it, which keeps the inner
    duty exactly at zero and costs ~0.3 duty on the outer side. Nothing here
    commands past a configured limit.
    """
    calib = runtime.config.calibration
    if channel == "both":
        if angular_rps is None:
            return (LinearAngular(linear_mps=linear_mps, angular_rps=0.0),
                    int(abs(linear_mps) / calib.duty_to_speed_slope_mps),
                    "FORWARD" if linear_mps > 0 else "REVERSE")
        # Unequal pair: one explicit (v, w) target, both sides nonzero. The duty
        # reported as "expected" is the hotter of the two sides.
        half = calib.track_width_m / 2.0
        left_duty = abs((linear_mps - angular_rps * half) / calib.duty_to_speed_slope_mps)
        right_duty = abs((linear_mps + angular_rps * half) / calib.duty_to_speed_slope_mps)
        return (LinearAngular(linear_mps=linear_mps, angular_rps=angular_rps),
                round(max(left_duty, right_duty)),
                f"UNEQUAL ARC (left~{round(left_duty)} right~{round(right_duty)} duty)")
    motion = runtime.config.motion
    track_half = calib.track_width_m / 2.0
    yaw_limit = math.radians(motion.max_yaw_deg_s)
    # A negative wheel duty asks for reverse, where this chassis declares a
    # lower ceiling than forward, so the request is clamped to whichever limit
    # applies instead of being commanded past it.
    direction = -1.0 if wheel_duty < 0 else 1.0
    ceiling = (motion.max_reverse_speed_mps if direction < 0
               else motion.max_forward_speed_mps)
    mps = min(abs(wheel_duty) * calib.duty_to_speed_slope_mps, ceiling)
    yaw = min((mps / 2.0) / track_half, yaw_limit)
    v = direction * yaw * track_half
    achieved = round((2.0 * yaw * track_half) / calib.duty_to_speed_slope_mps)
    way = "FORWARD" if direction > 0 else "REVERSE"
    if channel == "left":
        # left faster: needs a NEGATIVE yaw (left_mps = v - w*track_half).
        return (LinearAngular(linear_mps=v, angular_rps=-direction * yaw), achieved,
                f"{way} LEFT CHANNEL (front-left + rear-left; right side coasts)")
    return (LinearAngular(linear_mps=v, angular_rps=direction * yaw), achieved,
            f"{way} RIGHT CHANNEL (front-right + rear-right; left side coasts)")


def _hold(
    runtime: RobotRuntime,
    target: LinearAngular,
    expected_duty: int,
    label: str,
    hold_s: float,
    interval: float,
    channel: str,
) -> None:
    print(f"HOLD {label} linear={target.linear_mps:+.3f} m/s "
          f"angular={target.angular_rps:+.3f} r/s dur={hold_s:.1f}s "
          f"one continuous command, no pulses")

    motors = runtime.registry.motors
    link = runtime.registry.esp32.link
    try:
        flags_before, uptime_before = link.read_status()
    except Exception:  # noqa: BLE001 - the hold matters more than the preamble
        flags_before, uptime_before = None, None
    t0 = time.monotonic()
    approved_count = 0
    rejected_count = 0
    refused_by_chip = 0
    reasons: dict[str, int] = {}
    duties: dict[tuple[int, int], int] = {}
    wire_duties: dict[tuple[int, int], int] = {}
    timeline: list[str] = []
    last_duty: tuple[int, int] | None = None
    last_line: str | None = None

    while True:
        elapsed = time.monotonic() - t0
        if elapsed >= hold_s:
            break
        try:
            decision = motors.set_velocity(target)
        except Exception as exc:  # noqa: BLE001 - a refused/lost link is the result
            refused_by_chip += 1
            line = f"t={elapsed:5.2f}s CHIP-REFUSED {type(exc).__name__}: {exc}"
            if line != last_line:
                print(line)
                last_line = line
            runtime.tick(interval)
            continue

        approved = bool(getattr(decision, "approved", False))
        reason = str(getattr(decision, "reason", "?"))
        if approved:
            approved_count += 1
        else:
            rejected_count += 1
            reasons[reason] = reasons.get(reason, 0) + 1

        # The emitted duty is on the decision's command, NOT on
        # `hardware.motors.state()`: the safety service hands its command
        # straight to the ESP32 link and never writes that backend, so the
        # backend reads 0 even on a real drive frame. Sampling it here once
        # produced a false "no duty was ever sent" verdict, so the wire value on
        # the approved command is what gets recorded.
        cmd = getattr(decision, "command", None)
        duty = (
            (int(cmd.left_duty), int(cmd.right_duty))
            if cmd is not None
            else (0, 0)
        )
        brake = bool(getattr(cmd, "brake", False)) if cmd is not None else False
        duties[duty] = duties.get(duty, 0) + 1
        # The chassis duty above is NOT necessarily the electrical duty the wire
        # carried: `configs/hardware.yaml -> l298n.*_reversed` flips a side's
        # sign at the frame boundary. Sample both, or this instrument would
        # report one thing while the driver was sent another.
        wire = getattr(link, "last_wire_motor", None)
        if wire is not None:
            wd = (int(wire[0]), int(wire[1]))
            wire_duties[wd] = wire_duties.get(wd, 0) + 1
        if duty != last_duty:
            timeline.append(f"{elapsed:5.2f}s L={duty[0]:+3d} R={duty[1]:+3d}")
            last_duty = duty

        line = (f"t={elapsed:5.2f}s {'DRIVE' if approved else 'VETO '} "
                f"duty L={duty[0]:+3d} R={duty[1]:+3d} brake={brake} "
                f"reason={reason!r}")
        if line != last_line:
            print(line)
            last_line = line
        runtime.tick(interval)
        time.sleep(interval)

    motors.stop()
    runtime.tick(interval)

    rebooted = None
    try:
        flags_after, uptime_after = link.read_status()
    except Exception as exc:  # noqa: BLE001 - losing the link IS the finding
        flags_after, uptime_after = None, None
        print(f"  link unreadable after the hold: {type(exc).__name__}: {exc}")
    if uptime_before is not None and uptime_after is not None:
        grew = uptime_after - uptime_before
        window_ms = int((time.monotonic() - t0) * 1000)
        rebooted = grew < window_ms // 2
        print(f"  ESP32 uptime {uptime_before} ms -> {uptime_after} ms over a "
              f"{window_ms} ms window (flags "
              f"0x{flags_before:02x} -> 0x{flags_after:02x})")
        if rebooted:
            print("  CHIP REBOOTED under load: the logic rail collapsed while the "
                  "motors drew current. No firmware or Pi change can fix that.")

    print(f"  frames: approved(drive)={approved_count} vetoed={rejected_count} "
          f"chip-refused={refused_by_chip}")
    if reasons:
        print(f"  veto reasons: {reasons}")
    print(f"  duty values commanded (chassis sign): {dict(duties)}")
    if wire_duties and set(wire_duties) != set(duties):
        print(f"  duty values ON THE WIRE after l298n inversion: {dict(wire_duties)}")
    print(f"  duty timeline ({len(timeline)} changes): {' | '.join(timeline[:40])}")
    live = [d for d in duties if d != (0, 0)]
    left_peak = max((abs(duty[0]) for duty in live), default=0)
    right_peak = max((abs(duty[1]) for duty in live), default=0)
    peak = max(left_peak, right_peak)
    print(f"  peak |duty| on the wire: L={left_peak} R={right_peak} "
          f"(requested {expected_duty})")
    if not live:
        if approved_count == 0 and rejected_count:
            # The gate refused every frame, so zero duty is the CORRECT result
            # and the reasons line above names the cause. Do not call this a
            # Pi-side defect: it is bench geometry or an interlock working.
            print(f"  VERDICT: no motion was ever permitted -- the gate refused "
                  f"all {rejected_count} frames for the reason above. Fix the "
                  "condition it names (bench geometry, sonar, interlock), not the "
                  "drive.")
        else:
            print("  VERDICT: the wheels were never given a non-zero duty -- the "
                  "fault is upstream of the ESP32 pin, in the Pi's own decision "
                  "loop")
    elif peak < expected_duty:
        print(f"  VERDICT: duty never reached the requested {expected_duty} "
              f"(peak {peak}). The Pi ramp is being restarted before it can climb "
              "-- every veto or chip refusal calls controller.reset(), so the "
              "wheels sit on the first ramp step. That is a Pi-side code fault.")
    elif (0, 0) in duties:
        # Only a REAL interruption: zero duty emitted after the drive was up.
        # The 6->100 ramp steps are not interleaving and must not read as such.
        print(f"  VERDICT: drive was INTERLEAVED with {duties[(0, 0)]} zero/brake "
              "frames -- the wheels got interrupted power, which buzzes instead "
              "of turning")
    elif rebooted:
        print("  VERDICT: duty reached the request and the chip ACKed it, then the "
              "ESP32 itself reset -- a shared-rail brownout at the motor supply. "
              "Check the pack under load, the BMS/switch rating and the wire "
              "gauge before touching any code.")
    else:
        print(f"  VERDICT: duty climbed to L={left_peak} R={right_peak} and was "
              "HELD with no zero-duty frame in the window, and the chip never "
              "reset. Whatever the wheels did is decided downstream of the "
              "ESP32 pad: that channel's EN wire, IN wires, OUT pair, motor "
              "leads, and VS under stall current.")
    if channel == "both":
        print("  EXPECTED: all four wheels turn continuously in the labeled "
              "direction")
    else:
        side = "left" if channel == "left" else "right"
        other = "right" if channel == "left" else "left"
        print(f"  EXPECTED: {label}. BOTH {side}-side wheels (front AND rear) "
              f"turn together -- they share one bridge output -- and the {other} "
              "side coasts. Watch front and rear separately: a front that spins "
              "while its rear sits still is that rear motor or its own leads, "
              "not the channel.")


def _forward_side_sequence(
    runtime: RobotRuntime, interval: float, combined_duty: int | None = None,
) -> int:
    speed = None
    lead_speed = None
    if combined_duty is not None:
        if not 0 < combined_duty <= runtime.config.motion.max_duty:
            print("REFUSED: combined duty exceeds configured range")
            return 2
        calibration = runtime.config.calibration
        speed = ((combined_duty - calibration.duty_to_speed_offset_mps)
                 * calibration.duty_to_speed_slope_mps)
        lead_speed = min(speed, runtime.validator.max_angular_rps() * calibration.track_width_m)
        runtime.validator.resolve_forward_side({"side": "left", "speed_mps": speed})
        runtime.validator.validate_velocity(
            lead_speed / 2.0, lead_speed / calibration.track_width_m,
        )
        runtime.validator.validate_velocity(
            (speed + lead_speed) / 2.0, (lead_speed - speed) / calibration.track_width_m,
        )
        runtime.validator.validate_velocity(speed, 0.0)
    duration = runtime.config.commands.move_duration_s
    first_window = min(1.0, duration / 2.0)
    link = runtime.registry.esp32.link
    print("FORWARD_SIDE_SEQUENCE", "SIMULATED" if runtime.hardware.simulated
          else "REAL_HARDWARE", f"right-only={first_window:.2f}s both<={duration:.2f}s")
    if runtime.registry.navigation.has_route():
        print("REFUSED: a route is loaded")
        return 2
    try:
        for side, window in (("right", first_window), ("left", duration)):
            requested_speed = lead_speed if side == "right" else speed
            result = runtime.submit(RobotCommand.forward_side(side, speed_mps=requested_speed))
            print("SUBMIT", side, result.ok, result.detail,
                  "INTENTS", dict(runtime._forward_side_speeds))
            if not result.ok:
                return 2
            if side == "left" and speed is not None:
                result = runtime.submit(RobotCommand.forward_side("right", speed_mps=speed))
                print("SUBMIT", "right-combined", result.ok, result.detail,
                      "INTENTS", dict(runtime._forward_side_speeds))
                if not result.ok:
                    return 2
            started = time.monotonic()
            while time.monotonic() - started < window:
                runtime.tick(interval)
                decision = runtime.registry.motors.last_decision()
                command = decision.command
                print("SAMPLE", side, f"t={time.monotonic() - started:.3f}",
                      "approved", decision.approved, "reason", decision.reason,
                      "chassis", (command.left_duty, command.right_duty, command.brake),
                      "wire", getattr(link, "last_wire_motor", None),
                      "INTENTS", dict(runtime._forward_side_speeds))
                if not decision.approved:
                    return 2
                if runtime._move_hold is None:
                    print("HOLD_ENDED")
                    return 0 if side == "left" else 2
                time.sleep(interval)
        return 0
    except Exception as exc:  # noqa: BLE001 - an ambiguous bench cycle must halt
        runtime.submit(RobotCommand.estop(reason=f"forward-side bench failed: {exc}"))
        raise
    finally:
        result = runtime.submit(RobotCommand.stop())
        print("STOP", result.ok, result.detail, "INTENTS", dict(runtime._forward_side_speeds),
              "wire", getattr(link, "last_wire_motor", None))


def _named_move(
    runtime: RobotRuntime, direction: str, interval: float, cap_s: float,
) -> int:
    """Submit one production named MOVE and let the runtime drive it.

    The point of this mode is that nothing here invents a target: the payload is
    the same `{"direction": ...}` a spoken or touchscreen command carries, so the
    direction resolver, the runtime's own move hold, the real tick clock and the
    shipped startup profile are all on the path being measured. `--hold-s` is only
    a hard stop for the observation window; the command ends on its configured
    duration, and expiry issues STOP through the runtime.
    """
    duration = runtime.config.commands.move_duration_s
    print(
        "NAMED_MOVE", direction,
        "SIMULATED" if runtime.hardware.simulated else "REAL_HARDWARE",
        f"hold={duration:.1f}s cap={cap_s:.1f}s",
        flush=True,
    )
    if runtime.registry.navigation.has_route():
        print("REFUSED: a route is loaded")
        return 2

    controller = runtime.registry.motors.service.controller
    link = runtime.registry.esp32.link
    try:
        flags_before, uptime_before = link.read_status()
    except Exception:  # noqa: BLE001 - the hold matters more than the preamble
        flags_before, uptime_before = None, None

    t0 = time.monotonic()
    duties: dict[tuple[int, int], int] = {}
    wire_duties: dict[tuple[int, int], int] = {}
    timeline: list[str] = []
    events: dict[str, int] = {}
    last_duty: tuple[int, int] | None = None
    profile_seen = False
    joined_at: float | None = None

    result = runtime.submit(RobotCommand(
        kind=CommandKind.MOVE, payload={"direction": direction}))
    print("SUBMIT", result.ok, result.detail, flush=True)
    if not result.ok:
        return 2

    try:
        while time.monotonic() - t0 < cap_s:
            if runtime._move_hold is None:
                print(f"HOLD_ENDED t={time.monotonic() - t0:5.2f}s")
                break
            for event in runtime.tick(interval):
                events[event] = events.get(event, 0) + 1
                # `heartbeat` and `health` fire on every scheduler cycle and say
                # nothing about the drive; only a halt is worth the line.
                if "estop" in event or "watchdog" in event:
                    print(f"  HALT EVENT {event} at t={time.monotonic() - t0:5.2f}s",
                          flush=True)
            duty = (int(controller.last_duties[0]), int(controller.last_duties[1]))
            duties[duty] = duties.get(duty, 0) + 1
            wire = getattr(link, "last_wire_motor", None)
            if wire is not None:
                wd = (int(wire[0]), int(wire[1]))
                wire_duties[wd] = wire_duties.get(wd, 0) + 1
            if duty != last_duty:
                timeline.append(f"{time.monotonic() - t0:5.2f}s "
                                f"L={duty[0]:+3d} R={duty[1]:+3d}")
                last_duty = duty
            if controller.forward_start_active:
                profile_seen = True
            elif profile_seen and joined_at is None:
                joined_at = time.monotonic() - t0
                print(f"PROFILE_RELEASED at t={joined_at:5.2f}s "
                      f"duty L={duty[0]:+3d} R={duty[1]:+3d}", flush=True)
            time.sleep(interval)
    except Exception as exc:  # noqa: BLE001 - an ambiguous bench cycle must halt
        runtime.submit(RobotCommand.estop(reason=f"named-move bench failed: {exc}"))
        raise
    finally:
        stop = runtime.submit(RobotCommand.stop())
        print("STOP", stop.ok, stop.detail, "wire", getattr(link, "last_wire_motor", None),
              flush=True)

    if profile_seen:
        print(f"  startup profile ran; released after {joined_at:.2f}s"
              if joined_at is not None else "  startup profile ran and never released")
    else:
        print("  startup profile never armed for this target")
    print(f"  duty values commanded (chassis sign): {dict(duties)}")
    if wire_duties and set(wire_duties) != set(duties):
        print(f"  duty values ON THE WIRE after l298n inversion: {dict(wire_duties)}")
    print(f"  duty timeline ({len(timeline)} changes): {' | '.join(timeline[:40])}")
    if events:
        print(f"  runtime events: {events}")

    try:
        flags_after, uptime_after = link.read_status()
    except Exception as exc:  # noqa: BLE001 - losing the link IS the finding
        flags_after, uptime_after = None, None
        print(f"  link unreadable after the hold: {type(exc).__name__}: {exc}")
    if uptime_before is not None and uptime_after is not None:
        grew = uptime_after - uptime_before
        window_ms = int((time.monotonic() - t0) * 1000)
        if grew < window_ms // 2:
            print("  CHIP REBOOTED under load: the logic rail collapsed while the "
                  "motors drew current. No firmware or Pi change can fix that.")
        else:
            print(f"  ESP32 uptime {uptime_before} ms -> {uptime_after} ms over a "
                  f"{window_ms} ms window (flags 0x{flags_before:02x} -> "
                  f"0x{flags_after:02x})")
    print("FINAL_GATE", runtime.registry.motors.gate_state().value)
    return 0


def main() -> int:
    args = _parse_args()
    if args.angular_rps is not None and args.channel != "both":
        print("--angular-rps only applies with --channel both; a single-channel "
              "hold derives its own yaw so the inner duty lands on exactly 0.")
        return 2
    runtime = RobotRuntime(mode=RobotMode("hardware-test"))
    try:
        runtime.start()
    except Exception as exc:  # noqa: BLE001 - report fail-fast diagnostics
        print("STARTUP_FAILED", exc)
        if runtime.startup_report is not None:
            print("STARTUP_CHECKS", [
                {"name": c.name, "ok": c.ok, "detail": c.detail}
                for c in runtime.startup_report.checks
            ])
        return 2

    print("BACKENDS", dict(runtime.registry.backends()))
    print("GATE", runtime.registry.motors.gate_state().value)
    scan = runtime.hardware.ultrasonic.scan()
    print("SONAR", {k: v.distance_cm for k, v in scan.samples.items()})

    if args.named_move:
        if not math.isfinite(args.interval_s) or args.interval_s <= 0.0:
            print("--interval-s must be finite and positive")
            runtime.shutdown(clean=True, reason="named-move bench rejected args")
            return 2
        try:
            return _named_move(runtime, args.named_move, args.interval_s, args.hold_s)
        finally:
            runtime.shutdown(clean=True, reason="named-move bench complete")

    if args.forward_side_sequence:
        try:
            return _forward_side_sequence(runtime, args.interval_s, args.combined_duty)
        finally:
            runtime.shutdown(clean=True, reason="forward-side bench complete")

    target, expected_duty, label = _channel_target(
        runtime, args.channel, args.wheel_duty, args.linear_mps, args.angular_rps
    )
    _hold(runtime, target, expected_duty, label, args.hold_s, args.interval_s,
          args.channel)

    print("FINAL_GATE", runtime.registry.motors.gate_state().value)
    runtime.shutdown(clean=True, reason="bench drive hold complete")
    return 0


if __name__ == "__main__":
    sys.exit(main())
