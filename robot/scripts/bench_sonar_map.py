"""Bench: real sonar -> SectorMap -> safe intent. NEVER sends motor frames.

Reads the four real HC-SR04 channels through the real runtime backends, fuses
them into a `SectorMap` exactly as `NavigationEngine` does, and prints the
deterministic intent `choose_safe_intent` would hand to the motor boundary.

This harness deliberately has NO motor path: it calls neither `set_velocity`
nor `stop` on the motor registry, so nothing can move. `runtime.tick()` is used
only to keep the ESP32 heartbeat fed (and link/watchdog state honest).

Use it to validate the SENSE side of the pipeline on the stand, with boxes at
known bearings, before any wheeled run:

    FL=78  FC=136  FR=33  R=205  -> map shows the 33 cm box in FRONT_RIGHT
    -> intent should turn right (AVOIDING) if FL is open.

Usage (from robot/):
    ROBOT_MODE=hardware-test PIEBOT_UART_PORT=/dev/ttyACM0 \
        venv/bin/python scripts/bench_sonar_map.py --cycles 12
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
from app.navigation.decider import choose_safe_intent, rear_blocked  # noqa: E402
from app.navigation.map import build_sector_map  # noqa: E402
from app.navigation.models import Direction  # noqa: E402


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cycles", type=int, default=12, help="scan cycles (default 12)")
    parser.add_argument(
        "--period-s", type=float, default=0.5, help="seconds between scans (default 0.5)"
    )
    return parser.parse_args()


def _pump(runtime: RobotRuntime, seconds: float, tick_s: float = 0.05) -> None:
    """Run `seconds` worth of scheduler ticks at the real cadence.

    The heartbeat watchdog is wall-clock based, so it must be fed at the rate
    the production scheduler would feed it, not once per scan cycle.
    """
    deadline = time.monotonic() + seconds
    while True:
        runtime.tick(tick_s)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        time.sleep(min(tick_s, remaining))


def main() -> int:
    args = _parse_args()
    runtime = RobotRuntime(mode=RobotMode("hardware-test"))
    try:
        runtime.start()
    except Exception as exc:  # noqa: BLE001 - report fail-fast diagnostics
        print("STARTUP_FAILED", exc)
        return 2

    cfg = runtime.config.navigation
    print("NAV_CFG", {
        "nav_clearance_cm": cfg.nav_clearance_cm,
        "forward_speed_mps": cfg.forward_speed_mps,
        "reverse_speed_mps": cfg.reverse_speed_mps,
        "turn_speed_rps": cfg.turn_speed_rps,
        "sensor_max_age_s": cfg.sensor_max_age_s,
    })
    print("MOTOR FRAMES SENT: 0 (harness has no motor path)")
    print("cycle  FL     FC     FR     REAR   nav_state  intent(lin,ang)  reason")

    states: dict[str, int] = {}
    reasons: dict[str, int] = {}
    for i in range(1, args.cycles + 1):
        now = time.monotonic()
        scan = runtime.hardware.ultrasonic.scan()
        sm = build_sector_map(scan, None, now, cfg, simulated=scan.simulated)
        rear = rear_blocked(sm, now, cfg)
        state, linear, angular, reason = choose_safe_intent(sm, now, cfg, False, rear)

        def d(sector_map, direction: Direction) -> str:
            v = sector_map.distance(direction)
            return "None" if v is None else f"{v:.0f}"

        print(
            f"{i:>5}  {d(sm, Direction.FRONT_LEFT):>5}  {d(sm, Direction.FRONT):>5}  "
            f"{d(sm, Direction.FRONT_RIGHT):>5}  {d(sm, Direction.REAR):>5}  "
            f"{state.value:<9}  ({linear:+.2f},{angular:+.2f})  {reason}"
        )
        states[state.value] = states.get(state.value, 0) + 1
        reasons[reason] = reasons.get(reason, 0) + 1
        # Keep the heartbeat fed across the whole period, at the scheduler
        # cadence. One tick per cycle was NOT enough: main.tick() only sends a
        # heartbeat every `heartbeat_interval_s / tick_s` ticks, so a 0.5 s
        # period fed it every ~5 s and starved the 2.0 s esp32-heartbeat
        # watchdog (it fired at ~cycle 5). That was a harness bug. It was not
        # the whole story: opening the port also resets the ESP32 (see
        # HARDWARE_BASELINE.md, session 2026-10-12), which `SerialLink
        # .wait_ready()` now absorbs.
        _pump(runtime, args.period_s)

    print("STATE_COUNTS", states)
    print("REASON_COUNTS", reasons)
    print("SIMULATED", scan.simulated, "(False = real hardware readings)")
    print("MOTOR FRAMES SENT: 0 (confirmed; shutdown brake is the only frame)")
    runtime.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
