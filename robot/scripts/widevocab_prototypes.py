"""Bake our everyday-word list into embedding prototypes with a pretrained model.

Nothing is trained: an already-trained open-source CLIP-style text encoder is run
once on the development host over `configs/vision_wide_groups.txt`, and the
result is a small float32 matrix the Pi can dot-product against an image
embedding. The Pi never needs torch, transformers, or a text tower.

    PYTHONPATH=. python scripts/widevocab_prototypes.py \
        --groups configs/vision_wide_groups.txt \
        --text-onnx /path/mc_t32.onnx --tokenizer /path/tok.json \
        --visual-onnx /path/mc_v32.onnx --images "/path/imgs/*.jpg" \
        --out models/wideclip.f32.npy

The alias rules and the rival report are the point of this script, not plumbing:
a list that puts "headphones" and "earphones" in separate slots makes the robot
name the same object two different ways, and a list whose nearest rival sits at
cosine 0.99 is a list that cannot honestly be confident.
"""
from __future__ import annotations

import argparse
import glob
import json
from collections import defaultdict
from pathlib import Path

# Pad id for these exports: the fixed 77-token positional table rejects other
# lengths, and padding with the vocab-size id collapses every embedding together.
PAD_ID = 0
SEQUENCE = 77
TEMPLATES = (
    "a photo of {}",
    "{}",
    "a photo of a {} on a table",
    "a photo of a person holding a {} in their hand",
)


def parse_groups(path: Path) -> dict[str, list[str]]:
    groups: dict[str, list[str]] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#") or "|" not in line:
            continue
        name, _, rest = line.partition("|")
        aliases = [a.strip().lower() for a in rest.split(",") if a.strip()]
        canonical = name.strip().lower()
        if not aliases:
            aliases = [canonical]
        if canonical not in groups:
            groups[canonical] = []
        for alias in aliases:
            if alias not in groups[canonical]:
                groups[canonical].append(alias)
    return groups


def resolve_rivals(groups: dict[str, list[str]]) -> tuple[dict[str, list[str]], list[str]]:
    """Drop an alias shared by several things; one word must not name two."""
    owners: dict[str, set[str]] = defaultdict(set)
    for canonical, aliases in groups.items():
        for alias in aliases:
            owners[alias].add(canonical)
    dropped: list[str] = []
    clean: dict[str, list[str]] = {}
    for canonical, aliases in groups.items():
        kept = []
        for alias in aliases:
            if len(owners[alias]) > 1 and alias != canonical:
                dropped.append(f"{alias} (shared by {sorted(owners[alias])})")
                continue
            kept.append(alias)
        clean[canonical] = kept or [canonical]
    return clean, dropped


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--groups", required=True, type=Path)
    ap.add_argument("--text-onnx", required=True)
    ap.add_argument("--tokenizer", required=True)
    ap.add_argument("--visual-onnx", default="")
    ap.add_argument("--images", default="", help="space separated paths or globs")
    ap.add_argument("--out", required=True, type=Path)
    args = ap.parse_args()

    import numpy as np
    import onnxruntime as ort
    import tokenizers

    groups = parse_groups(args.groups)
    clean, dropped = resolve_rivals(groups)
    names = sorted(clean)
    prompts = [template.format(alias)
               for name in names
               for alias in clean[name]
               for template in TEMPLATES]
    index = []
    cursor = 0
    for name in names:
        count = len(clean[name]) * len(TEMPLATES)
        index.append((name, cursor, cursor + count))
        cursor += count

    options = ort.SessionOptions()
    options.log_severity_level = 3
    text = ort.InferenceSession(args.text_onnx, sess_options=options,
                                providers=["CPUExecutionProvider"])
    tok = tokenizers.Tokenizer.from_file(args.tokenizer)
    tok.no_truncation()

    ids = np.full((len(prompts), SEQUENCE), PAD_ID, dtype=np.int64)
    for row, prompt in enumerate(prompts):
        toks = tok.encode(prompt).ids[:SEQUENCE - 2]
        ids[row, :len(toks)] = toks
    raw = text.run(None, {text.get_inputs()[0].name: ids})[0]
    raw = raw / np.linalg.norm(raw, axis=-1, keepdims=True)
    prototypes = np.stack([raw[start:end].mean(axis=0)
                           for _, start, end in index]).astype(np.float32)
    prototypes /= np.linalg.norm(prototypes, axis=-1, keepdims=True)

    similarity = prototypes @ prototypes.T
    np.fill_diagonal(similarity, -1.0)
    rivals = []
    for row, (name, _s, _e) in enumerate(index):
        best = int(similarity[row].argmax())
        rivals.append((name, names[best], round(float(similarity[row, best]), 3)))
    rivals.sort(key=lambda item: -item[2])

    args.out.parent.mkdir(parents=True, exist_ok=True)
    np.save(args.out, prototypes)
    sidecar = args.out.with_suffix(".json")
    sidecar.write_text(json.dumps({
        "model": {"text_onnx": str(args.text_onnx), "visual_onnx": args.visual_onnx,
                  "tokenizer": str(args.tokenizer)},
        "templates": list(TEMPLATES), "pad_id": PAD_ID, "sequence": SEQUENCE,
        "names": names, "prompts_per_name": {n: len(clean[n]) * len(TEMPLATES)
                                            for n in names},
        "dropped_shared_aliases": sorted(set(dropped)),
        "nearest_rivals": rivals[:15],
    }, indent=2), encoding="utf-8")
    print(f"prototypes={prototypes.shape} names={len(names)} -> {args.out}")
    print(f"dropped shared aliases: {len(set(dropped))}")
    print("closest pairs (a pair above ~0.95 cannot be told apart by this model):")
    for name, other, score in rivals[:10]:
        print(f"   {name} vs {other}: {score}")

    if args.visual_onnx and args.images:
        import cv2

        vision = ort.InferenceSession(args.visual_onnx, sess_options=options,
                                      providers=["CPUExecutionProvider"])
        files = sorted(p for pattern in args.images.split()
                       for p in glob.glob(pattern))
        hits = 0
        for path in files:
            frame = cv2.imread(path)
            if frame is None:
                continue
            h, w = frame.shape[:2]
            scale = 256.0 / min(h, w)
            resized = cv2.resize(frame, (max(1, int(w * scale)), max(1, int(h * scale))))
            y = (resized.shape[0] - 256) // 2
            x = (resized.shape[1] - 256) // 2
            crop = resized[y:y + 256, x:x + 256][:, :, ::-1]
            blob = crop.astype(np.float32).transpose(2, 0, 1)[None] / 255.0
            e = vision.run(None, {vision.get_inputs()[0].name: blob})[0]
            e = e / np.linalg.norm(e, axis=-1, keepdims=True)
            scores = (e @ prototypes.T)[0]
            order = np.argsort(-scores)[:3]
            wanted = Path(path).stem.lower().replace("_", " ")
            hit = names[int(order[0])] == wanted
            hits += int(hit)
            print(f"{wanted:>12}: {'HIT ' if hit else '    '}"
                  + ", ".join(f"{names[j]} {scores[j]:.3f}" for j in order))
        print(f"top1 {hits}/{len(files)} named photos")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
