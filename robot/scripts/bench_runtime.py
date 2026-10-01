"""Bench harness: real runtime check in hardware-test mode (NO motion).

Drives `RobotRuntime` on the Pi in `--mode hardware-test` for N ticks:
ESP32 link + heartbeat + Pi watchdogs + battery classification + health
monitor, then shuts down cleanly. It NEVER commands motion — this is the
pre-motor Phase 5 gate (link / heartbeat / battery).

Usage (from robot/):
    ROBOT_MODE=hardware-test PIEBOT_UART_PORT=/dev/ttyACM0 \
        venv/bin/python scripts/bench_runtime.py --ticks 200
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from app.core.modes import RobotMode  # noqa: E402
from app.main import RobotRuntime  # noqa: E402


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ticks", type=int, default=200, help="heartbeat ticks to run")
    parser.add_argument("--tick", type=float, default=0.05, help="tick interval (s)")
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    runtime = RobotRuntime(mode=RobotMode("hardware-test"))
    try:
        runtime.start()
        started = True
        startup = ""
    except Exception as exc:  # noqa: BLE001 - report the fail-fast diagnostics
        started = False
        startup = str(exc)

    print("STARTUP_OK", started)
    if not started:
        print("STARTUP_EXC", startup)
    if runtime.startup_report is not None:
        print("STARTUP_CHECKS", [
            {"name": c.name, "ok": c.ok, "critical": c.critical, "detail": c.detail}
            for c in runtime.startup_report.checks
        ])
    if not started:
        return 2

    for _ in range(max(0, args.ticks)):
        runtime.tick(args.tick)
        time.sleep(args.tick)

    health = runtime.health.sample().to_dict()
    print("BACKENDS", dict(runtime.registry.backends()))
    print("STATE", runtime.state.state.value)
    print("GATE", runtime.registry.motors.gate_state().value)
    print("TICKS", runtime._tick_count)
    print("HEALTH", health)
    battery_mv = runtime.hardware.battery.read_mv()
    print("BATTERY_MV", battery_mv)
    scan = runtime.hardware.ultrasonic.scan()
    print("SONAR", {k: v.distance_cm for k, v in scan.samples.items()},
          "simulated=", scan.simulated)
    runtime.shutdown(clean=True, reason="bench complete")
    return 0


if __name__ == "__main__":
    sys.exit(main())
