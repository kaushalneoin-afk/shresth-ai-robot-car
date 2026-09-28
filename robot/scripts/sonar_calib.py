"""Read-only static HC-SR04 calibration measurement (workbench script).

Polls the ESP32 SONAR_ALL frame; never sends motor/estop/reset frames.
Collects >= POLL_READINGS readings per sensor and prints raw statistics.
Measurement ONLY -- does not modify firmware, GPIO, or calibration.
Expected setup: four flat objects ~15 cm in front of each sensor, static.

Usage (device host):
    python scripts/sonar_calib.py [--port /dev/ttyACM0] [--readings 300] [--interval_ms 200]
"""

from __future__ import annotations

import argparse
import statistics
import sys
import time
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from app.communication.link import Esp32LinkClient, SerialLink, LinkError  # noqa: E402
from app.communication.protocol import parse_sonar  # noqa: E402

FIELD_ORDER = ["front_left", "front_center", "front_right", "rear"]


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", default="/dev/ttyACM0", help="ESP32 serial port")
    parser.add_argument("--baud", type=int, default=115200)
    parser.add_argument("--readings", type=int, default=300,
                        help="SONAR_ALL polls per sensor")
    parser.add_argument("--interval_ms", type=int, default=200,
                        help="poll interval in ms")
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    link = SerialLink(args.port, args.baud, rx_timeout_s=0.5)
    client = Esp32LinkClient(link, default_timeout_s=0.5, retries=2)
    try:
        client.open()
    except LinkError as exc:
        print(f"ERROR opening {args.port}: {exc}")
        return 2

    samples: dict[str, list[float]] = {k: [] for k in FIELD_ORDER}
    noecho: dict[str, int] = {k: 0 for k in FIELD_ORDER}
    t0 = time.time()
    print(f"calib_started t0={t0:.3f} target_per_sensor={args.readings} "
          f"interval={args.interval_ms}ms", flush=True)

    try:
        n = 0
        while min(len(samples[k]) for k in FIELD_ORDER) < args.readings:
            raw = client.read_sonar()
            n += 1
            for k in FIELD_ORDER:
                cm = raw.get(k)
                if cm is not None:
                    samples[k].append(float(cm))
                else:
                    noecho[k] += 1
                    samples[k].append(float("nan"))
            if n % 50 == 0:
                got = {k: len(samples[k]) for k in FIELD_ORDER}
                print(f"[{n:03d}] t={time.time()-t0:.1f}s per_sensor={got}", flush=True)
            time.sleep(args.interval_ms / 1000.0)
            if time.time() - t0 > 600:
                print("ABORT: exceeded 600s collection window", flush=True)
                break
    except LinkError as exc:
        print(f"ERROR during collection: {exc}")
        client.close()
        return 1
    client.close()

    print("\n=== STATIC CALIBRATION REPORT (objects ~15 cm, static bench) ===")
    print(f"total_polls={n} duration_s={time.time()-t0:.1f}")
    print(f"{'sensor':<12} {'valid':>6} {'noecho':>6} {'min':>7} {'max':>7} "
          f"{'median':>7} {'mean':>8} {'stdev':>7} {'consistent~15cm':>16}")
    for k in FIELD_ORDER:
        vals = [x for x in samples[k] if not math_isnan(x)]
        noe = noecho[k]
        if not vals:
            print(f"{k:<12} {0:>6} {noe:>6} {'---':>7} {'---':>7} {'---':>7} "
                  f"{'---':>8} {'---':>7} {'NO-OBJECT':>16}")
            continue
        mn = min(vals)
        mx = max(vals)
        med = statistics.median(vals)
        mean = statistics.mean(vals)
        sd = statistics.stdev(vals) if len(vals) > 1 else 0.0
        consistent = "YES" if mn >= 10.0 and mx <= 20.0 else "CHECK"
        print(f"{k:<12} {len(vals):>6} {noe:>6} {mn:>7.1f} {mx:>7.1f} "
              f"{med:>7.1f} {mean:>8.1f} {sd:>7.2f} {consistent:>16}")
    print("=== END CALIBRATION ===")
    return 0


def math_isnan(x: float) -> bool:
    return x != x


if __name__ == "__main__":
    raise SystemExit(main())