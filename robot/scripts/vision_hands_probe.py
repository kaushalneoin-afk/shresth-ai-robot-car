"""Compare the finger counters against each other, and against the frames.

Three geometries answer the same question here, so a difference between them is
attributable to the geometry and not to the camera or the smoothing:

    geometry   the deployed row-profile counter (`hands.FingerCounter`)
    defects    the contour/convexity-defect counter (`defects.count_fingers`)
    landmarks  a MediaPipe hand landmarker, if one can run at all

Each frame is measured per frame, not through the tier's frame-agreement machine:
this probe asks what one silhouette says, and `tiers.py` decides separately how
many frames have to agree before a number is spoken.

Run this on the Pi, on the frames the bench already shot
(`scripts/vision_matrix.py shoot`). It opens no camera, so the robot service does
not have to stop for it, and it decides nothing on its own: every row is printed
with the ground truth the plan declared for that case, so a number without a
declared expectation is shown as UNVERIFIED rather than as a pass.

    # both classical counters, over the saved corpus
    sshpi "cd /home/krptech/piebot && venv/bin/python scripts/vision_hands_probe.py \
           --corpus /home/krptech/bench/vision"

    # the same two counters over drawn hands, when the corpus has no hand in it
    sshpi "cd /home/krptech/piebot && venv/bin/python scripts/vision_hands_probe.py \
           --synthetic"

`--synthetic` is a harness check, not an accuracy result. It proves the geometry
arithmetic does what its docstring claims on shapes whose finger count is known by
construction, and every row it prints is marked SYNTHETIC so nobody can quote it as
a real-camera number. Measured 2026-10-16: all 30 saved human-camera frames on this
board hold no hand at all (largest skin blob 0.6% of the image, zero convexity
defects), which is why the real-frame accuracy of both counters is still BLOCKED.

    # with a landmark backend, installed OUTSIDE the service's venv
    sshpi "cd /home/krptech/piebot && venv/bin/pip install --no-deps \
               --target=/home/krptech/hands mediapipe absl-py matplotlib pillow \
               contourpy cycler fonttools kiwisolver packaging pyparsing \
               python-dateutil six && \
           PYTHONPATH=/home/krptech/hands venv/bin/python scripts/vision_hands_probe.py \
           --corpus /home/krptech/bench/vision --model /home/krptech/hands/hand_landmarker.task"

Why `--no-deps` and a hand-listed dependency set instead of plain `pip install
--target`: measured 2026-10-16 with `pip install --dry-run`, a dependency-resolved
`--target` install drags `numpy 2.5.4` and `opencv-contrib-python 5.0.0.93` in
beside mediapipe, and a `PYTHONPATH` entry is searched BEFORE site-packages. So the
one-liner that looked safe would make this probe decode frames with an OpenCV that
the robot does not ship, and compare the silhouette counter against a different
library than the one production uses - a broken measurement that still prints tidy
numbers. `--no-deps` keeps `cv2 4.10.0` and `numpy 2.2.4` (both from
`/usr/lib/python3/dist-packages`, which the venv inherits through
`include-system-site-packages = true`) as the only versions any of this runs on.

What that evaluation then found on this board: MediaPipe installs - every
cp313-installable aarch64 wheel (1.0.0, 1.0.1, 1.1.0, 1.1.1, all
`py3-none-manylinux_2_28_aarch64`) imports cleanly - and dies the moment a landmarker
is built:

    FATAL ERROR: This binary was compiled with aes enabled, but this feature is
    not available on this processor (go/sigill-fail-fast)

`/proc/cpuinfo` on this Pi 4B (BCM2711, Cortex-A72) reports
`fp asimd evtstrm crc32 cpuid`: no `aes`. piwheels has no mediapipe build at all.
So `landmark_backend` checks that flag before it imports anything and reports the
reason, which lets the geometry column still be measured here instead of the whole
probe aborting. The landmark column needs a board whose CPU has AES (a Pi 5 does)
or a hand landmark model in ONNX, which the existing onnxruntime could run.

Why a separate directory at all: an experiment that can replace the library the
camera path imports is a way to break a live robot from a bench, and `/home/krptech/
hands` answers the same question with `rm -rf /home/krptech/hands` as the rollback.
The service venv was verified unchanged across this evaluation (`pip list` md5
identical before and after, `shresth-vision` active throughout).

The landmark model file is NOT fetched by this script. Downloading weights onto this
board is an explicit operator action, so the script refuses quietly running without a
path and says which one it wanted. What was fetched for the evaluation above, with
its provenance recorded rather than assumed:

    https://storage.googleapis.com/mediapipe-models/hand_landmarker/hand_landmarker/
        float16/1/hand_landmarker.task
    7,819,105 bytes, sha256 fbc2a30080c3c557093b5ddfc334698132eb341044ccee322ccf8bcf3607cde1
    first bytes 00 00 50 4b 03 04 - a zip container, which is the MediaPipe Task format

That is Google's own model storage, the URL from MediaPipe's published model card,
and the file is a valid Task bundle; it was never executed on this CPU because the
library around it faults first. The whole isolated directory costs 231 MB on a board
with 6.3 GB free, so it is meant to be deleted once the question is answered.

Perception measurement only. This script never opens the serial link, never
plans a mission and sends no motor command.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from app.perception.vision.hands import DefectFingerCounter, FingerCounter  # noqa: E402
from app.perception.vision.landmarks import read_hands  # noqa: E402
from scripts.vision_matrix import MANIFEST_NAME, load_corpus  # noqa: E402


def read_frame(path: Path):
    """Load one stored frame as the BGR array the tiers expect.

    cv2 is a hard requirement rather than a fallback: this script is run on the Pi
    by someone measuring cameras, and a silently numpy-only PNG decoder would
    disagree with `imwrite` about channel order and quietly invert every hue.
    """
    try:
        import cv2
    except ImportError as exc:  # pragma: no cover - dev host has no cv2
        raise SystemExit(
            f"this probe needs cv2 to read the corpus ({exc}); run it with the "
            "Pi's venv interpreter, which has opencv 4.10.0"
        ) from exc
    array = cv2.imread(str(path), cv2.IMREAD_COLOR)
    if array is None:
        raise SystemExit(f"{path} is not a readable image")
    return array


# --- drawn hands ---------------------------------------------------------------
# A synthetic hand exists because this board has no real one: not a single saved
# frame holds a hand, so the only way to exercise the geometry today is with shapes
# whose finger count is known by construction. Every row out of here is marked
# SYNTHETIC. It is a harness check on the arithmetic, never an accuracy result.

SKIN_BGR = (120, 130, 180)  # Cr 154, Cb 115: inside the shipped skin range
BACK_BGR = (40, 40, 40)  # luminance lands on 40, which `y > 40` excludes

# (label, expected, draw kwargs). `expected` is "no-hand" when the right answer is
# a refusal rather than a number. The last four are the failure cases: a tilted
# hand, a motion-blurred one, one cropped by the bottom of the frame, and two.
SYNTHETIC_POSES = (
    ("fin-01-one   one finger", 1, {"fingers": 1}),
    ("fin-02-two   two fingers", 2, {"fingers": 2}),
    ("fin-03-three three fingers", 3, {"fingers": 3}),
    ("fin-04-five  open palm", 5, {"fingers": 5}),
    ("fin-06-fist  closed fist", 0, {"fingers": 0}),
    ("fin-05-none  empty frame", "no-hand", {"fingers": -1}),
    ("fail: hand tilted 90 deg", 2, {"fingers": 2, "rotation": 90.0}),
    ("fail: motion blur", 3, {"fingers": 3, "blur": 15}),
    ("fail: cropped by frame", 5, {"fingers": 5, "offset": 46}),
    ("fail: two hands", 2, {"fingers": 2, "second_hand": True}),
)

# Thumb, index, middle, ring, pinky, left to right, at real proportions. Every tip
# has to clear the straight line between its neighbours or the convex hull cannot
# see it at all: the first version drew all five the same length and read three
# fingers as one flat top, the second made the middle one shorter than both its
# neighbours and lost a valley again. Both were properties of the method, not of
# the drawing, and are recorded in `defects.py`.
FINGER_LENGTHS = (34.0, 50.0, 62.0, 58.0, 44.0)
# Which of the five a pose raises: one finger means the index, not the thumb.
POSE_FINGERS = {1: (1,), 2: (1, 2), 3: (1, 2, 3), 4: (1, 2, 3, 4),
                5: (0, 1, 2, 3, 4)}


def draw_hand(fingers: int, *, width: int = 320, height: int = 240,
              rotation: float = 0.0, blur: int = 0, offset: int = 0,
              second_hand: bool = False):
    """A BGR frame holding a drawn hand, for `--synthetic` only."""
    import cv2
    import numpy as np

    img = np.full((height, width, 3), BACK_BGR, dtype=np.uint8)
    if fingers >= 0:
        _draw_hand_shape(img, fingers, (width // 2, height // 2 + offset),
                         width=96, palm_height=64, thickness=12)
        if second_hand:
            _draw_hand_shape(img, fingers, (width // 2 + 78, height // 2 + offset),
                             width=64, palm_height=52, thickness=9)
    if rotation:
        centre = (width / 2.0, height / 2.0)
        matrix = cv2.getRotationMatrix2D(centre, rotation, 1.0)
        img = cv2.warpAffine(img, matrix, (width, height),
                             borderValue=tuple(int(v) for v in BACK_BGR))
    if blur >= 3:
        img = cv2.GaussianBlur(img, (int(blur) | 1, int(blur) | 1), 0)
    return img


def _draw_hand_shape(img, fingers, centre, *, width, palm_height, thickness):
    """Palm rectangle plus `fingers` capsules of unequal length standing on it."""
    import cv2

    cx, cy = int(centre[0]), int(centre[1])
    top = cy - palm_height // 2
    cv2.rectangle(img, (cx - width // 2, top), (cx + width // 2, top + palm_height),
                  SKIN_BGR, -1, cv2.LINE_AA)
    if not fingers:
        return
    span = width - 16
    raised = POSE_FINGERS.get(fingers, tuple(range(fingers)))
    step = span / (len(raised) - 1) if len(raised) > 1 else 0.0
    for index, which in enumerate(raised):
        x = int(cx - span / 2 + index * step)
        tip = top - FINGER_LENGTHS[which]
        cv2.line(img, (x, top + 10), (x, int(tip)), SKIN_BGR, thickness, cv2.LINE_AA)
        cv2.circle(img, (x, int(tip)), thickness // 2, SKIN_BGR, -1, cv2.LINE_AA)


def cpu_landmark_blocker(cpuinfo_path: str = "/proc/cpuinfo") -> str:
    """Why this CPU cannot run a MediaPipe landmarker, or "" when nothing blocks it.

    This is not a defensive check invented for a test. Measured on this Pi 4B
    (BCM2711, Cortex-A72) on 2026-10-16: mediapipe 1.1.1 and 1.0.0 both install and
    import, and then the interpreter dies inside session creation with

        FATAL ERROR: This binary was compiled with aes enabled, but this feature
        is not available on this processor (go/sigill-fail-fast)

    which is not a Python exception and cannot be caught - so the probe would take
    the whole measurement down with it, geometry column included. Checking the flag
    first turns a crash into a printed reason.

    The arm64 `Features` line is what identifies the field, so an x86 machine (whose
    cpuinfo says `flags`) falls through as unblocked instead of being answered by a
    guess.
    """
    try:
        text = Path(cpuinfo_path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""  # no cpuinfo to read is not evidence that the CPU lacks AES
    for line in text.splitlines():
        name, colon, value = line.partition(":")
        if colon and name.strip().lower() == "features":
            flags = {flag.lower() for flag in value.replace(",", " ").split()}
            if "aes" in flags:
                return ""
            return ("this CPU reports no 'aes' feature, and every mediapipe wheel "
                    "built for aarch64 faults when a landmarker session is created")
    return ""


def landmark_backend(model_path: str, cpuinfo_path: str = "/proc/cpuinfo"):
    """A MediaPipe hand landmarker, or None with the reason it is absent."""
    if not model_path:
        return None, "--model was not given, so no landmark model was run"
    if not Path(model_path).is_file():
        return None, f"no model file at {model_path}"
    blocked = cpu_landmark_blocker(cpuinfo_path)
    if blocked:
        return None, blocked
    try:
        import mediapipe as mp
        from mediapipe.tasks import python as mp_python
        from mediapipe.tasks.python import vision as mp_vision
    except ImportError as exc:
        return None, (f"mediapipe is not importable here ({exc}); install it with "
                      "pip install --no-deps --target=… and put that directory on "
                      "PYTHONPATH")
    options = mp_vision.HandLandmarkerOptions(
        base_options=mp_python.BaseOptions(model_asset_path=str(model_path)),
        running_mode=mp_vision.RunningMode.IMAGE,
        num_hands=4,
    )
    try:
        landmarker = mp_vision.HandLandmarker.create_from_options(options)
    except BaseException as exc:  # noqa: BLE001 - a native fault is the result here
        return None, f"the landmarker would not start: {type(exc).__name__}: {exc}"
    image_format = mp.ImageFormat.SRGB

    def detect(array):
        # BGR on disk, RGB for the model: three named channels, no cv2.cvtColor
        # call that would depend on the very import this probe is testing.
        rgb = array[:, :, [2, 1, 0]]
        result = landmarker.detect(mp.Image(image_format=image_format,
                                            data=rgb.copy()))
        return [[(point.x, point.y, point.z) for point in hand]
                for hand in result.hand_landmarks]

    return detect, ""


def _verdict(count, reason, expected) -> str:
    """pass/fail for one column against the expectation the plan declared."""
    if str(expected) == "no-hand":
        return "pass" if reason == "no-hand" else "fail"
    return "pass" if str(count) == str(expected) else "fail"


def run_synthetic(args) -> int:
    """Both classical counters over drawn hands: a harness check, not accuracy."""
    counter = FingerCounter()
    defects = DefectFingerCounter()
    print("SYNTHETIC HANDS - drawn shapes whose finger count is known by "
          "construction. This table is NOT real-camera accuracy and must never be "
          "quoted as a measured recognition rate.")
    print(f"\n{'pose':28} {'expect':7} {'profile':18} {'defects':24} "
          f"{'ms p/d':9} verdict")
    rows: list[dict] = []
    for label, expected, kwargs in SYNTHETIC_POSES:
        frame = draw_hand(**kwargs)
        started = time.perf_counter()
        p_count, p_reason = counter.count(frame)
        p_ms = int((time.perf_counter() - started) * 1000)
        started = time.perf_counter()
        d_count, d_reason = defects.count(frame)
        d_ms = int((time.perf_counter() - started) * 1000)
        evidence = defects.evidence
        p_ok = _verdict(p_count, p_reason, expected)
        d_ok = _verdict(d_count, d_reason, expected)
        rows.append({
            "pose": label, "expected": expected, "synthetic": True,
            "profile": p_count, "profile_reason": p_reason, "profile_ms": p_ms,
            "profile_verdict": p_ok, "defects": d_count, "defect_reason": d_reason,
            "defect_ms": d_ms, "defect_verdict": d_ok,
            "evidence": evidence.as_dict() if evidence else {},
        })
        print(f"{label:28} {str(expected):7} {f'{p_count}/{p_reason}':18} "
              f"{f'{d_count}/{d_reason}':24} {f'{p_ms}/{d_ms}':9} "
              f"profile={p_ok} defects={d_ok}")
        if d_ok == "fail" and evidence is not None:
            print(f"{'':28}   why: solidity={evidence.solidity:.3f} "
                  f"radius={evidence.radius:.1f} valleys={len(evidence.valleys)} "
                  f"tips={evidence.tip_count} rejected={evidence.rejected} "
                  f"area={evidence.area_fraction:.3f}")

    profile_ok = sum(1 for row in rows if row["profile_verdict"] == "pass")
    defect_ok = sum(1 for row in rows if row["defect_verdict"] == "pass")
    print(f"\nposes: {len(rows)}  profile matched: {profile_ok}  "
          f"defects matched: {defect_ok}")
    print("SYNTHETIC ONLY. Real-frame finger accuracy stays BLOCKED until a frame "
          "with a hand in it is shot (docs/VISION_BENCH.md).")
    if args.out:
        Path(args.out).expanduser().write_text(json.dumps(rows, indent=2),
                                               encoding="utf-8")
        print(f"rows written to {args.out}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--corpus", default="",
                        help="directory written by vision_matrix.py shoot")
    parser.add_argument("--synthetic", action="store_true",
                        help="run the drawn-hand harness instead of the corpus")
    parser.add_argument("--model", default="",
                        help="hand_landmarker.task path, empty to skip landmarks")
    parser.add_argument("--out", default="", help="write the rows here as JSON")
    parser.add_argument("--limit", type=int, default=0,
                        help="stop after N frames (0 = all)")
    args = parser.parse_args(argv)

    if args.synthetic:
        return run_synthetic(args)
    if not args.corpus:
        print("give --corpus, or --synthetic for the drawn-hand harness")
        return 1

    corpus = Path(args.corpus).expanduser()
    manifest = corpus / MANIFEST_NAME
    if not manifest.is_file():
        print(f"no {MANIFEST_NAME} in {corpus}: the corpus has not been shot yet")
        return 1
    records = load_corpus(corpus)
    hand_cases = {
        case_id: record for case_id, record in records.items()
        if str((record.get("check") or {}).get("kind")) in ("fingers", "refuses")
    }
    if not hand_cases:
        print("this corpus has no finger cases in it")
        return 1

    detect_landmarks, why_not = landmark_backend(args.model)
    print(f"landmark backend: {'ready' if detect_landmarks else 'NOT RUN - ' + why_not}")
    counter = FingerCounter()
    defects = DefectFingerCounter()

    rows: list[dict] = []
    with_hand = 0
    print(f"\n{'case':22} {'expect':7} {'profile':16} {'defects':16} {'landmarks':10} "
          f"{'ms p/d':9} frame")
    for case_id, record in sorted(hand_cases.items()):
        truth = (record.get("check") or {})
        expected = ("no-hand" if truth.get("kind") == "refuses"
                    else str(truth.get("count")))
        simulated = bool(record.get("simulated"))
        for name in record.get("frames", []):
            path = corpus / str(record.get("role", "human")) / name
            if not path.is_file():
                rows.append({"case": case_id, "frame": name, "status": "missing"})
                continue
            array = read_frame(path)
            started = time.perf_counter()
            p_count, p_reason = counter.count(array)
            p_ms = int((time.perf_counter() - started) * 1000)
            started = time.perf_counter()
            d_count, d_reason = defects.count(array)
            d_ms = int((time.perf_counter() - started) * 1000)
            evidence = defects.evidence
            if evidence is not None and evidence.present:
                with_hand += 1
            row = {
                "case": case_id, "frame": name, "role": record.get("role"),
                "simulated": simulated, "expected": expected,
                "profile": p_count, "profile_reason": p_reason, "profile_ms": p_ms,
                "profile_verdict": _verdict(p_count, p_reason, expected),
                "defects": d_count, "defect_reason": d_reason, "defect_ms": d_ms,
                "defect_verdict": _verdict(d_count, d_reason, expected),
                "evidence": evidence.as_dict() if evidence else {},
                "landmarks": None, "landmark_hands": 0, "landmark_reason": "",
                "status": "unverified" if simulated else "measured",
            }
            if detect_landmarks is not None:
                started = time.perf_counter()
                try:
                    hands = detect_landmarks(array)
                except Exception as exc:  # noqa: BLE001 - a fault is a fact to print
                    hands = []
                    row["landmark_reason"] = f"{type(exc).__name__}: {exc}"
                read = read_hands(hands, simulated=simulated)
                row.update({
                    "landmarks": read.fingers, "landmark_hands": read.hands,
                    "landmark_per_hand": read.per_hand,
                    "landmark_reason": row["landmark_reason"] or read.reason,
                    "landmark_confident": read.confident,
                    "landmark_ms": int((time.perf_counter() - started) * 1000),
                })
            rows.append(row)
            shown = ("-" if row["landmarks"] is None and not detect_landmarks
                     else str(row["landmarks"]) + (
                         f"/{row['landmark_hands']}h" if row["landmark_hands"] else ""))
            print(f"{case_id:22} {expected:7} {f'{p_count}/{p_reason}':16} "
                  f"{f'{d_count}/{d_reason}':16} {shown:10} "
                  f"{f'{p_ms}/{d_ms}':9} {name}"
                  + ("  [SIMULATED - not counted]" if simulated else ""))
            if args.limit and len(rows) >= args.limit:
                break

    scored = [row for row in rows if row["status"] == "measured"]
    simulated_rows = [row for row in rows if row.get("simulated")]
    missing = len(rows) - len(scored) - len(simulated_rows)
    print(f"\nframes: {len(rows)}  measured(real): {len(scored)}  "
          f"simulated(excluded): {len(simulated_rows)}  missing: {missing}")
    if scored and not with_hand:
        print("BLOCKED: not one real frame in this corpus contains a hand, so no "
              "finger count here is a measurement of accuracy. The counters agree "
              "on the absence and nothing else. Shoot fin-01..fin-04 and fin-06 "
              "with a hand in frame before quoting any number from this table.")
    for label, key in (("profile", "profile_verdict"), ("defects", "defect_verdict")):
        passed = sum(1 for row in scored if row[key] == "pass")
        print(f"{label}: {passed}/{len(scored)} real frames matched the declared "
              f"expectation" + ("  (no hand in frame: NOT accuracy)" if not with_hand
                                else ""))
    if detect_landmarks and scored:
        agree = [row for row in scored
                 if str(row["landmarks"]) == str(row["profile"])]
        print(f"profile vs landmarks agree: {len(agree)}/{len(scored)}")
    print("accuracy is NOT reported here: it needs the expected column to be a "
          "human declaration made before the shoot, and unshot cases stay "
          "UNVERIFIED (see docs/VISION_BENCH.md).")
    if args.out:
        Path(args.out).expanduser().write_text(json.dumps(rows, indent=2),
                                               encoding="utf-8")
        print(f"rows written to {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
