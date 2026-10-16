"""Measure the candidate vision tiers on the board that has to run them.

Answers three questions with numbers, in this order:

1. CAPTURE  - how fast can each camera role really deliver frames, and is a
   continuous latest-frame source feasible at all.
2. TIERS    - what a deterministic fast path (colour, skin/hand geometry) and a
   small object detector (YOLO ONNX, OpenCV-DNN and ONNX Runtime, several input
   sizes and thread counts) actually cost on 4 Cortex-A72 cores.
3. COST     - RAM and die temperature while it happens, because this board has
   no fan and a previous session reset it under load.

Run on the Pi, in the robot venv::

    python3 scripts/vision_tier_bench.py --grabs 20
    python3 scripts/vision_tier_bench.py --roles human --sizes 320,640

Vision only. This script never opens the serial link and sends no motor command.
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

MODEL_CHOICES = ("yolov8n", "yolo11n")
BENCH_DIR = Path(__file__).resolve().parents[1] / "models" / "bench"


def _now_ms() -> float:
    return time.perf_counter() * 1000.0


def _mem_available_mb() -> int:
    try:
        for line in open("/proc/meminfo"):
            if line.startswith("MemAvailable"):
                return int(line.split()[1]) // 1024
    except OSError:
        pass
    return -1


def _temp_c() -> float:
    try:
        with open("/sys/class/thermal/thermal_zone0/temp") as fh:
            return int(fh.read().strip()) / 1000.0
    except (OSError, ValueError):
        return -1.0


def _stats(values: list[float]) -> str:
    if not values:
        return "no samples"
    ordered = sorted(values)
    p95 = ordered[min(len(ordered) - 1, int(0.95 * len(ordered)))]
    return (f"n={len(ordered)} median={statistics.median(ordered):.1f} "
            f"p95={p95:.1f} max={ordered[-1]:.1f}")


def _require_cv2():
    try:
        import cv2
    except ImportError as exc:  # pragma: no cover - board-only path
        raise SystemExit(
            f"cv2 is required on the board (apt install python3-opencv): {exc}"
        ) from exc
    return cv2


def capture_round(role: str, grabs: int) -> dict:
    """Time `grabs` real captures for one role and keep one frame as the test image."""
    from app.config.loader import load_robot_config
    from app.perception.vision.multicam import build_multicam_pipeline

    cfg = load_robot_config(None)
    cv2 = _require_cv2()
    pipeline = build_multicam_pipeline(cfg.vision, mode="hardware-test")
    pipeline.open()
    timings: list[float] = []
    failures = 0
    kept = None
    try:
        channel = pipeline.channel(role)
        for _ in range(grabs):
            started = _now_ms()
            frame = channel.grab()
            timings.append(_now_ms() - started)
            if frame is None or getattr(frame, "array", None) is None:
                failures += 1
            elif kept is None:
                kept = frame.array.copy()
        status = channel.status()
    finally:
        pipeline.close()
    saved = ""
    if kept is not None:
        BENCH_DIR.mkdir(parents=True, exist_ok=True)
        saved = str(BENCH_DIR / f"frame_{role}.jpg")
        cv2.imwrite(saved, kept)
    usable = [t for t in timings if t > 0]
    return {
        "role": role,
        "grab_ms": _stats(usable),
        "rough_fps": round(1000.0 / statistics.median(usable), 2) if usable else 0.0,
        "failures": failures,
        "state": status.get("state"),
        "resolution": status.get("resolution"),
        "simulated": status.get("simulated"),
        "saved": saved,
    }


def measure_primitives(image, cv2) -> list[str]:
    small = cv2.resize(image, (160, 120))
    hsv_small = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
    runs = {
        "resize->640": lambda: cv2.resize(image, (640, 640)),
        "bgr->hsv full": lambda: cv2.cvtColor(image, cv2.COLOR_BGR2HSV),
        "dominant hue (160x120)": lambda: int(
            numpy_bincount(hsv_small[:, :, 0])),
        "skin mask (YCrCb)": lambda: cv2.inRange(
            cv2.cvtColor(image, cv2.COLOR_BGR2YCrCb), (0, 135, 85), (255, 180, 135)),
        "contours of skin": lambda: count_contours(
            cv2.inRange(cv2.cvtColor(image, cv2.COLOR_BGR2YCrCb),
                        (0, 135, 85), (255, 180, 135)), cv2),
    }
    lines = []
    for name, fn in runs.items():
        times = []
        for _ in range(10):
            started = _now_ms()
            fn()
            times.append(_now_ms() - started)
        lines.append(f"  primitive {name:<24} {_stats(times)} ms")
    return lines


def numpy_bincount(hue_channel):
    import numpy as np

    return np.bincount(hue_channel.astype(np.uint8).reshape(-1), minlength=180).argmax()


def count_contours(mask, cv2):
    found, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    return len(found)


def letterbox(image, size, cv2):
    import numpy as np

    h, w = image.shape[:2]
    scale = min(size / h, size / w)
    nh, nw = max(1, int(round(w * scale))), max(1, int(round(h * scale)))
    canvas = np.full((size, size, 3), 114, np.uint8)
    canvas[:nh, :nw] = cv2.resize(image, (nw, nh))
    blob = canvas[:, :, ::-1].transpose(2, 0, 1).astype(np.float32) / 255.0
    return blob[None], scale, (nh, nw)


def measure_detector_cv2(image, path, sizes, threads, cv2) -> list[str]:
    lines = []
    for count in threads:
        net = cv2.dnn.readNetFromONNX(path)
        net.setPreferableBackend(cv2.dnn.DNN_BACKEND_OPENCV)
        net.setPreferableTarget(cv2.dnn.DNN_TARGET_CPU)
        cv2.setNumThreads(count)
        names = net.getUnconnectedOutLayersNames()
        for size in sizes:
            blob, _scale, _ = letterbox(image, size, cv2)
            times = []
            try:
                for _ in range(5):
                    started = _now_ms()
                    net.setInput(blob)
                    net.forward(names)
                    times.append(_now_ms() - started)
            except cv2.error as exc:
                lines.append(f"  {os.path.basename(path):<16} cv2dnn size={size:3d} "
                             f"threads={count} FAILED {str(exc)[:80]}")
                continue
            lines.append(f"  {os.path.basename(path):<16} cv2dnn size={size:3d} "
                         f"threads={count} {_stats(times)} ms "
                         f"mem={_mem_available_mb()}MB")
        del net
    return lines


def measure_detector_ort(image, path, sizes, threads) -> list[str]:
    """Time the shipping detector path (`OnnxDetector`) per size/thread setting."""
    from app.perception.vision.onnxdetect import OnnxDetector

    lines = []
    for count in threads:
        for size in sizes:
            detector = OnnxDetector(path, input_size=size, threads=count, conf_thr=0.35)
            try:
                detector.load()
            except Exception as exc:  # noqa: BLE001 - a bench row, not a crash
                lines.append(f"  {os.path.basename(path):<16} ort   threads={count} "
                             f"LOAD FAILED {str(exc)[:90]}")
                continue
            if detector.input_size != size:
                lines.append(f"  {os.path.basename(path):<16} ort   size={size:3d} "
                             f"threads={count} skipped: export is fixed at "
                             f"{detector.input_size}px")
                continue
            times, found = [], 0
            try:
                for _ in range(5):
                    started = _now_ms()
                    found = len(detector.detect(image))
                    times.append(_now_ms() - started)
            except Exception as exc:  # noqa: BLE001 - a bench row, not a crash
                lines.append(f"  {os.path.basename(path):<16} ort   size={size:3d} "
                             f"threads={count} RUN FAILED {str(exc)[:90]}")
                continue
            del detector
            lines.append(f"  {os.path.basename(path):<16} ort   size={size:3d} "
                         f"threads={count} {_stats(times)} ms boxes={found} "
                         f"mem={_mem_available_mb()}MB temp={_temp_c():.1f}C")
    return lines


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--grabs", type=int, default=20,
                        help="captures per role for the timing round (default 20)")
    parser.add_argument("--roles", default="human,ground",
                        help="comma list of camera roles to capture (default human,ground)")
    parser.add_argument("--sizes", default="320,640",
                        help="comma list of detector input sizes")
    parser.add_argument("--threads", default="1,4",
                        help="comma list of intra-op thread counts")
    parser.add_argument("--models", default=",".join(MODEL_CHOICES),
                        help="comma list of ONNX model names under models/")
    parser.add_argument("--image", default="",
                        help="skip capture and bench this JPEG instead")
    args = parser.parse_args()

    cv2 = _require_cv2()
    sizes = [int(s) for s in args.sizes.split(",") if s.strip()]
    threads = [int(s) for s in args.threads.split(",") if s.strip()]
    image = None
    report: dict = {"start_temp_c": _temp_c(), "start_mem_mb": _mem_available_mb()}

    if args.image:
        image = cv2.imread(args.image)
        if image is None:
            raise SystemExit(f"cannot read {args.image}")
        report["frames"] = [{"role": "file", "saved": args.image}]
    else:
        report["frames"] = []
        for role in [r.strip() for r in args.roles.split(",") if r.strip()]:
            print(f"=== capture role={role} ===", flush=True)
            result = capture_round(role, args.grabs)
            report["frames"].append(result)
            print(json.dumps(result, indent=2), flush=True)
            if image is None and result["saved"]:
                image = cv2.imread(result["saved"])

    if image is None:
        print("NO FRAME AVAILABLE - nothing to bench the tiers on", flush=True)
        return 1

    print(f"=== primitives on {image.shape[1]}x{image.shape[0]} ===", flush=True)
    for line in measure_primitives(image, cv2):
        print(line, flush=True)

    for name in [m.strip() for m in args.models.split(",") if m.strip()]:
        path = BENCH_DIR.parent / f"{name}.onnx"
        if not path.exists():
            print(f"  {name} MISSING at {path}", flush=True)
            continue
        print(f"=== detector {name} (cv2 dnn) ===", flush=True)
        for line in measure_detector_cv2(image, str(path), sizes, threads, cv2):
            print(line, flush=True)
        print(f"=== detector {name} (onnxruntime) ===", flush=True)
        for line in measure_detector_ort(image, str(path), sizes, threads):
            print(line, flush=True)

    print(f"end temp={_temp_c():.1f}C mem={_mem_available_mb()}MB "
          f"start temp={report['start_temp_c']:.1f}C "
          f"mem={report['start_mem_mb']}MB", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
