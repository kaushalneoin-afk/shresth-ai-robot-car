"""Camera hardware detection + capture test (safe, read-only).

Reports whether a real camera is detected on this host. When no camera is
present it drives the simulated backend and labels every value SIMULATED
(never fabricates hardware truth — AGENTS.md).

Examples (from robot/):
    python scripts/camera_test.py
    python scripts/camera_test.py --frames 10
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from app.config.loader import load_robot_config  # noqa: E402
from app.perception.vision.camera import (  # noqa: E402
    SIMULATED_FRAME_NOTE,
    PiCameraBackend,
    SimulatedCameraBackend,
    camera_detected,
)


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--frames", type=int, default=5,
                        help="frames to capture in the check loop")
    parser.add_argument("--exposure-us", type=int, default=0,
                        help="fixed exposure in microseconds (0 = auto)")
    return parser.parse_args()


def _frame_stats(frame) -> str:
    arr = frame.array
    return (f"{frame.width}x{frame.height} dtype={arr.dtype} "
            f"mean={arr.mean():.1f} min={arr.min()} max={arr.max()} "
            f"simulated={frame.simulated}")


def main() -> int:
    args = _parse_args()
    config = load_robot_config()

    print(f"mode                     : {config.mode}")
    print(f"camera.enabled (config)  : {config.vision.enabled}")
    print(f"camera_detected (probe)  : {camera_detected()}")

    if camera_detected():
        try:
            backend = PiCameraBackend()
            backend.open()
            backend.configure(config.vision.width, config.vision.height,
                              config.vision.fps, args.exposure_us or config.vision.exposure_us)
        except Exception as exc:  # noqa: BLE001
            print(f"REAL camera open FAILED: {exc}")
            print("Falling back to SIMULATED frames only.")
            backend = None
    else:
        print("No camera device detected — using SIMULATED backend.")
        backend = None

    if backend is None:
        backend = SimulatedCameraBackend()
        backend.open()
        backend.configure(config.vision.width, config.vision.height,
                          config.vision.fps, args.exposure_us or config.vision.exposure_us)

    print(f"configured               : {config.vision.width}x{config.vision.height} "
          f"@{config.vision.fps}fps exposure={args.exposure_us or config.vision.exposure_us}us")
    if backend.simulated:
        print(f"note                     : {SIMULATED_FRAME_NOTE}")

    ok_frames = 0
    failed = 0
    frames = []
    for _ in range(args.frames):
        frame = backend.grab()
        if frame is None:
            failed += 1
            print("grab: FAILED (None)")
            continue
        ok_frames += 1
        frames.append(frame.array)
        print(f"grab: ok frames={ok_frames} {_frame_stats(frame)}")

    health_ok, cap, fail = backend.health()
    print(f"health                   : ok={health_ok} captured={cap} failed={fail}")
    print(f"capture_result           : {'OK' if ok_frames == args.frames else 'PARTIAL/FAILED'} "
          f"({ok_frames}/{args.frames})")
    print(f"simulated                : {backend.simulated}")
    print("Camera test complete.")
    backend.close()
    return 0 if ok_frames == args.frames else 1


if __name__ == "__main__":
    raise SystemExit(main())
