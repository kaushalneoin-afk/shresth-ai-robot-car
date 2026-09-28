"""Camera stream: show live frames with an ASCII preview (safe, read-only).

Mainly a vision-developer sanity tool for the Pi over SSH. Each line prints
frame health + a coarse brightness map so motion/scene changes are visible
without a GUI. Frames that fail are reported; simulated frames are labelled.

Examples (from robot/):
    python scripts/camera_stream.py --frames 30
    python scripts/camera_stream.py --frames 60 --exposure-us 20000
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from app.config.loader import load_robot_config  # noqa: E402
from app.perception.vision.camera import build_camera_backend  # noqa: E402

_CHARS = " .:-=+*#%@"


def _preview(array, cols: int = 40) -> str:
    import numpy as np

    if array is None or array.size == 0:
        return "<empty>"
    gray = array.mean(axis=-1) if array.ndim == 3 else array
    h, w = gray.shape
    ys = np.linspace(0, h - 1, 4).astype(int)
    xs = np.linspace(0, w - 1, cols).astype(int)
    block = gray[np.ix_(ys, xs)]
    block = (block - block.min()) / max(1e-6, (block.max() - block.min()))
    return "".join(_CHARS[min(len(_CHARS) - 1, int(v * (len(_CHARS) - 1 + 1e-6)))]
                   for v in block.flat)


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--frames", type=int, default=30,
                        help="number of frames to stream (default 30)")
    parser.add_argument("--exposure-us", type=int, default=0,
                        help="fixed exposure in microseconds (0 = auto)")
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    config = load_robot_config()
    backend = build_camera_backend(config.vision)
    exposure = args.exposure_us or config.vision.exposure_us

    print(f"camera stream: {config.vision.width}x{config.vision.height} "
          f"@{config.vision.fps}fps exposure={exposure}us "
          f"simulated={backend.simulated}")
    if backend.simulated:
        print("SIMULATED frame source - no camera detected.")

    failed = 0
    for idx in range(1, args.frames + 1):
        frame = backend.grab()
        if frame is None:
            failed += 1
            print(f"[{idx:03d}] FAILED (no frame)")
            continue
        print(f"[{idx:03d}] ({frame.width}x{frame.height} sim={frame.simulated}) "
              f"{_preview(frame.array)}")
    ok, cap, fail = backend.health()
    print(f"done: health_ok={ok} captured={cap} failed={fail} "
          f"grab_failed={failed}/{args.frames}")
    backend.close()
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
