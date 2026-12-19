"""Check a baked-vocabulary ONNX against named photos using the runtime decoder.

The file name is the ground truth (box.jpg is a box), so this reports top-1 as a
count, not a feeling, and prints the runner-up scores. It is the same
`decode_yolo` path the service uses, so a pass here means the decode and the
class list agree - it does not mean the object was seen on the robot's own eye.

    PYTHONPATH=. venv/bin/python scripts/widevocab_check.py \
        --onnx models/wide416.onnx --classes configs/vision_wide_vocab.txt \
        --images "/tmp/photos/*.jpg"
"""
from __future__ import annotations

import argparse
import glob
from pathlib import Path

from app.perception.vision.onnxdetect import OnnxDetector, decode_yolo, letterbox


def read_classes(path: Path) -> tuple[str, ...]:
    words = [line.strip() for line in path.read_text(encoding="utf-8").splitlines()]
    return tuple(word for word in words if word)


def expand(patterns: str) -> list[Path]:
    files: list[Path] = []
    for pattern in patterns.split():
        files.extend(Path(found) for found in sorted(glob.glob(pattern))
                     if Path(found).is_file())
    return files


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--onnx", required=True)
    ap.add_argument("--classes", required=True, type=Path)
    ap.add_argument("--images", required=True, help="space separated paths or globs")
    ap.add_argument("--conf", type=float, default=0.05)
    ap.add_argument("--top", type=int, default=3)
    args = ap.parse_args()

    import cv2

    classes = read_classes(args.classes)
    detector = OnnxDetector(args.onnx, conf_thr=args.conf, threads=4,
                            class_names=classes)
    detector.load()
    print(f"classes={len(classes)} input_size={detector.input_size} "
          f"load_s={detector.load_time_s}")

    files = expand(args.images)
    if not files:
        print("no images matched")
        return 2

    correct = 0
    for path in files:
        frame = cv2.imread(str(path))
        if frame is None:
            print(f"{path.name}: unreadable")
            continue
        blob, box = letterbox(frame, detector.input_size)
        raw = detector._session.run(None, {detector._feed_name: blob})[0]
        detections = decode_yolo(raw, box, conf_thr=args.conf, class_names=classes,
                                 input_size=detector.input_size)
        wanted = path.stem.lower().replace("_", " ")
        shown = ", ".join(f"{entry.class_id} {entry.confidence:.3f}"
                          for entry in detections[:args.top]) or "nothing above bar"
        hit = bool(detections) and detections[0].class_id.lower() == wanted
        correct += int(hit)
        print(f"{wanted:>14}: {'HIT ' if hit else '    '} {shown} "
              f"({detector.last_infer_ms:.0f} ms)")
    print(f"top1 {correct}/{len(files)} on {len(files)} named photos")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
