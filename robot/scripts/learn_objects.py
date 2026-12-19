"""Learning mode: show the robot an object, tell it the name, and it remembers.

This exists because the deployed detector has 80 fixed class slots, so `box`,
`lock`, `pen`, `headphones` and `charger` can never be named no matter how the
thresholds are tuned (docs/VISION_BENCH.md part J, and the two wider-vocabulary
models that were measured and rejected). The remaining honest route is to stop
asking a model what a thing is called and instead remember what THIS thing looks
like when he says its name.

It is enrolment, not training: nothing is fitted, nothing is downloaded, no
weights change. Each look becomes a crop in `objects_live/`, the filename stem
is the name, and a later question is answered by matching local features against
those crops (`app/perception/vision/learned.py`).

THE POINT OF THIS SCRIPT IS THE PART THAT CAN SAY NO. Every wide-vocabulary
route tried on this board died the same way - it named things that were not
there - so enrolling is only half the job. After each object the script asks for
the second half:

    1. put the object in the middle of the view  -> it is enrolled
    2. take it away, leaving the same background -> it must NOT fire

The numbers it prints are the separation between "this object, now" and "this
object, gone, on the same clutter it was enrolled against". If a removed object
still scores near the enrolled one, the naming is worthless and the script says
so and leaves `vision.learned_objects.enabled` at false. A learning feature that
cannot be silenced is not learning, it is hallucinating with practice.

The service holds the camera exclusively, so run it with the service stopped:

    sudo systemctl stop shresth-robot
    cd /home/krptech/piebot
    ROBOT_MODE=vision-only PYTHONPATH=/home/krptech/piebot \\
        venv/bin/python scripts/learn_objects.py --role human --frames 4
    sudo systemctl start shresth-robot

Perception only; no motor path, no GPIO, no raw frame (AGENTS.md rule 1).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[0]))

from face_bench import grab_frames  # noqa: E402

from app.config.loader import get_project_root, load_robot_config  # noqa: E402
from app.perception.vision.learned import (  # noqa: E402
    LearnedObjects,
    centre_region,
    slug,
)


def _report(payload: dict) -> None:
    print(json.dumps(payload, indent=1, ensure_ascii=False), flush=True)


def _grab(role: str, looks: int, interval_s: float, phase: str) -> list:
    frames, status = grab_frames(looks, interval_s, role)
    if status.get("simulated", True) or not frames:
        _report({"fatal": f"no real frames for the {phase} phase",
                 "channel_status": status,
                 "note": "the running service holds the camera; stop shresth-robot "
                         "first. Nothing is enrolled from a synthetic frame."})
        raise SystemExit(2)
    return frames


def _prompt(text: str, auto_after_s: float) -> None:
    """Ask the operator, but never hang if there is no keyboard attached."""
    if not sys.stdin.isatty():
        print(f"(no terminal) assuming: {text} - waiting {auto_after_s}s", flush=True)
        time.sleep(auto_after_s)
        return
    input(f"{text}\n> ")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--role", default="human", choices=("human", "ground"),
                    help="which eye learns; the identify tier reads `human`")
    ap.add_argument("--names", default="",
                    help="comma separated; empty asks one at a time")
    ap.add_argument("--frames", type=int, default=4,
                    help="crops kept per object (default 4)")
    ap.add_argument("--looks", type=int, default=24,
                    help="maximum attempts per phase, to cover blurred ones")
    ap.add_argument("--interval-s", type=float, default=0.6)
    ap.add_argument("--dir", default="", help="enrolment folder (default from config)")
    ap.add_argument("--threshold", type=float, default=0.0,
                    help="naming bar; 0 uses the configured value")
    ap.add_argument("--wait-s", type=float, default=12.0,
                    help="pause for the no-terminal path between phases")
    ap.add_argument("--audit-only", action="store_true",
                    help="re-run the silence test against an existing folder")
    args = ap.parse_args(argv)

    config = load_robot_config()
    options = config.vision.learned_objects
    directory = Path(args.dir or options.directory)
    if not directory.is_absolute():
        directory = Path(get_project_root()) / directory
    threshold = args.threshold or options.threshold
    started = time.perf_counter()

    if args.audit_only:
        registry = LearnedObjects(directory, threshold=threshold,
                                  orb_count=options.orb_count,
                                  min_keypoints=options.min_keypoints,
                                  min_agreements=options.min_agreements,
                                  regions=tuple(options.regions))
        stats = registry.load()
        if not stats["ready"]:
            _report({"fatal": f"nothing to audit: {stats['load_error'] or 'empty folder'}",
                     "directory": str(directory)})
            return 2
        frames = _grab(args.role, args.looks, args.interval_s, "audit")
        audit = registry.audit(frames)
        # The same two bars the tier speaks through, so an audit reads as what the
        # robot would actually say on this view rather than as a bare fraction.
        spoken = [name for name, agreements in audit["per_name_agreements"].items()
                  if agreements >= registry.min_agreements
                  and audit["per_name_max"][name] >= threshold]
        _report({"source": "REAL_HARDWARE", "phase": "audit", "stats": stats,
                 "role": args.role, "looks": len(frames), **audit,
                 "would_be_spoken": spoken,
                 "verdict": (f"the folder names {', '.join(spoken)} on the current "
                             "view - check whether that thing is really there"
                             if spoken else "quiet on the current view")})
        return 0

    names = [name.strip() for name in args.names.split(",") if name.strip()]
    if not names and sys.stdin.isatty():
        entered = input("What should I call the first object? ").strip()
        names = [entered] if entered else []
    results: list[dict] = []
    registry = LearnedObjects(directory, threshold=threshold,
                              orb_count=options.orb_count,
                              min_keypoints=options.min_keypoints,
                              min_agreements=options.min_agreements,
                              regions=tuple(options.regions))
    # One folder for the whole session, re-read after every enrolment, so the
    # second object is judged against the first as well: two enrolled objects
    # that match each other are two names the robot cannot tell apart.
    for name in names:
        registry.load()
        print(f"\nSHOW ME: hold {name!r} in the middle of the {args.role} view.",
              flush=True)
        _prompt("press Enter when it is there and steady", args.wait_s)
        present = _grab(args.role, args.looks, args.interval_s, f"{name} present")
        region = centre_region(max(options.regions))
        crops = []
        for frame in present[:args.frames]:
            crops.append(registry.enrol(frame, name, region))
            registry.load()
        after = registry.load()
        # The look that speaks is the one with the most agreeing keypoints, which
        # is what `best()` ranks by - so the present side is measured in the same
        # units the silence side is, not as a bare fraction.
        looks = [match for match in (registry.best(frame, budget_s=5.0)
                                     for frame in present) if match is not None]
        best_present = max((match.score for match in looks), default=0.0)
        present_agreements = max((match.agreements for match in looks), default=0)

        print(f"\nTAKE IT AWAY: put the view back exactly as it was, without "
              f"{name} in it.", flush=True)
        _prompt("press Enter once the object is gone", args.wait_s)
        absent = _grab(args.role, args.looks, args.interval_s, f"{name} absent")
        audit = registry.audit(absent)
        own_absent = audit["per_name_max"].get(slug(name), 0.0)
        own_agreements = audit["per_name_agreements"].get(slug(name), 0)
        worst_other = max((value for key, value in audit["per_name_max"].items()
                           if key != slug(name)), default=0.0)
        band = best_present - max(own_absent, worst_other)
        # Four ways to fail, and the first is the one that used to be missing. A
        # name may be spoken only when BOTH bars clear on a look at the thing
        # itself (`LearnedMatch.confident`), so an enrolment that never fires would
        # have passed the old silence test trivially: quiet when absent, quiet when
        # present, `enabled: true` and a robot that still cannot name it.
        speaks = (best_present >= threshold
                  and present_agreements >= registry.min_agreements)
        ok = (speaks and own_absent < threshold and worst_other < threshold
              and band > 0.05 and own_agreements < registry.min_agreements)
        results.append({
            "name": name, "slug": slug(name), "files": [c["file"] for c in crops],
            "present_best": round(best_present, 3),
            "present_agreements": present_agreements,
            "would_be_spoken_when_present": speaks,
            "absent_own": round(own_absent, 3),
            "absent_own_agreements": own_agreements,
            "absent_other_name_max": round(worst_other, 3),
            "separation_band": round(band, 3),
            "threshold": threshold,
            "min_agreements": registry.min_agreements,
            "silence_test": "PASS" if ok else "FAIL",
            "registry_after": after,
        })
        _report(results[-1])

    passed = [row for row in results if row["silence_test"] == "PASS"]
    _report({
        "source": "REAL_HARDWARE",
        "elapsed_s": round(time.perf_counter() - started, 1),
        "enrolled_total": len(results), "silence_passed": len(passed),
        "enable_line": ("vision.learned_objects.enabled: true  (after restarting the "
                        "service)" if passed else
                        "vision.learned_objects.enabled: false - NOTHING PASSED the "
                        "silence test, so no name may be spoken from these crops"),
        "warning": (None if passed else
                    "either the matcher fired on a view that does not contain the "
                    "object, or it never fired on the object at all. Move closer, fill "
                    "the frame, hold still and rerun, or leave the feature off - an "
                    "unsilenceable learner is worse than no learner because it turns "
                    "clutter into spoken facts, and a learner that cannot name the "
                    "thing it was shown is only noise on the board."),
        "results": results,
    })
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
