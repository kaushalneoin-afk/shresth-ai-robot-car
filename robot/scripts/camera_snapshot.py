"""Camera snapshot: save one frame to disk (safe, read-only).

Writes a PNG via numpy directly (no OpenCV required). When the frame is
simulated the filename and a watermark line in the console make that explicit.

Examples (from robot/):
    python scripts/camera_snapshot.py --out snap.png
    python scripts/camera_snapshot.py --out snap.png --exposure-us 20000
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from app.config.loader import load_robot_config  # noqa: E402
from app.perception.vision.camera import build_camera_backend, write_png  # noqa: E402


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default="camera_snapshot.png",
                        help="output PNG path")
    parser.add_argument("--exposure-us", type=int, default=0,
                        help="fixed exposure in microseconds (0 = auto)")
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    config = load_robot_config()
    backend = build_camera_backend(config.vision)
    if args.exposure_us:
        backend.configure(config.vision.width, config.vision.height,
                          config.vision.fps, args.exposure_us)

    frame = backend.grab()
    if frame is None:
        print("ERROR: could not grab a frame")
        backend.close()
        return 1

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    write_png(out, frame.array)
    print(f"saved: {out.absolute()} ({frame.width}x{frame.height})")
    print(f"simulated: {frame.simulated}"
          + (" (SIMULATED frame - no camera detected)" if frame.simulated else " (real capture)"))
    backend.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
