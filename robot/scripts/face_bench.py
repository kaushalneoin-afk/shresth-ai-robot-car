"""Face bench: what does the human camera actually see, and would the greeter speak?

Run on the board with the robot service stopped (the USB camera is an exclusive
device — see docs/HARDWARE_BASELINE.md), with a person standing in front of it:

    sudo systemctl stop shresth-robot
    python3 scripts/face_bench.py --looks 12 --save-dir /tmp/face_bench
    sudo systemctl start shresth-robot

Each look reports three separate facts, because they fail for different reasons:
- how many faces YuNet found and their raw detector scores (aim, distance,
  light, focus), at `--detector-score` (default: the configured cut);
- what the production registry decided about the primary face (name, cosine
  score, reason) — the answer to "would the robot have greeted?";
- the wall time of the look, so a latency claim is a measurement.

Frames are only ever saved or scored when they are real: a `simulated` frame is
reported as such and dropped, never counted as a face (AGENTS.md rule 2).
Nothing here opens the serial link or sends a motor command; the camera
pipeline is built in `vision-only` mode explicitly for that reason.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from app.config.loader import get_project_root, load_robot_config  # noqa: E402
from app.perception.vision.faces import FaceRegistry  # noqa: E402

# Sets how many raw frames the channel discards before the first look, so
# auto-exposure has settled. A bench cadence, not a device tunable.
_DEFAULT_SETTLE = 6


def _abs(root: Path, value: str) -> str:
    path = Path(value).expanduser()
    return str(path if path.is_absolute() else root / path)


def build_registry(cfg) -> FaceRegistry:
    """Mirror the runtime's registry construction, config values only."""
    root = Path(get_project_root())
    return FaceRegistry(
        directory=_abs(root, cfg.reference_dir),
        detector_path=_abs(root, cfg.detector_model),
        recogniser_path=_abs(root, cfg.recogniser_model),
        threshold=cfg.threshold,
        detector_score=cfg.detector_score,
        area_tie_ratio=cfg.face_area_tie_ratio,
    )


def read_images(directory: str) -> list:
    """Every supported photo in one folder, as BGR frames, in filename order.

    Used to score the enrolment references themselves, which needs no camera and
    so no service downtime: a reference that the recogniser cannot score is a
    broken identity, and that is worth knowing before blaming the aim.
    """
    import cv2

    from app.perception.vision.faces import SUPPORTED_SUFFIXES

    root = Path(directory)
    if not root.is_dir():
        raise SystemExit(f"not a directory: {directory}")
    frames = []
    for path in sorted(root.iterdir()):
        if path.name.startswith(".") or not path.name.lower().endswith(SUPPORTED_SUFFIXES):
            continue
        image = cv2.imread(str(path))
        if image is None:
            raise SystemExit(f"cannot read image: {path}")
        frames.append((path.name, image))
    if not frames:
        raise SystemExit(f"no supported photos in {directory}")
    return frames


def grab_frames(lookers: int, interval_s: float, role: str) -> tuple[list, dict]:
    """Real BGR frames from one role, plus the channel status. Never simulated."""
    from app.config.models import CameraRoleConfig
    from app.perception.vision.camera import list_libcamera_cameras
    from app.perception.vision.multicam import build_multicam_pipeline

    config = load_robot_config()
    other = "ground_camera" if role == "human" else "human_camera"
    vision = config.vision.model_copy(update={other: CameraRoleConfig(enabled=False)})
    pipe = build_multicam_pipeline(vision, cameras=list_libcamera_cameras(),
                                   mode="vision-only")
    pipe.open()
    channel = pipe.channel(role)
    frames: list = []
    try:
        for index in range(lookers + _DEFAULT_SETTLE):
            frame = channel.grab()
            if frame is None:
                continue
            if getattr(frame, "simulated", False):
                continue
            if index >= _DEFAULT_SETTLE:
                frames.append(frame.array)
                if interval_s > 0 and len(frames) < lookers:
                    time.sleep(interval_s)
        status = dict(channel.status() or {})
    finally:
        pipe.close()
    return frames, status


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--looks", type=int, default=10,
                        help="number of looks to score (default 10)")
    parser.add_argument("--interval-s", type=float, default=0.0,
                        help="seconds between looks; 0 grabs back-to-back")
    parser.add_argument("--role", default="human",
                        help="camera role to look through (default: human)")
    parser.add_argument("--detector-score", type=float, default=None,
                        help="override the configured YuNet score cut, to see how "
                             "near-miss faces score (narrow-or-widen for diagnosis "
                             "only; the greeter still uses the configured cut)")
    parser.add_argument("--save-dir", default="",
                        help="save every look with a face as a JPEG here")
    parser.add_argument("--save-all", action="store_true",
                        help="also save looks with no face")
    parser.add_argument("--images", default="",
                        help="score the photos in this folder instead of the "
                             "camera (no service downtime; used to check the "
                             "enrolment references themselves)")
    args = parser.parse_args()

    import cv2

    config = load_robot_config()
    cfg = config.vision.face_greeting
    score_cut = cfg.detector_score if args.detector_score is None else args.detector_score

    registry = build_registry(cfg)
    report = registry.load()
    if not registry.ready:
        print(json.dumps({"fatal": f"registry not ready: {registry.load_error}",
                          "report": report}, indent=1))
        return 2

    if args.images:
        named = read_images(args.images)
        frames = [image for _, image in named]
        labels = [name for name, _ in named]
        status = {"simulated": False, "source": args.images}
    else:
        frames, status = grab_frames(args.looks, max(0.0, args.interval_s), args.role)
        labels = [f"look{index}" for index in range(len(frames))]
    simulated = bool(status.get("simulated", True))
    if simulated or not frames:
        print(json.dumps({"fatal": "no real frames from this device",
                          "channel_status": status,
                          "note": "the service holds the camera, or the device is "
                                  "absent; nothing here is scored as a face"},
                         indent=1))
        return 2

    save_dir = Path(args.save_dir) if args.save_dir else None
    if save_dir:
        save_dir.mkdir(parents=True, exist_ok=True)

    looks: list[dict] = []
    for index, frame in enumerate(frames):
        started = time.perf_counter()
        h, w = frame.shape[:2]
        faces = registry.faces_above_cut(frame, score_cut)
        rows = []
        if faces is not None:
            for face in faces:
                rows.append({
                    "x": round(float(face[0]), 1), "y": round(float(face[1]), 1),
                    "w": round(float(face[2]), 1), "h": round(float(face[3]), 1),
                    "score": round(float(face[-1]), 3),
                })
        match = registry.recognize(frame)
        ms = (time.perf_counter() - started) * 1000.0
        row = {
            "look": index,
            "label": labels[index],
            "resolution": f"{w}x{h}",
            "detector_score_cut": float(score_cut),
            "faces_at_cut": len(rows),
            "boxes": rows,
            "production": {"name": match.name, "score": round(match.score, 4),
                            "reason": match.reason, "faces_in_frame": match.faces_in_frame},
            "latency_ms": round(ms, 1),
        }
        if args.images:
            from app.perception.vision.faces import identity_from_filename

            expected = identity_from_filename(labels[index])
            row["expected"] = expected
            row["self_match"] = match.name == expected
        keep = bool(rows) or args.save_all
        if save_dir and keep:
            name = (f"{labels[index]}_{match.reason}"
                    f"{'_' + match.name if match.name else ''}.jpg")
            cv2.imwrite(str(save_dir / name), frame, [cv2.IMWRITE_JPEG_QUALITY, 95])
            row["saved"] = str(save_dir / name)
        looks.append(row)

    face_looks = [row for row in looks if row["faces_at_cut"] > 0]
    recognized = [row for row in looks if row["production"]["reason"] == "ok"]
    summary = {
        "source": "SAVED_FILES" if args.images else "REAL_HARDWARE",
        "images": args.images or None,
        "role": None if args.images else args.role,
        "channel_status": {key: status.get(key) for key in
                           ("simulated", "resolution", "device", "fps") if key in status},
        "identities": report["identities"],
        "faces_seen_in_references": report["faces_seen"],
        "skipped_references": report["skipped"],
        "threshold": cfg.threshold,
        "detector_score_cut": float(score_cut),
        "looks": len(looks),
        "looks_with_face": len(face_looks),
        "looks_recognised": len(recognized),
        "self_matches": sum(1 for row in looks if row.get("self_match")) or None,
        "max_detector_score": max((max(b["score"] for b in r["boxes"])
                                   for r in face_looks), default=None),
        "best_match_score": max((r["production"]["score"] for r in looks
                                 if r["production"]["reason"] != "no-face"), default=None),
        "latency_ms": {"median": round(statistics.median(r["latency_ms"] for r in looks), 1),
                        "max": round(max(r["latency_ms"] for r in looks), 1)},
        "per_look": looks,
    }
    print(json.dumps(summary, indent=1))
    return 0 if recognized else 1


if __name__ == "__main__":
    sys.exit(main())
