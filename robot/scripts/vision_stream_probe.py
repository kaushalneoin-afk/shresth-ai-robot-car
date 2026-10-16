"""Measure the continuous latest-frame stream on the wired cameras (Pi only).

Section A of the real-time vision brief asks for proof that the cameras are
opened once, that a spoken question reads a cached frame instead of triggering a
capture, and that several consumers can read at once without wedging a USB
sensor. This script produces that measurement on the real board and labels
nothing it did not observe.

Nothing here drives a motor or touches GPIO: it is perception only.

Run on the Pi:
    ~/piebot/venv/bin/python scripts/vision_stream_probe.py --seconds 5
"""

from __future__ import annotations

import argparse
import os
import statistics
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.config.loader import load_robot_config  # noqa: E402
from app.hardware.real.backends import RealCamera  # noqa: E402


def _temp_c() -> str:
    try:
        out = subprocess.run(["vcgencmd", "measure_temp"], capture_output=True,
                             text=True, timeout=2.0).stdout.strip()
        return out or "n/a"
    except Exception:  # noqa: BLE001 - a missing tool is a fact, not a crash
        return "n/a"


def _mem_available_mb() -> str:
    try:
        with open("/proc/meminfo", encoding="utf-8") as handle:
            for line in handle:
                if line.startswith("MemAvailable:"):
                    return f"{int(line.split()[1]) // 1024} MB"
    except OSError:
        pass
    return "n/a"


def _describe(frame: dict) -> str:
    if not frame.get("ok"):
        return f"FAILED {frame.get('error')}"
    ages = frame.get("age_ms") or {}
    return (f"source={frame.get('source')} simulated={frame.get('simulated')} "
            f"stale={frame.get('stale')} newest={frame.get('newest_frame_ms')}ms "
            f"ages={ages} roles=" + ", ".join(
                f"{role}:{(status or {}).get('state')}"
                for role, status in (frame.get("roles") or {}).items()))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=float, default=4.0,
                        help="how long to run the concurrent readers")
    parser.add_argument("--reads", type=int, default=12,
                        help="how many sequential cache reads to time")
    args = parser.parse_args()

    cfg = load_robot_config()
    print(f"mode={cfg.mode} vision.enabled={cfg.vision.enabled} "
          f"cadence={cfg.vision.stream_cadence_s}s stale={cfg.vision.stream_stale_ms}ms "
          f"idle={cfg.vision.stream_idle_after_s}s")
    print(f"before: temp={_temp_c()} mem={_mem_available_mb()} "
          f"cpu={os.getloadavg()[0]:.2f}")

    camera = RealCamera(cfg.vision, mode="hardware-test")

    started = time.perf_counter()
    first = camera.grab()
    cold_ms = (time.perf_counter() - started) * 1000.0
    print(f"[1] first grab (opens cameras): {cold_ms:.1f} ms -> {_describe(first)}")
    if not first.get("ok"):
        print("no camera produced a frame; nothing else in this script can be "
              "measured, and nothing here claims otherwise")
        return 1

    stream = camera.stream
    grabs_after_first = stream.grabs

    warm: list[float] = []
    for _ in range(args.reads):
        started = time.perf_counter()
        camera.grab()
        warm.append((time.perf_counter() - started) * 1000.0)
        time.sleep(0.01)
    print(f"[2] {args.reads} sequential grabs: median "
          f"{statistics.median(warm):.2f} ms, max {max(warm):.2f} ms, "
          f"stream captures since first grab: {stream.grabs - grabs_after_first}")

    errors: list[str] = []
    stop = threading.Event()

    def reader(index: int) -> None:
        local_errors = []
        while not stop.is_set():
            try:
                got = camera.grab()
                if not got.get("ok") and got.get("error"):
                    local_errors.append(str(got["error"])[:80])
            except Exception as exc:  # noqa: BLE001
                local_errors.append(f"{type(exc).__name__}: {exc}")
            time.sleep(0.02)
        errors.extend(local_errors)

    threads = [threading.Thread(target=reader, args=(i,), name=f"reader-{i}")
               for i in range(3)]
    for thread in threads:
        thread.start()
    time.sleep(args.seconds)
    stop.set()
    for thread in threads:
        thread.join(timeout=3.0)
    alive_alone = camera.grab()
    print(f"[3] {len(threads)} concurrent readers for {args.seconds:.1f}s: "
          f"{len(errors)} errors; stream still works -> {_describe(alive_alone)}")
    if errors:
        print("    " + " | ".join(errors[:5]))

    # Staleness: stop the capture thread, wait past the limit, and see what a
    # caller is handed. Either the cached pixels come back labelled `stale` (the
    # stream keeps them but must not present them as now) or the backend
    # refreshes them for real; a silent pass of an old frame as current is the
    # only wrong answer, and `stale`/`newest` above is what rules it out.
    stream.stop()
    time.sleep((cfg.vision.stream_stale_ms / 1000.0) + 0.2)
    stale = camera.grab()
    print(f"[4] capture thread stopped, then waited past the limit: "
          f"{_describe(stale)}")

    print(f"[5] final: captures={stream.grabs} last_error={stream.last_error or '-'} "
          f"temp={_temp_c()} mem={_mem_available_mb()}")
    camera.close()
    print("closed cleanly")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
