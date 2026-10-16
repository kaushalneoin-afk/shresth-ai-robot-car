"""Look at one image with the fast vision tiers and print what they claim.

Diagnostic for the tier chosen by `vision_tier_bench.py`: it reports model load
time, per-frame inference time, and the actual labelled detections, so a
"detector works" claim is backed by printed class names and scores rather than
a box count.

    python3 scripts/vision_look_probe.py --image models/bench/bus.jpg
    python3 scripts/vision_look_probe.py --role human --reps 3

Vision only. Never opens the serial link and sends no motor command.
"""

from __future__ import annotations

import argparse
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def _now_ms() -> float:
    return time.perf_counter() * 1000.0


def _mem_available_mb() -> int:
    try:
        for line in open("/proc/meminfo"):
            if line.startswith("MemAvailable"):
                return int(line.split()[1]) // 1024
    except OSError:
        return -1
    return -1


def _temp_c() -> float:
    try:
        with open("/sys/class/thermal/thermal_zone0/temp") as fh:
            return int(fh.read().strip()) / 1000.0
    except (OSError, ValueError):
        return -1.0


def load_image(path: str):
    import cv2

    image = cv2.imread(path)
    if image is None:
        raise SystemExit(f"cannot read image: {path}")
    return image


def grab_role(role: str):
    from app.config.loader import load_robot_config
    from app.perception.vision.multicam import build_multicam_pipeline

    cfg = load_robot_config(None)
    pipeline = build_multicam_pipeline(cfg.vision, mode="hardware-test")
    pipeline.open()
    try:
        return pipeline.channel(role).grab()
    finally:
        pipeline.close()


def report_fast_tiers(image, label: str, reps: int) -> None:
    """Time the deterministic tiers (colour, finger geometry) on one frame."""
    from app.perception.vision.colour import dominant_colour
    from app.perception.vision.hands import FingerCounter, HandRead, skin_mask

    counter = FingerCounter(window=3, agreement=2)
    timings: dict[str, list[float]] = {"colour": [], "skin mask (full)": [], "hand read": []}
    read = HandRead(False, None, 0.0, "no-frames")
    mask = None
    for _ in range(max(1, reps)):
        started = _now_ms()
        colour = dominant_colour(image)
        timings["colour"].append(_now_ms() - started)

        started = _now_ms()
        mask = skin_mask(image)
        timings["skin mask (full)"].append(_now_ms() - started)

        started = _now_ms()
        read = counter.observe(image)
        timings["hand read"].append(_now_ms() - started)

    h, w = image.shape[0], image.shape[1]
    print(f"--- fast tiers {label}  {w}x{h} ---")
    for name, values in timings.items():
        print(f"    {name:<10} median={statistics.median(values):.1f}ms "
              f"max={max(values):.1f}ms")
    print(f"    colour: {colour.name} fraction={colour.fraction} "
          f"confident={colour.confident} sat={colour.saturation} val={colour.value}")
    print(f"    skin pixels={int(mask.sum()) / mask.size:.3f} of frame")
    print(f"    hand: {read.spoken()} (reason={read.reason}, "
          f"confidence={read.confidence})")


def report(detector, image, label: str, reps: int) -> None:
    started = _now_ms()
    detections = detector.detect(image)
    first_ms = _now_ms() - started
    times = []
    for _ in range(max(0, reps - 1)):
        started = _now_ms()
        detections = detector.detect(image)
        times.append(_now_ms() - started)
    load = getattr(detector, "load_time_s", None)
    h, w = image.shape[0], image.shape[1]
    print(f"--- {label}  {w}x{h} ---")
    print(f"    load={load if load is not None else 'already loaded'}s "
          f"first={first_ms:.0f}ms "
          f"steady={'n/a' if not times else f'{statistics.median(times):.0f}ms'} "
          f"mem={_mem_available_mb()}MB temp={_temp_c():.1f}C")
    if not detections:
        print("    detections: none above threshold")
        return
    for det in detections:
        box = (f"[{det.x_min:.3f},{det.y_min:.3f},{det.x_max:.3f},{det.y_max:.3f}]")
        print(f"    {det.class_id:<16} conf={det.confidence:.3f} bbox={box}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", action="append", default=[],
                        help="image file to look at (repeatable)")
    parser.add_argument("--role", default="", help="capture from this camera role instead")
    parser.add_argument("--model", default="models/yolo11n.onnx")
    parser.add_argument("--conf", type=float, default=0.25)
    parser.add_argument("--threads", type=int, default=1)
    parser.add_argument("--reps", type=int, default=3)
    parser.add_argument("--fast", action="store_true",
                        help="run the deterministic colour/finger tiers instead of the model")
    parser.add_argument("--both", action="store_true",
                        help="run the model and the deterministic tiers")
    args = parser.parse_args()

    images: list[tuple[str, object]] = []
    import numpy as np

    for name in args.image:
        images.append((name, load_image(name)))
    if args.role:
        frame = grab_role(args.role)
        if frame is None:
            print(f"no frame from role={args.role}", file=sys.stderr)
            return 1
        images.append((f"live:{args.role}", np.asarray(frame.array)))
    if not images:
        print("give --image or --role", file=sys.stderr)
        return 1

    if args.fast and not args.both:
        for label, image in images:
            report_fast_tiers(image, label, args.reps)
        return 0

    from app.perception.vision.onnxdetect import OnnxDetector

    path = Path(args.model)
    if not path.is_absolute():
        path = Path(__file__).resolve().parents[1] / path
    detector = OnnxDetector(path, conf_thr=args.conf, threads=args.threads)
    if not detector.available():
        print(f"detector unavailable at {path}", file=sys.stderr)
        return 1

    for label, image in images:
        report(detector, image, label, args.reps)
        if args.both:
            report_fast_tiers(image, label, args.reps)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
