"""Role-aware camera verification (safe, read-only; perception only).

Verifies the Phase 4/5 multi-camera architecture on the real robot:
enumerates libcamera cameras, opens the `human` and `ground` role channels,
grabs frames from each, and reports per-role state, identity, FPS, health and
freshness. Optionally saves a real snapshot per role.

No motor logic — frames/status are data for consumers only (AGENTS.md).

Examples (from robot/):
    python scripts/camera_roles.py
    python scripts/camera_roles.py --frames 10 --snap-dir /tmp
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
from app.config.models import CameraRoleConfig  # noqa: E402
from app.perception.vision.camera import (  # noqa: E402
    list_libcamera_cameras,
    write_png,
)
from app.perception.vision.multicam import (  # noqa: E402
    build_multicam_pipeline,
)


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--frames", type=int, default=5,
                        help="frames to grab per role")
    parser.add_argument("--role", choices=("human", "ground"), default=None,
                        help="verify/stream a single role only (recommended "
                             "on hardware: this Pi cannot stream both cameras "
                             "simultaneously)")
    parser.add_argument("--snap-dir", default=None,
                        help="directory to save human.png / ground.png (real "
                             "captures when hardware present)")
    parser.add_argument("--json", action="store_true",
                        help="emit per-role status as JSON")
    return parser.parse_args()


def _print_status(label: str, status: dict) -> None:
    print(f"{label}: state={status['state']} ok={status['ok']} "
          f"simulated={status['simulated']} frames_ok={status['frames_ok']} "
          f"failed={status['frames_failed']} fps={status['fps']} "
          f"age_ms={status['last_frame_age_ms']} res={status['resolution'] or '-'}")
    if status["camera"]:
        cam = status["camera"]
        print(f"{label}: identity Num={cam.get('num')} "
              f"Model={cam.get('model')} Id={cam.get('id')}")
    if status["detail"]:
        print(f"{label}: detail={status['detail']}")


def main() -> int:
    args = _parse_args()
    config = load_robot_config()

    cameras = list_libcamera_cameras()
    print(f"mode       : {config.mode}")
    print(f"vision     : enabled={config.vision.enabled} "
          f"model={config.vision.detection_model}")
    print(f"cameras    : {len(cameras)} enumerated by libcamera")
    for cam in cameras:
        print(f"  [{cam.get('Num')}] {cam.get('Model')} :: {cam.get('Id')}")

    if args.role is not None:
        # Disable the other role so only the requested camera streams.
        other_field = "ground_camera" if args.role == "human" else "human_camera"
        vision = config.vision.model_copy(
            update={other_field: CameraRoleConfig(enabled=False)}
        )
        roles = (args.role,)
        print(f"role       : {args.role} only (other role disabled for solo "
              f"hardware verification)")
    else:
        vision = config.vision
        roles = ("human", "ground")

    pipe = build_multicam_pipeline(vision, cameras=cameras, mode=config.mode)
    pipe.open()

    statuses: dict[str, dict] = {}
    frames: dict[str, object | None] = {}
    for role in roles:
        channel = pipe.channel(role)
        last = None
        for _ in range(args.frames):
            last = channel.grab()
            if last is None:
                print(f"{role}: grab FAILED (state={channel.state.value})")
        if last is not None:
            frames[role] = last.array
        statuses[role] = channel.status()

    print("\n--- per-role status ---")
    for role in ("human", "ground"):
        _print_status(role, statuses.get(role, pipe.channel(role).status()))

    if args.snap_dir:
        snap_dir = Path(args.snap_dir)
        snap_dir.mkdir(parents=True, exist_ok=True)
        for role, array in frames.items():
            if array is None:
                print(f"snapshot     : {role}.png NOT saved (no frame)")
                continue
            path = snap_dir / f"{role}.png"
            write_png(path, array)
            status = statuses[role]
            print(f"snapshot     : {path} state={status['state']} "
                  f"simulated={status['simulated']}")

    if args.json:
        print(json.dumps(statuses, indent=2))

    pipe.close()

    good = 0
    enabled = 0
    for _role, status in statuses.items():
        if status["enabled"]:
            enabled += 1
        if status["state"] in ("ok", "stale") or (
            status["simulated"] and status["state"] == "ok"
        ):
            good += 1
    if enabled == 0:
        print("\nNOTE: no camera role enabled (vision.enabled or roles disabled).")
        return 0
    print(f"\nresult: {good}/{enabled} enabled roles usable")
    if good < enabled:
        print("NOTE: at least one enabled role is UNAVAILABLE/FAILED — unknown "
              "perception must NOT be treated as clear space.")
        if config.mode == "hardware-test" and not args.role:
            print("NOTE: on this Pi the UVC (human) camera starves while the "
                  "OV5647 (ground) streams, so they cannot capture "
                  "simultaneously. Use --role human / --role ground to verify "
                  "each camera solo; a failed real role is reported honestly, "
                  "never substituted.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
