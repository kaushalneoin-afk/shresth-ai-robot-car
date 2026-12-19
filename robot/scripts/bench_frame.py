"""Framing bench: score a USB frame for room coverage, focus and hand visibility.

Run on the board (captures through the deployed pipeline) or against a saved
file with --from-file, so the baseline and every new position use one metric.
"""
import argparse
import json
import os
import sys

import cv2
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if os.path.isdir(os.path.join(ROOT, "app")):
    sys.path.insert(0, ROOT)


def lap_var(g):
    return float(cv2.Laplacian(g, cv2.CV_64F).var())


def metrics(frame):
    from app.perception.vision.hands import skin_mask

    g = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    h, w = g.shape
    q = {}
    for name, (ys, xs) in {
        "TL": (slice(0, h // 2), slice(0, w // 2)),
        "TR": (slice(0, h // 2), slice(w // 2, w)),
        "BL": (slice(h // 2, h), slice(0, w // 2)),
        "BR": (slice(h // 2, h), slice(w // 2, w)),
    }.items():
        q[name] = round(lap_var(g[ys, xs]), 1)

    mask = skin_mask(frame)
    binary = mask.astype(bool).astype(np.uint8)
    skin_area = float(binary.mean())
    hand_sharp = None
    hand_box = None
    if skin_area >= 0.005:
        ys, xs = np.nonzero(binary)
        y0, y1, x0, x1 = ys.min(), ys.max(), xs.min(), xs.max()
        hand_box = [int(x0), int(y0), int(x1 - x0), int(y1 - y0)]
        crop = g[y0:y1 + 1, x0:x1 + 1]
        if crop.size > 100:
            hand_sharp = round(lap_var(crop), 1)

    try:
        from app.perception.vision import defects
        ev = defects.count_fingers(mask)
        fingers = {"present": ev.present, "fingers": ev.fingers, "reason": ev.reason,
                   "area_fraction": round(ev.area_fraction, 4)}
    except Exception as exc:  # the counter is not the subject of this bench
        fingers = {"error": f"{type(exc).__name__}: {exc}"}

    edges = cv2.Canny(g, 60, 160)
    return {
        "dimensions": f"{w}x{h}",
        "mean_grey": round(float(g.mean()), 1),
        "std_grey": round(float(g.std()), 1),
        "clipped_white_pct": round(float((g > 250).mean()) * 100, 2),
        "crushed_black_pct": round(float((g < 10).mean()) * 100, 2),
        "near_object_dark_pct": round(float((g < 70).mean()) * 100, 2),
        "edge_density_pct": round(float((edges > 0).mean()) * 100, 2),
        "sharpness_full": round(lap_var(g), 1),
        "sharpness_quadrants": q,
        "skin_area_pct": round(skin_area * 100, 2),
        "hand_bounding_box": hand_box,
        "hand_sharpness": hand_sharp,
        "background_sharpness_minus_hand": None if hand_sharp is None
        else round(lap_var(g) - hand_sharp, 1),
        "finger_counter": fingers,
    }


def capture(n=25):
    from app.config.loader import load_robot_config
    from app.config.models import CameraRoleConfig
    from app.perception.vision.camera import list_libcamera_cameras
    from app.perception.vision.multicam import build_multicam_pipeline

    cfg = load_robot_config()
    v = cfg.vision.model_copy(update={"ground_camera": CameraRoleConfig(enabled=False)})
    pipe = build_multicam_pipeline(v, cameras=list_libcamera_cameras(), mode="vision-only")
    pipe.open()
    ch = pipe.channel("human")
    real = []
    for _ in range(n):
        f = ch.grab()
        if f is not None and not f.simulated:
            real.append(f.array)
    status = ch.status()
    pipe.close()
    if not real:
        raise SystemExit(json.dumps({"fatal": "no real frames", "status": str(status)}))
    return real[-1], {"simulated": status.get("simulated"),
                      "resolution": status.get("resolution"),
                      "real_frames": len(real)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--from-file")
    ap.add_argument("--save")
    ap.add_argument("--label", default="frame")
    args = ap.parse_args()

    meta = {}
    if args.from_file:
        frame = cv2.imread(args.from_file)
        if frame is None:
            raise SystemExit(f"cannot read {args.from_file}")
        meta["source"] = args.from_file
    else:
        frame, meta = capture()
        meta["source"] = "deployed human_camera pipeline"

    if args.save:
        cv2.imwrite(args.save, frame, [cv2.IMWRITE_JPEG_QUALITY, 95])
        meta["saved"] = args.save

    print(json.dumps({"label": args.label, **meta, **metrics(frame)}, indent=1))


if __name__ == "__main__":
    main()
