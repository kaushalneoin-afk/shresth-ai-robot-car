"""Vision diagnostics: run the full pipeline and print structured perception.

Drives capture -> preprocess -> detect -> track -> count -> scene and prints
the documented perception contract plus FPS/CPU/RAM. Safe and read-only; the
vision subsystem never issues motor commands. Simulated frames are labelled.

Examples (from robot/):
    python scripts/vision_diagnostics.py --frames 10
    python scripts/vision_diagnostics.py --frames 10 --json
    python scripts/vision_diagnostics.py --frames 10 --model motion
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from app.config.loader import load_robot_config  # noqa: E402
from app.perception.vision.camera import camera_detected  # noqa: E402
from app.perception.vision.monitor import Monitor  # noqa: E402
from app.perception.vision.pipeline import build_pipeline  # noqa: E402


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--frames", type=int, default=10,
                        help="frames to process (simulated feed is deterministic)")
    parser.add_argument("--model", default=None,
                        help="override detection model (simulated|motion)")
    parser.add_argument("--json", action="store_true",
                        help="emit final report as JSON")
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    config = load_robot_config()
    if args.model:
        config.vision.detection_model = args.model

    print(f"vision mode       : {config.mode}")
    print(f"camera_detected   : {camera_detected()}")
    print(f"detection_model   : {config.vision.detection_model}")
    print(f"frame             : {config.vision.width}x{config.vision.height} "
          f"@{config.vision.fps}fps")

    pipeline = build_pipeline(config.vision)
    pipeline.open()
    monitor = Monitor()
    reports = []
    for idx in range(args.frames):
        frame = pipeline._grab()
        monitor.tick()
        report = pipeline.process(frame)
        reports.append(report)
        line = (f"[{idx+1:03d}] fps={report.health.fps if report.health else 0:5.1f} "
                f"objects={len(report.objects)} obstacles={len(report.obstacles)} "
                f"people={len(report.people)} tracked={len(report.tracked_objects)} "
                f"conf={report.confidence:.2f} sim={report.simulated} :: "
                f"{report.scene_description}")
        print(line)
    best = max(reports, key=lambda r: r.confidence)

    res = monitor.sample()
    print("\n--- FINAL RESULT ---")
    print(f"best_confidence   : {best.confidence:.2f}")
    print(f"host resources    : fps_est={res.fps} cpu={res.cpu_percent}% "
          f"ram={res.ram_percent}%")
    health = pipeline.health()
    print(f"health            : ok={health.ok} frames_ok={health.frames_captured} "
          f"failed={health.frames_failed} fps={health.fps}")
    print(f"status            : {'OK' if best.simulated is False else 'SIMULATED'}")
    print("perception (json) :")
    print(json.dumps(best.to_dict(), indent=2))
    if best.simulated:
        print("NOTE: all outputs above are SIMULATED - no camera detected.")
    pipeline.close()
    return 0 if args.frames > 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
