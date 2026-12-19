"""Export an already-trained open-vocabulary detector with our own word list.

Runs on the development host, never on the Pi and never inside the robot:
ultralytics and torch are not installed in the service venv on purpose.

    python scripts/export_widevocab.py --weights yolov8s-worldv2.pt \
        --classes configs/vision_wide_vocab.txt --imgsz 512 --out models/wide512.onnx

The class list is baked into the graph as text embeddings, so the exported file
needs no text tower and no torch at inference - only the 4 + N class scores the
existing ONNX decoder already handles. Nothing here touches a motor, the safety
gate, or a frame source.
"""
from __future__ import annotations

import argparse
from pathlib import Path


def read_classes(path: Path) -> list[str]:
    words = [line.strip() for line in path.read_text(encoding="utf-8").splitlines()]
    unique: list[str] = []
    for word in words:
        if word and word not in unique:
            unique.append(word)
    if len(unique) != len(words):
        raise SystemExit(f"duplicate words in {path}; the exported head must be unique")
    if not unique:
        raise SystemExit(f"{path} has no class names")
    return unique


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--weights", required=True)
    ap.add_argument("--classes", required=True, type=Path)
    ap.add_argument("--imgsz", type=int, default=640)
    ap.add_argument("--out", required=True, type=Path)
    args = ap.parse_args()

    from ultralytics import YOLO

    classes = read_classes(args.classes)
    print(f"classes={len(classes)} imgsz={args.imgsz} weights={args.weights}")

    model = YOLO(args.weights)
    model.model.set_classes(classes)
    path = model.export(format="onnx", imgsz=args.imgsz, simplify=True,
                        dynamic=False, opset=12)
    produced = Path(path)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    if produced.resolve() != args.out.resolve():
        produced.replace(args.out)

    import onnxruntime as ort

    session = ort.InferenceSession(str(args.out), providers=["CPUExecutionProvider"])
    for entry in session.get_inputs():
        print(f"input {entry.name} {entry.shape}")
    for entry in session.get_outputs():
        print(f"output {entry.name} {entry.shape}")
    print(f"out={args.out} bytes={args.out.stat().st_size}")
    print("vocabulary written into the graph; verify the class count against the "
          "output channels before any answer is trusted")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
