"""Bench: motor polarity-on-stand pulse through the FULL safety chain.

Drives brief forward and reverse pulses via the real runtime chain
`MotorController -> MotorService -> SafetyGate -> ESP32 -> BTS7960`, with the
wheels lifted on a stand. There is deliberately no raw duty / raw frame path
here: the only dials are `LinearAngular` velocity targets.

REQUIRES: `--mode hardware-test` on the Pi, wheels OFF the ground, pack
connected and healthy (see docs/HARDWARE_BASELINE.md).

Usage (from robot/):
    ROBOT_MODE=hardware-test PIEBOT_UART_PORT=/dev/ttyACM0 \
        venv/bin/python scripts/bench_motor.py --linear-mps 0.3 --pulse-s 2.0
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from app.communication.link import LinkError  # noqa: E402
from app.communication.protocol import DiagCommand  # noqa: E402
from app.core.modes import RobotMode  # noqa: E402
from app.main import RobotRuntime  # noqa: E402
from app.safety.models import LinearAngular  # noqa: E402


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--linear-mps", type=float, default=0.3,
        help="|velocity| target (duty ~= mps / 0.01); default 0.3 -> duty 30",
    )
    parser.add_argument(
        "--pulse-s", type=float, default=2.0, help="pulse duration per direction (s)"
    )
    parser.add_argument(
        "--reverse", action=argparse.BooleanOptionalAction, default=True,
        help="also run the reverse pulse (default on); --no-reverse sends the "
             "operator exactly one direction, which is what a supervised "
             "step-at-a-time bench run asks for",
    )
    parser.add_argument(
        "--angular-rps", type=float, default=0.0,
        help="if > 0, run turn pulses at this rate instead of linear",
    )
    return parser.parse_args()


def _pulse(
    runtime: RobotRuntime,
    sign: float,
    linear_mps: float,
    pulse_s: float,
    angular_rps: float = 0.0,
) -> bool:
    """One velocity pulse in `sign` direction; feeds heartbeat each iteration.

    The ESP32 may NACK a MOTOR frame on a transient safety hold (e.g. a
    momentary SONAR_FAULT from one echo in flight). That is fail-closed and
    expected, so on NACK we rescan + heartbeat + retry instead of crashing.
    Returns True if at least one MOTOR frame was ACKed.
    """
    motors = runtime.registry.motors
    if angular_rps:
        direction = "ARC_LEFT" if sign > 0 else "ARC_RIGHT"
        target = LinearAngular(linear_mps=linear_mps, angular_rps=sign * angular_rps)
        print(f"PULSE {direction} linear={linear_mps:+.2f} m/s "
              f"angular={sign * angular_rps:+.2f} rps dur={pulse_s:.1f}s")
    else:
        direction = "FORWARD" if sign > 0 else "REVERSE"
        target = LinearAngular(linear_mps=sign * linear_mps, angular_rps=0.0)
        print(f"PULSE {direction} linear={sign * linear_mps:+.2f} m/s "
              f"dur={pulse_s:.1f}s")

    bat_before = runtime.hardware.battery.read_mv()
    status_before = runtime.registry.esp32.link.read_status()
    t0 = time.monotonic()
    sent = False
    nacks = 0
    nack_reasons: dict[str, int] = {}
    last = None
    while time.monotonic() - t0 < pulse_s:
        try:
            last = motors.set_velocity(target)
            sent = True
        except LinkError:
            nacks += 1
            flags, _up = runtime.registry.esp32.link.read_status()
            nack_reasons[hex(flags)] = nack_reasons.get(hex(flags), 0) + 1
            runtime.tick(0.05)
            time.sleep(0.15)  # give the ESP32 time to re-validate all four sonars
            continue
        runtime.tick(0.05)
        time.sleep(0.05)
    motors.stop()
    runtime.tick(0.05)
    bat_after = runtime.hardware.battery.read_mv()
    status_after = runtime.registry.esp32.link.read_status()

    if last is not None:
        approved = getattr(last, "approved", "?")
        reason = getattr(last, "reason", "?")
        print(f"  gate approved={approved} reason={reason!r}")
    print(f"  MOTOR ACKed={sent} NACKed={nacks} NACK flags={nack_reasons}")
    if bat_before is None or bat_after is None:
        # GPIO9 tied to GND (divider removed, advisory battery) -> unknown.
        print("  battery unknown (advisory; monitor pack with external meter)")
    else:
        print(f"  battery {bat_before} mV -> {bat_after} mV, "
              f"sag {bat_before - bat_after} mV")
    print(f"  ESP32 flags 0x{status_before[0]:02x} -> 0x{status_after[0]:02x} "
          f"(uptime {status_after[1]} ms)")
    if sent:
        print(f"  after pulse duty: {runtime.hardware.motors.state()}")
        if angular_rps:
            print(f"  EXPECTED: robot arcs "
                  f"{'left (CCW)' if sign > 0 else 'right (CW)'} (verify visually)")
        else:
            print(f"  EXPECTED: both wheels {direction.lower()} (verify visually)")
    else:
        print(f"  NO MOTION SENT: ESP32 refused every {direction.lower()} attempt "
              "(safety hold active)")
    return sent


def _wait_sonar_ready(runtime: RobotRuntime, timeout_s: float = 20.0) -> bool:
    """Wait until ALL four sonars report a real value (motion needs 4/4).

    The ESP32 refuses MOTOR frames while any channel is invalid (fail-closed),
    so a pulse that starts mid-transient just wastes its window retrying.
    """
    t0 = time.monotonic()
    last: list[float | None] = []
    while time.monotonic() - t0 < timeout_s:
        scan = runtime.hardware.ultrasonic.scan()
        last = [s.distance_cm for s in scan.samples.values()]
        if len(last) == 4 and all(v is not None for v in last):
            print(f"  sonar ready after {time.monotonic() - t0:.1f}s: "
                  f"FL={last[0]} FC={last[1]} FR={last[2]} R={last[3]}")
            return True
        runtime.tick(0.05)
        time.sleep(0.2)
    print(f"  sonar NOT ready after {timeout_s:.0f}s (last {last}); skipping pulse")
    return False


def main() -> int:
    args = _parse_args()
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
    print("BATTERY", runtime.hardware.battery.read_mv(), "mV")
    scan = runtime.hardware.ultrasonic.scan()
    print("SONAR", {k: v.distance_cm for k, v in scan.samples.items()})
    stats_before = runtime.registry.esp32.link.diagnostic(DiagCommand.STATS)
    print("DIAG_STATS_BEFORE", stats_before)

    if args.angular_rps:
        fwd_sent = _wait_sonar_ready(runtime) and _pulse(
            runtime, +1.0, args.linear_mps, args.pulse_s,
            angular_rps=args.angular_rps,
        )
        if args.reverse and fwd_sent:
            _wait_sonar_ready(runtime) and _pulse(
                runtime, -1.0, args.linear_mps, args.pulse_s,
                angular_rps=args.angular_rps,
            )
        elif args.reverse:
            print("SKIP ARC_RIGHT pulse: arc-left never got through gate/ESP32")
    else:
        fwd_sent = _wait_sonar_ready(runtime) and _pulse(
            runtime, +1.0, args.linear_mps, args.pulse_s
        )
        if args.reverse and fwd_sent:
            _wait_sonar_ready(runtime) and _pulse(  # ensure 4/4 again before reverse
                runtime, -1.0, args.linear_mps, args.pulse_s
            )
        elif args.reverse:
            print("SKIP REVERSE pulse: forward never got through the gate/ESP32")

    stats_after = runtime.registry.esp32.link.diagnostic(DiagCommand.STATS)
    print("DIAG_STATS_AFTER", stats_after)
    print("FINAL_GATE", runtime.registry.motors.gate_state().value)
    runtime.shutdown(clean=True, reason="bench motor complete")
    return 0


if __name__ == "__main__":
    sys.exit(main())
