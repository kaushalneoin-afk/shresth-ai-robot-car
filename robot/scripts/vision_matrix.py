"""Real-camera accuracy matrix for the fast vision tiers: shoot a corpus, score it.

Why two commands instead of one: the running service owns both cameras
exclusively (measured on this board - a second process gets `Pipeline handler in
use by another process`), so frames have to be captured in one short window and
judged in another. Splitting capture from scoring also means a disputed case is
re-checked by re-reading a stored PNG, never by asking the operator to hold a
mug up again.

    python3 scripts/vision_matrix.py shoot --role human --out ~/bench/vision
    python3 scripts/vision_matrix.py shoot --role ground --out ~/bench/vision
    python3 scripts/vision_matrix.py score --corpus ~/bench/vision
    python3 scripts/vision_matrix.py vqa --corpus ~/bench/vision
    python3 scripts/vision_matrix.py status --corpus ~/bench/vision

Three rules are enforced in code, not in prose:

- A frame the camera backend reports as simulated is EXCLUDED from accuracy and
  counted separately. Simulated pixels cannot raise a real-camera score.
- A plan case with no captured frame is UNVERIFIED. It is never a pass, and it
  is never quietly dropped from the denominator of what was attempted.
- Routing (did the question reach the right tier and the right eye) is scored
  from the question text alone and reported apart from recognition (was the
  answer true about this scene). A case can pass one and fail the other.

Latency here is tier cost on stored frames; capture time is not included, and
the detector's one-time load is reported separately as the cold number.

Perception only. This script never opens the serial link and sends no motor
command, and it is run while the robot service is stopped for the shoot.
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from pathlib import Path
from typing import Any

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

DEFAULT_PLAN = _PROJECT_ROOT / "bench" / "vision_cases.json"
MANIFEST_NAME = "manifest.jsonl"

# Below this many real, scored cases a percentage is an anecdote, and the report
# says so instead of printing "67%" for two samples.
MIN_SAMPLE = 5

# Every status a case can end in. `pass` and `fail` are the only two that count
# toward accuracy.
SCORED_STATUSES = ("pass", "fail")


def load_plan(path: Path | str = DEFAULT_PLAN) -> list[dict]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    cases = data["cases"] if isinstance(data, dict) else data
    seen: set[str] = set()
    for case in cases:
        case_id = str(case["id"])
        if case_id in seen:
            raise ValueError(f"duplicate case id in plan: {case_id}")
        seen.add(case_id)
    return cases


def load_corpus(corpus_dir: Path | str) -> dict[str, dict]:
    """Index a shot corpus by case id. Last write wins (a re-shoot replaces)."""
    manifest = Path(corpus_dir) / MANIFEST_NAME
    records: dict[str, dict] = {}
    if not manifest.exists():
        return records
    for line in manifest.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue  # a torn final line is a lost case, not a corrupt corpus
        records[str(record.get("case_id"))] = record
    return records


# -- scoring -----------------------------------------------------------------

# A floor frame has to be asked about as a floor frame, or the routing check
# would fail it for asking a ground question in human words.
SCENE_TIER = {"scene-objects": "objects", "scene-absent": "objects",
              "scene-colour": "colour", "scene-person": "person"}


def scene_cases(record: dict, labels: dict) -> list[dict]:
    """Turn one independent annotation of a real frame into scoreable cases.

    The annotation is written by a human looking at the saved PNG, before the
    tier's answer is read, so the ground truth is not the model's own output
    echoed back. A frame nobody annotated produces no cases: an unannotated
    scene is not evidence either way.
    """
    case_id = str(record["case_id"])
    role = str(record.get("role", "human"))
    ground = role == "ground"
    questions = {
        "scene-objects": "What objects do you see on the ground?" if ground
        else "What objects do you see?",
        "scene-absent": "What objects do you see on the ground?" if ground
        else "What objects do you see?",
        "scene-colour": "What colour is the ground?" if ground
        else "What colour is this?",
        "scene-person": "Is there a person in front of you?",
    }
    cases: list[dict] = []
    for category, check in (
        ("scene-objects", {"kind": "object_present", "label": labels.get("object")}
         if labels.get("object") else None),
        ("scene-absent", {"kind": "object_absent", "label": labels.get("absent")}
         if labels.get("absent") else None),
        ("scene-colour", {"kind": "colour", "name": labels.get("colour"),
                          "also": labels.get("colour_also", [])}
         if labels.get("colour") else None),
        # A person question about the floor under the robot is not a question
        # anyone asks, so the person check is only synthesized for the human eye.
        ("scene-person", {"kind": "person_count", "count": int(labels.get("person", 0))}
         if "person" in labels and not ground else None),
    ):
        if not check:
            continue
        cases.append({
            "id": f"{case_id}:{category}", "category": category, "role": role,
            "question": questions[category], "reps": len(record.get("frames", [])),
            "expect_tier": SCENE_TIER[category], "expect_role": role,
            "check": check, "instruction": f"annotated from {case_id}",
            "_scene_case_id": case_id,
        })
    return cases


def check_routing(case: dict, *, awareness_role: str | None = None
                  ) -> tuple[bool, str, str]:
    """Does the question reach the tier and the eye the plan expects?

    `awareness_role` is `vision.awareness_camera` from the config the run actually
    uses. Passing it is the whole point of this parameter: the object family is
    answered from that eye, and a case shot at the other camera cannot be scored as
    a measurement of the deployed path. Omitting it checks the pre-awareness tier
    table, which is what the plan file is written against.
    """
    from app.perception.vision.tiers import resolve_tier, role_hint

    question = str(case["question"])
    got_tier = resolve_tier(question)
    got_role = role_hint(question, got_tier, awareness_role=awareness_role)
    ok = got_tier == case.get("expect_tier") and got_role == case.get("expect_role")
    expected = f"expected {case.get('expect_tier')}/{case.get('expect_role')}"
    if awareness_role is not None and got_role != case.get("expect_role"):
        expected += f" (the service answers this tier from `{awareness_role}`)"
    return ok, f"{got_tier}/{got_role}", expected


def check_recognition(case: dict, answer) -> tuple[bool | None, str, str]:
    """Compare one tier answer with the ground truth declared before the shoot.

    Returns `(None, ...)` when the case has no recognition claim to test - a
    routing-only case must not inflate the recognition denominator by defaulting
    to a pass.
    """
    check = case.get("check") or {}
    kind = str(check.get("kind", ""))
    if answer is None:
        return False, "no answer", "tier returned nothing"
    detail = dict(answer.detail or {})
    if kind == "routing_only":
        return None, "", ""
    if answer.available is False:
        return False, f"unavailable: {detail.get('reason', '')}", "tier must be able to answer"
    def object_labels() -> str:
        return ",".join(str(item.get("label"))
                        for item in detail.get("objects", [])) or "nothing recognised"

    if kind == "object_present":
        labels = [str(item.get("label")) for item in detail.get("objects", [])]
        return check["label"] in labels, object_labels(), str(check["label"])
    if kind == "object_absent":
        labels = [str(item.get("label")) for item in detail.get("objects", [])]
        return check["label"] not in labels, object_labels(), f"not {check['label']}"
    if kind == "person_count":
        got = str(detail.get("people"))
        return int(detail.get("people", -1)) == int(check["count"]), got, str(check["count"])
    if kind == "person_present":
        got = str(detail.get("people"))
        return int(detail.get("people", 0)) >= int(check["count"]), got, f">={check['count']}"
    if kind == "colour":
        accepted = {str(check["name"])} | {str(name) for name in check.get("also", [])}
        got = str(detail.get("colour", ""))
        return got in accepted, got, "/".join(sorted(accepted))
    if kind == "fingers":
        got = str(detail.get("fingers"))
        return detail.get("fingers") == check["count"], got, str(check["count"])
    if kind == "identify":
        # A confirmed identification is the only answer that counts as naming the
        # thing. "That might be a cup" is honest and is scored as a miss, because
        # the matrix measures whether the robot can tell, not whether it hedges.
        label = str(check["label"])
        got_label = str(detail.get("label") or "")
        confirmed = bool(answer.confident) and got_label == label
        if check.get("expect") == "no":
            return not confirmed, got_label or "nothing confirmed", f"not {label}"
        return confirmed, got_label or "nothing confirmed", label
    if kind == "identify_unknown":
        word = str(check["word"])
        asked = [str(item).lower() for item in detail.get("asked") or []]
        ok = (detail.get("reason") == "label-not-in-vocabulary" and word.lower() in asked)
        return ok, str(detail.get("reason") or "answered from the frame"), \
            f'"{word}" reported as a word the model cannot say'
    if kind == "refuses":
        # "I cannot see a hand" is the correct answer to no hand in frame; a
        # number is a false positive however plausible it looks.
        empty_handed = (detail.get("fingers") is None
                        and detail.get("reason") == "no-hand")
        got = "no-hand" if empty_handed else str(detail.get("fingers"))
        return empty_handed, got, "no hand / refusal"
    return False, f"unknown check kind {kind!r}", "a check this harness understands"


def score_case(case: dict, record: dict | None, answer, *,
               awareness_role: str | None = None) -> dict:
    """One row of the matrix. `record` is the corpus entry, or None if unshot."""
    routing_ok, got, expected = check_routing(case, awareness_role=awareness_role)
    if record is None:
        return {
            "case_id": case["id"], "category": case["category"], "role": case["role"],
            "question": case["question"], "status": "unverified", "real": False,
            "routing_ok": routing_ok, "routing_got": got, "routing_expected": expected,
            "recognition_ok": None, "actual": "", "expected": "",
            "answer_text": "", "confident": None, "elapsed_ms": None,
            "frames": 0, "source": "not captured",
            "note": "no frame was captured for this case",
        }
    if not record.get("frames"):
        # No pixels, no measurement, whatever the record's own `source` claims.
        # Measured 2026-10-16: a shoot attempted while the service still held the
        # camera wrote `source: real` with `frames: []`, and the row below would
        # have been glad to score that as a pass on an answer from nothing.
        return {
            "case_id": case["id"], "category": case["category"], "role": case["role"],
            "question": case["question"], "status": "unverified", "real": False,
            "routing_ok": routing_ok, "routing_got": got, "routing_expected": expected,
            "recognition_ok": None, "actual": "", "expected": "",
            "answer_text": "", "confident": None, "elapsed_ms": None,
            "frames": 0, "source": "no frames captured",
            "note": "the corpus record exists but holds no frame",
        }
    if record.get("simulated"):
        return {
            "case_id": case["id"], "category": case["category"], "role": case["role"],
            "question": case["question"], "status": "excluded_simulated", "real": False,
            "routing_ok": routing_ok, "routing_got": got, "routing_expected": expected,
            "recognition_ok": None, "actual": "", "expected": "",
            "answer_text": "", "confident": None, "elapsed_ms": None,
            "frames": len(record.get("frames", [])), "source": "simulated",
            "note": "simulated pixels never count as real-camera accuracy",
        }
    recognition_ok, actual, truth = check_recognition(case, answer)
    status = "pass" if (routing_ok and recognition_ok is not False) else "fail"
    return {
        "case_id": case["id"], "category": case["category"], "role": case["role"],
        "question": case["question"], "status": status, "real": True,
        "routing_ok": routing_ok, "routing_got": got, "routing_expected": expected,
        "recognition_ok": recognition_ok, "actual": actual, "expected": truth,
        "answer_text": answer.text if answer is not None else "",
        "confident": bool(answer.confident) if answer is not None else None,
        "elapsed_ms": int(answer.elapsed_ms) if answer is not None else None,
        "frames": len(record.get("frames", [])), "source": record.get("source", "real"),
        "note": "",
    }


def aggregate(rows: list[dict]) -> dict:
    """Per-category and overall numbers, with the sample size attached."""
    categories = sorted({str(row["category"]) for row in rows})
    out: dict = {"categories": {}, "overall": {}, "counts": {}}

    for status in ("pass", "fail", "unverified", "excluded_simulated"):
        out["counts"][status] = sum(1 for row in rows if row["status"] == status)

    def summarise(selected: list[dict]) -> dict:
        scored = [row for row in selected if row["status"] in SCORED_STATUSES]
        recognised = [row for row in scored if row["recognition_ok"] is not None]
        latencies = [row["elapsed_ms"] for row in scored if row.get("elapsed_ms") is not None]
        routing = [row for row in selected if row.get("routing_ok") is not None]
        summary = {
            "cases": len(selected),
            "scored": len(scored),
            "passed": sum(1 for row in scored if row["status"] == "pass"),
            "unverified": sum(1 for row in selected if row["status"] == "unverified"),
            "excluded_simulated": sum(1 for row in selected
                                      if row["status"] == "excluded_simulated"),
            "recognition_n": len(recognised),
            "recognition_passed": sum(1 for row in recognised if row["recognition_ok"]),
            "routing_n": len(routing),
            "routing_passed": sum(1 for row in routing if row["routing_ok"]),
            "insufficient_evidence": len(recognised) < MIN_SAMPLE,
        }
        summary["accuracy"] = (round(summary["recognition_passed"] / summary["recognition_n"], 4)
                               if summary["recognition_n"] else None)
        summary["routing_accuracy"] = (round(summary["routing_passed"] / summary["routing_n"], 4)
                                       if summary["routing_n"] else None)
        summary["median_latency_ms"] = (
            round(statistics.median(latencies), 1) if latencies else None)
        summary["worst_latency_ms"] = max(latencies) if latencies else None
        return summary

    for name in categories:
        out["categories"][name] = summarise([row for row in rows if row["category"] == name])
    out["overall"] = summarise(rows)
    out["min_sample_for_a_percentage"] = MIN_SAMPLE
    return out


def render_markdown(rows: list[dict], summary: dict) -> str:
    def pct(value) -> str:
        return "-" if value is None else f"{value * 100:.1f}%"

    def cell(value) -> str:
        return "-" if value is None else str(value)

    lines = ["| case | cat | role | status | expected | actual | conf | ms |",
             "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    for row in rows:
        expected = row["expected"] or row["routing_expected"]
        actual = row["actual"] or row["routing_got"]
        confident = cell(None if row["confident"] is None
                         else ("yes" if row["confident"] else "no"))
        lines.append(f"| {row['case_id']} | {row['category']} | {row['role']} "
                     f"| {row['status']} | {expected} | {actual} | {confident} "
                     f"| {cell(row['elapsed_ms'])} |")
    lines += ["",
              "| category | real scored | recognition acc | routing acc "
              "| median ms | worst ms | n |",
              "| --- | --- | --- | --- | --- | --- | --- |"]
    for name, stats in sorted(summary["categories"].items()):
        flag = " (insufficient evidence)" if stats["insufficient_evidence"] else ""
        lines.append(f"| {name} | {stats['recognition_n']} "
                     f"| {pct(stats['accuracy'])}{flag} "
                     f"| {pct(stats['routing_accuracy'])} "
                     f"| {cell(stats['median_latency_ms'])} "
                     f"| {cell(stats['worst_latency_ms'])} | {stats['cases']} |")
    overall = summary["overall"]
    lines.append(f"| **overall** | {overall['recognition_n']} "
                 f"| {pct(overall['accuracy'])} "
                 f"| {pct(overall['routing_accuracy'])} "
                 f"| {cell(overall['median_latency_ms'])} "
                 f"| {cell(overall['worst_latency_ms'])} | {overall['cases']} |")
    counts = summary["counts"]
    lines += ["",
              f"pass {counts.get('pass', 0)} / fail {counts.get('fail', 0)} / "
              f"unverified {counts.get('unverified', 0)} / "
              f"excluded simulated {counts.get('excluded_simulated', 0)}"]
    return "\n".join(lines)


# -- the two hardware-facing commands ----------------------------------------

def load_frames(corpus_dir: Path, record: dict) -> list:
    """Every stored frame of one corpus record, in capture order.

    `cv2.imread` decodes BGR, the channel order the camera path hands the tiers.
    `camera.write_png` labels its header RGB and would swap blue and red in a
    saved frame, which is exactly the corruption a colour case cannot survive.
    """
    import cv2

    frames = []
    for name in record.get("frames") or []:
        path = Path(name)
        if not path.is_absolute():
            path = corpus_dir / str(record["role"]) / path
        array = cv2.imread(str(path))
        if array is None:
            raise SystemExit(f"corpus frame unreadable: {path}")
        frames.append(array)
    return frames


# -- open-ended look ---------------------------------------------------------

# Questions that route to NO bounded tier. "What is in front of you?" is not one
# of them: the objects tier owns that wording, and measuring it here would score
# a label list as though it were an open answer.
DEFAULT_OPEN_QUESTIONS = ("What do you see?", "Describe what you see.")


def summarise_open_ended(measurements: list[dict]) -> dict:
    """Cold is the first answer this process gave; everything after it is warm.

    Refusals are counted separately rather than averaged into a latency: "I
    cannot make out anything I recognise" is correct behaviour and a different
    fact from a slow answer. A composition that admitted it recognised nothing
    is not a scene description, and this says how often that happened.
    """
    cold = measurements[0] if measurements else None
    warm = measurements[1:]
    warm_ms = [int(item["elapsed_ms"]) for item in warm]
    out = {
        "asks": len(measurements),
        "cold_elapsed_ms": int(cold["elapsed_ms"]) if cold else None,
        "cold_question": cold["question"] if cold else "",
        "cold_answer": cold["answer"] if cold else "",
        "warm_asks": len(warm),
        "warm_median_ms": round(statistics.median(warm_ms), 1) if warm_ms else None,
        "warm_best_ms": min(warm_ms) if warm_ms else None,
        "warm_worst_ms": max(warm_ms) if warm_ms else None,
        "refusals": sum(1 for item in measurements if not item.get("available", True)),
        "unconfident": sum(1 for item in measurements
                           if item.get("available", True) and not item.get("confident")),
        "recognised_only": all(item.get("recognised_only") for item in measurements)
                           if measurements else False,
        "insufficient_evidence": len(warm) < MIN_SAMPLE,
    }
    return out


def render_open_ended(measurements: list[dict], summary: dict) -> str:
    def cell(value) -> str:
        return "-" if value is None else str(value)

    lines = ["| frame | role | question | ms | available | conf | answer |",
             "| --- | --- | --- | --- | --- | --- | --- |"]
    for item in measurements:
        lines.append(f"| {item['case_id']} | {item['role']} | {item['question']} "
                     f"| {cell(item['elapsed_ms'])} | {item['available']} "
                     f"| {'yes' if item['confident'] else 'no'} | {item['answer']} |")
    lines += ["",
              f"cold (first answer, ONNX session built here): "
              f"{cell(summary['cold_elapsed_ms'])} ms",
              f"warm over {summary['warm_asks']} further asks: median "
              f"{cell(summary['warm_median_ms'])} ms, best "
              f"{cell(summary['warm_best_ms'])} ms, worst "
              f"{cell(summary['warm_worst_ms'])} ms",
              f"refusals: {summary['refusals']} / unconfident: "
              f"{summary['unconfident']}",
              (f"(only {summary['warm_asks']} warm asks, below the "
               f"{MIN_SAMPLE} needed for a figure: read these as anecdotes)"
               if summary["insufficient_evidence"] else "")]
    return "\n".join(lines)


def command_shoot(args) -> int:
    """Capture one labelled burst per case of one role. Needs the cameras free."""
    from app.config.loader import load_robot_config
    from app.config.models import CameraRoleConfig
    from app.perception.vision.multicam import build_multicam_pipeline

    try:
        import cv2
    except ImportError as exc:
        raise SystemExit(f"cv2 is required on the board to write frames: {exc}") from exc

    cases = [case for case in load_plan(args.plan) if case["role"] == args.role]
    if args.scene:
        # Unattended capture: whatever is genuinely in front of the eye, burst
        # over time, to be annotated by a human afterwards. No expectation is
        # recorded here, because nobody has looked at the frames yet.
        cases = [{
            "id": f"scene-{args.role}-{index}", "category": "scene",
            "role": args.role, "question": "", "reps": args.frames,
            "check": {"kind": "routing_only"},
            "instruction": "unattended scene burst",
        } for index in range(args.bursts)]
    if args.only:
        wanted = {item.strip() for item in args.only.split(",")}
        cases = [case for case in cases if case["id"] in wanted]
    if not cases:
        print(f"no plan cases for role={args.role}")
        return 1

    out_dir = Path(Path(args.out).expanduser()) / args.role
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = Path(Path(args.out).expanduser()) / MANIFEST_NAME

    config = load_robot_config()
    from app.core.modes import REAL_PERCEPTION_MODES
    if str(config.mode) not in REAL_PERCEPTION_MODES:
        raise SystemExit(
            f"mode={config.mode} builds simulated cameras by design, so every "
            f"frame would be excluded from accuracy. Run the shoot the way the "
            f"service runs: ROBOT_MODE=vision-only (or hardware-test)."
        )
    other = "ground_camera" if args.role == "human" else "human_camera"
    vision = config.vision.model_copy(update={other: CameraRoleConfig(enabled=False)})
    from app.perception.vision.camera import list_libcamera_cameras
    pipe = build_multicam_pipeline(vision, cameras=list_libcamera_cameras(),
                                   mode=config.mode)
    pipe.open()
    channel = pipe.channel(args.role)
    status = channel.status()
    if status["simulated"]:
        pipe.close()
        raise SystemExit(
            f"role={args.role} is serving simulated pixels "
            f"({status.get('detail') or status['state']}); the corpus would be "
            f"100% excluded. Check the camera cable and that the live service "
            f"is stopped (it owns both cameras)."
        )
    camera_id = (status.get("camera") or {}).get("id", "")
    print(f"role={args.role} simulated={status['simulated']} "
          f"resolution={status['resolution']} camera={camera_id}")

    written = 0
    failed: list[str] = []
    try:
        with manifest_path.open("a", encoding="utf-8") as manifest:
            for case in cases:
                if not args.no_prompt and not args.scene:
                    print("\n" + "=" * 72)
                    print(f"CASE {case['id']}  [{case['category']}]  role={case['role']}")
                    print(f"ASK   {case['question']}")
                    print(f"SETUP {case['instruction']}")
                    answer = input("press ENTER to capture, 's' ENTER to skip, "
                                   "'q' ENTER to quit: ").strip().lower()
                    if answer == "q":
                        break
                    if answer == "s":
                        print(f"skip  {case['id']} (stays UNVERIFIED)")
                        continue
                frames = []
                for index in range(int(case.get("reps", 1))):
                    frame = channel.grab()
                    if frame is None:
                        break
                    path = out_dir / f"{case['id']}-{index}.png"
                    # cv2.imwrite, not the repo's write_png: that one dumps the
                    # BGRA array into an RGB header, so a red card comes back
                    # blue and every colour case would be scored on swapped
                    # pixels.
                    cv2.imwrite(str(path), frame.array)
                    frames.append(path.name)
                    if int(case.get("reps", 1)) > 1:
                        time.sleep(args.frame_gap)
                after = channel.status()
                if not frames:
                    # A record with no frame in it is not a shot. Measured
                    # 2026-10-16: with the service still holding the camera every
                    # grab returned None, and the manifest was written anyway with
                    # `source: real` and two cases marked "shot". The corpus must
                    # never contain an entry that looks measured.
                    failed.append(case["id"])
                    print(f"FAILED {case['id']}: captured no frame - the camera is "
                          f"busy (the running service owns both) or the cable is out")
                    continue
                record = {
                    "case_id": case["id"], "role": args.role, "frames": frames,
                    "simulated": bool(after.get("simulated")),
                    "source": "simulated" if after.get("simulated") else "real",
                    "resolution": after.get("resolution"), "camera_id": camera_id,
                    "captured_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                    "question": case["question"], "check": case.get("check"),
                    "expect_tier": case.get("expect_tier"),
                    "expect_role": case.get("expect_role"),
                    "category": case["category"],
                }
                manifest.write(json.dumps(record) + "\n")
                manifest.flush()
                written += 1
                print(f"shot  {case['id']}: {len(frames)} frame(s) source={record['source']}")
    finally:
        pipe.close()
    print(f"\nshot {written} case(s) into {args.out}")
    return 0


def command_score(args) -> int:
    """Run the stored frames through the production tiers and score them."""
    from app.config.loader import load_robot_config
    from app.perception.vision.tiers import FastVision

    corpus_dir = Path(Path(args.corpus).expanduser())
    records = load_corpus(corpus_dir)
    cases = load_plan(args.plan)
    annotations = {}
    annotation_path = Path(args.annotations or corpus_dir / "annotations.json")
    if annotation_path.exists():
        annotations = json.loads(annotation_path.read_text(encoding="utf-8"))
    for case_id, labels in annotations.items():
        record = records.get(case_id)
        if record is not None:
            cases.extend(scene_cases(record, labels))
    config = load_robot_config()

    detector_cost = None
    # The eye `vision.awareness_camera` puts the object family on, taken from the
    # config this run loaded rather than assumed: the deployed robot answers
    # "what is this" from one camera, and a case shot at the other must not be
    # scored as if it had measured the deployed path.
    awareness_role = str(getattr(config.vision, "awareness_camera", "human"))
    rows: list[dict] = []
    for case in cases:
        record = records.get(str(case.get("_scene_case_id") or case["id"]))
        if record is None or record.get("simulated"):
            rows.append(score_case(case, record, None,
                                   awareness_role=awareness_role))
            continue
        frames = load_frames(corpus_dir, record)
        cursor = {"index": 0}

        def grab(_hint=None, frames=frames, cursor=cursor, record=record):
            # The live tier polls a shared stream for several frames; a stored
            # burst is the same shape, so hand back the frames the operator
            # actually presented and hold the last one when they run out.
            index = min(cursor["index"], len(frames) - 1)
            cursor["index"] = index + 1
            return frames[index], record["role"], bool(record.get("simulated"))

        vision = FastVision(grab, config=config.vision, deadline_s=args.deadline_s)
        if detector_cost is None and args.warm_up:
            started = time.perf_counter()
            status = vision.warm_up_detector()
            detector_cost = {
                "elapsed_ms": int((time.perf_counter() - started) * 1000),
                "status": status,
            }
        answer = vision.answer(case["question"])
        rows.append(score_case(case, record, answer,
                               awareness_role=awareness_role))

    summary = aggregate(rows)
    summary["detector_cold_start"] = detector_cost
    summary["corpus"] = str(corpus_dir)
    summary["awareness_camera"] = awareness_role
    summary["note"] = ("latency is tier cost on stored frames; capture time is "
                       "excluded, and simulated frames are not counted. Routing is "
                       f"checked against vision.awareness_camera={awareness_role}, "
                       "the eye the running service answers the object tiers from.")

    out_json = Path(Path(args.out).expanduser()) if args.out else None
    if args.markdown:
        Path(args.markdown).write_text(render_markdown(rows, summary), encoding="utf-8")
    if out_json:
        out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text(json.dumps({"summary": summary, "rows": rows}, indent=2),
                            encoding="utf-8")
    print(render_markdown(rows, summary))
    if detector_cost:
        print(f"\ndetector cold start (load + first inference): "
              f"{detector_cost['elapsed_ms']} ms, loaded="
              f"{detector_cost['status'].get('loaded')}")
    return 0 if summary["counts"].get("fail", 0) == 0 else 1


def command_vqa(args) -> int:
    """Measure the open-ended look on stored REAL frames, cold first then warm.

    An open question ("what do you see?") is not a bounded tier: it has no
    pre-declared ground truth, so this cannot report accuracy. What it can report
    honestly is how long one composed answer takes before and after the detector
    is resident, how often the composition has to refuse, and - because the vision
    language model is not consulted here - that every sentence is a list of
    recognitions rather than a description of the scene.
    """
    from app.config.loader import load_robot_config
    from app.perception.vision.tiers import FastVision

    corpus_dir = Path(Path(args.corpus).expanduser())
    records = load_corpus(corpus_dir)
    real = [record for record in records.values() if not record.get("simulated")]
    excluded = len(records) - len(real)
    if not real:
        raise SystemExit(f"no real frames in {corpus_dir}: nothing to measure. "
                         "Shoot the corpus first (this script's `shoot`).")
    real.sort(key=lambda record: str(record.get("case_id")))
    if args.frames:
        real = real[:int(args.frames)]
    questions = [text for text in (args.questions or
                                   ",".join(DEFAULT_OPEN_QUESTIONS)).split(",")
                 if text.strip()]
    config = load_robot_config()

    measurements: list[dict] = []
    current: dict[str, Any] = {}

    def grab(hint=None):
        # The composition polls the shared stream, so replay the burst of the
        # record being measured and hold its last frame when the burst runs out.
        frames = current["frames"]
        index = min(current["cursor"], len(frames) - 1)
        current["cursor"] = index + 1
        return frames[index], current["role"], False

    vision = FastVision(grab, config=config.vision, deadline_s=args.deadline_s)
    for record in real:
        current.clear()
        current.update(frames=load_frames(corpus_dir, record),
                       role=str(record["role"]), cursor=0)
        for _ in range(max(1, int(args.reps))):
            for question in questions:
                started = time.perf_counter()
                answer = vision.answer_scene(question)
                elapsed = int((time.perf_counter() - started) * 1000)
                measurements.append({
                    "case_id": str(record["case_id"]), "role": str(record["role"]),
                    "question": question, "elapsed_ms": elapsed,
                    "available": bool(answer and answer.available),
                    "confident": bool(answer and answer.confident),
                    "recognised_only": bool(answer
                                            and answer.detail.get("recognised_only")),
                    "answer": answer.text if answer else "",
                    "reason": (answer.detail.get("reason", "")
                               if answer and not answer.available else ""),
                })
                print(f"{record['case_id']} {record['role']:6s} {elapsed:5d} ms "
                      f"{'ok ' if answer and answer.available else 'NO '} "
                      f"{answer.text if answer else '(no answer)'}")

    summary = summarise_open_ended(measurements)
    summary["corpus"] = str(corpus_dir)
    summary["real_frames"] = len(real)
    summary["simulated_excluded"] = excluded
    summary["note"] = ("no vision language model was called; each sentence is a "
                       "composition of the deterministic tiers over one real "
                       "frame, labelled as a list of recognitions")
    if args.out:
        out_path = Path(args.out).expanduser()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps({"summary": summary,
                                        "measurements": measurements}, indent=2),
                            encoding="utf-8")
    print()
    print(render_open_ended(measurements, summary))
    if excluded:
        print(f"\nexcluded {excluded} simulated record(s): they are not evidence "
              "of anything a real camera saw")
    if not summary["recognised_only"]:
        print("\nWARNING: at least one answer was not a labelled composition")
    refusals = [item for item in measurements if not item["available"]]
    if refusals:
        print(f"\n{len(refusals)} ask(s) could not look: "
              f"{refusals[0]['reason'] or 'no reason given'}")
    return 0


def command_status(args) -> int:
    """What has been shot and what is still UNVERIFIED."""
    records = load_corpus(Path(Path(args.corpus).expanduser()))
    cases = load_plan(args.plan)
    missing = [case["id"] for case in cases if case["id"] not in records]
    simulated = [case["id"] for case in cases
                 if records.get(case["id"], {}).get("simulated")]
    print(f"plan {len(cases)} cases / corpus {len(records)} shot")
    print(f"simulated frames (excluded from accuracy): {simulated or 'none'}")
    print(f"unverified ({len(missing)}): {missing or 'none'}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--plan", default=str(DEFAULT_PLAN))
    sub = parser.add_subparsers(dest="command", required=True)

    shoot = sub.add_parser("shoot", help="capture labelled frames for one role")
    shoot.add_argument("--role", choices=("human", "ground"), required=True)
    shoot.add_argument("--out", required=True)
    shoot.add_argument("--only", default="", help="comma-separated case ids")
    shoot.add_argument("--no-prompt", action="store_true",
                       help="capture every case without waiting for the operator")
    shoot.add_argument("--scene", action="store_true",
                       help="capture unattended scene bursts to annotate later")
    shoot.add_argument("--bursts", type=int, default=6,
                       help="scene bursts to capture (one corpus record each)")
    shoot.add_argument("--frames", type=int, default=4,
                       help="frames per scene burst")
    shoot.add_argument("--frame-gap", type=float, default=0.12,
                       help="seconds between frames in one burst")

    score = sub.add_parser("score", help="run stored frames through the tiers")
    score.add_argument("--corpus", required=True)
    score.add_argument("--out", default="", help="write the full result JSON here")
    score.add_argument("--markdown", default="", help="write a markdown report here")
    score.add_argument("--deadline-s", type=float, default=2.5)
    score.add_argument("--warm-up", action="store_true",
                       help="pay and report the detector's cold start first")
    score.add_argument("--annotations", default="",
                       help="human annotations for scene bursts (default: "
                            "<corpus>/annotations.json)")

    status = sub.add_parser("status", help="report what is still unverified")
    status.add_argument("--corpus", required=True)

    vqa = sub.add_parser("vqa", help="measure the open-ended look, cold then warm")
    vqa.add_argument("--corpus", required=True)
    vqa.add_argument("--questions", default="",
                     help=f"comma-separated asks (default: "
                          f"{', '.join(DEFAULT_OPEN_QUESTIONS)})")
    vqa.add_argument("--frames", type=int, default=0,
                     help="limit to N real records (default: all)")
    vqa.add_argument("--reps", type=int, default=3,
                     help="times each question is asked per record")
    vqa.add_argument("--deadline-s", type=float, default=2.5)
    vqa.add_argument("--out", default="", help="write the measurements JSON here")

    args = parser.parse_args()
    if args.command == "shoot":
        return command_shoot(args)
    if args.command == "score":
        return command_score(args)
    if args.command == "vqa":
        return command_vqa(args)
    return command_status(args)


if __name__ == "__main__":
    raise SystemExit(main())
