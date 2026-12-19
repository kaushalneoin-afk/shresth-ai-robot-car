"""Enrol a person from the robot's OWN camera, into the folder the service reads.

Why this exists and not simply "take a better photo": measured on the bench, one
stationary face agrees with itself across live looks at 0.85-0.96 cosine, while
those same looks score only 0.24-0.38 against the same person's sharp phone
selfie (`docs/HARDWARE_BASELINE.md`). The recogniser is fine; the enrolment
domain is wrong. A fixed device should be enrolled from its own sensor, which is
what this does.

The service holds the camera exclusively, so run this with the service stopped:

    sudo systemctl stop shresth-robot
    PYTHONPATH=/home/krptech/piebot /usr/bin/python3 scripts/enrol_faces.py \
        --name Kaushal --frames 5
    sudo systemctl start shresth-robot

Files land as `<name>_1.jpg`, `<name>_2.jpg`... and the trailing number is a
frame index, not part of the identity, so five photographs are one person with
five templates. Existing photos are never overwritten: the next free index is
chosen. Perception only; no motor path (AGENTS.md).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[0]))

from face_bench import build_registry, grab_frames  # noqa: E402

from app.config.loader import get_project_root, load_robot_config  # noqa: E402
from app.perception.vision.faces import FaceRegistry  # noqa: E402


def slug(name: str) -> str:
    """`Aman Sir` -> `aman_sir`, the filename half of the identity."""
    return re.sub(r"[^a-z0-9]+", "_", name.strip().lower()).strip("_")


def next_index(directory: Path, stem: str) -> int:
    used = set()
    for suffix in (".jpg", ".jpeg", ".png"):
        for path in directory.glob(f"{stem}_*{suffix}"):
            tail = path.name[len(stem) + 1:-len(suffix)]
            if tail.isdigit():
                used.add(int(tail))
    return (max(used) + 1) if used else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--name", required=True,
                    help="how the robot should greet this person")
    ap.add_argument("--frames", type=int, default=5,
                    help="photographs to keep (default 5)")
    ap.add_argument("--dir", default="person_live",
                    help="reference folder to enrol into (default person_live)")
    ap.add_argument("--looks", type=int, default=40,
                    help="maximum attempts, to cover blurred ones")
    ap.add_argument("--interval-s", type=float, default=0.7)
    ap.add_argument("--role", default="human")
    args = ap.parse_args(argv)

    root = Path(get_project_root())
    out = Path(args.dir)
    out = out if out.is_absolute() else root / out
    out.mkdir(parents=True, exist_ok=True)

    cfg = load_robot_config().vision.face_greeting
    registry = build_registry(cfg)
    registry.load()
    if not registry.ready:
        print(json.dumps({"fatal": f"registry not ready: {registry.load_error}"}, indent=1))
        return 2

    import cv2

    stem = slug(args.name)
    if not stem:
        print(json.dumps({"fatal": f"--name {args.name!r} has no letters or digits "
                                   "to build a filename from"}))
        return 2
    started = time.perf_counter()
    # One pipeline session for the whole enrolment: this USB device has wedged the
    # board before when two openers met, and re-opening it per photograph would
    # do that forty times over.
    frames, status = grab_frames(args.looks, args.interval_s, args.role)
    if status.get("simulated", True) or not frames:
        print(json.dumps({"fatal": "no real frames from this device",
                          "channel_status": status,
                          "note": "the running service holds the camera; stop "
                                  "shresth-robot first. Nothing is enrolled "
                                  "from a synthetic frame."}, indent=1))
        return 2

    written, rejected = [], []
    for index, frame in enumerate(frames):
        if len(written) >= args.frames:
            break
        faces = registry.faces_above_cut(frame)
        count = 0 if faces is None else int(len(faces))
        if count != 1:
            # Two boxes on one face still enrol one crop, but a frame with two
            # *people* would enrol whichever box the tie rule prefers, and that
            # is not the person standing there on purpose.
            rejected.append({"look": index, "faces": count})
            continue
        row = faces[0]
        path = out / f"{stem}_{next_index(out, stem)}.jpg"
        cv2.imwrite(str(path), frame, [cv2.IMWRITE_JPEG_QUALITY, 96])
        written.append({"file": str(path), "det_score": round(float(row[14]), 3),
                        "box": [round(float(row[0])), round(float(row[1])),
                                round(float(row[2])), round(float(row[3]))]})

    # Re-read the folder that was written to, not the one the service currently
    # points at: the report has to state what this enrolment produced, and those
    # differ until `reference_dir` is switched over.
    after_registry = FaceRegistry(directory=str(out),
                                  detector_path=registry.detector_path,
                                  recogniser_path=registry.recogniser_path,
                                  threshold=cfg.threshold,
                                  detector_score=cfg.detector_score,
                                  area_tie_ratio=cfg.face_area_tie_ratio)
    after = after_registry.load()
    print(json.dumps({
        "source": "REAL_HARDWARE",
        "name": args.name, "reference_dir": str(out),
        "enrolled": len(written), "files": written,
        "rejected_looks": rejected, "captured": len(frames),
        "elapsed_s": round(time.perf_counter() - started, 1),
        "registry_after": {"identities": after["identities"], "photos": after["photos"],
                           "skipped": after["skipped"]},
    }, indent=1, ensure_ascii=False))
    return 0 if written else 1


if __name__ == "__main__":
    raise SystemExit(main())
