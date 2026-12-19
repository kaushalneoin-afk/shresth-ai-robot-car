"""Measure real object-awareness latency on frames read from disk.

Answers one question with numbers, in this order:

1. DETECTOR - the wall time of `OnnxDetector.detect()` on real saved frames: a
   cold first call (which pays the lazy ONNX session load), then repeated warm
   calls on the SAME frame and on DISTINCT frames, so session reuse is
   demonstrable rather than assumed.
2. SPLIT    - how much of that wall time is inference (`last_infer_ms`) and how
   much is the pre/post work (`letterbox` + `decode_yolo`), measured by calling
   those public helpers directly.
3. TIERS    - the end-to-end "ask about a frame" time through the shipping fast
   path: `FastVision(grab, config=..., deadline_s=...)` fed the saved frames in
   order, timing `answer(...)` per frame per question.
4. HOST     - best-effort, clearly optional host resources while it runs (load
   average, free memory, SoC temperature via `vcgencmd`, peak RSS).

The live `shresth-robot` service holds the cameras and the microphone, so this
bench NEVER opens a camera: it works only from saved frames (AGENTS.md). Vision
only: it never touches the serial link or motors.

Truthfulness (AGENTS.md section 2): every number is measured in this run or is
labelled `unverified`. `--simulate` builds synthetic frames in memory and marks
EVERY output line `SIMULATED / UNVERIFIED` so simulated figures can never be
mistaken for real ones. A missing model or a missing ONNX Runtime is reported
loudly with the detector's own `load_error()` and a non-zero exit in a real run,
never replaced by a zero.

Run on saved frames on the Pi::

    /home/krptech/piebot/venv/bin/python scripts/vision_awareness_bench.py \
        --frames /home/krptech/piebot/logs/hand --limit 8 \
        --json-out logs/vision_awareness_bench.json

Run without a model or hardware (honest simulated dry run)::

    python scripts/vision_awareness_bench.py --simulate --limit 3
"""
from __future__ import annotations

import argparse
import json
import shutil
import statistics
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

ROOT = Path(__file__).resolve().parents[1]
IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png", ".bmp")
DEFAULT_QUESTIONS = ("What objects are here?", "Is there a bottle in front of you?")
BANNER = "SIMULATED / UNVERIFIED"


def _now_ms() -> float:
    return time.perf_counter() * 1000.0


def _stats(values: list[float]) -> dict:
    """median/p95/min/max over wall times, or unverified when no samples."""
    if not values:
        return {"n": 0, "median_ms": None, "p95_ms": None,
                "min_ms": None, "max_ms": None, "unverified": True}
    ordered = sorted(values)
    p95 = ordered[min(len(ordered) - 1, int(0.95 * len(ordered)))]
    return {"n": len(ordered),
            "median_ms": round(statistics.median(ordered), 1),
            "p95_ms": round(p95, 1),
            "min_ms": round(ordered[0], 1),
            "max_ms": round(ordered[-1], 1),
            "unverified": False}


def _require_cv2():
    try:
        import cv2
    except ImportError as exc:  # pragma: no cover - board-only path
        raise SystemExit(f"cv2 is required (apt install python3-opencv): {exc}") from exc
    return cv2


def _require_numpy():
    try:
        import numpy as np
    except ImportError as exc:  # pragma: no cover - board-only path
        raise SystemExit(f"numpy is required for --simulate frames: {exc}") from exc
    return np


# -- host resources: all best-effort, degrade to "unavailable" on Windows ------

def _loadavg() -> object:
    try:
        with open("/proc/loadavg") as fh:
            return [float(x) for x in fh.read().split()[:3]]
    except (OSError, ValueError):
        return "unavailable"


def _mem_available_mb() -> object:
    try:
        for line in open("/proc/meminfo"):
            if line.startswith("MemAvailable"):
                return int(line.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        pass
    return "unavailable"


def _peak_rss_mb() -> object:
    try:
        import resource
    except ImportError:
        return "unavailable"
    try:
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024
    except (OSError, ValueError):
        return "unavailable"


def _soc_temp() -> object:
    """SoC temperature via `vcgencmd measure_temp`, else the string 'unavailable'."""
    if shutil.which("vcgencmd") is None:
        return "unavailable"
    try:
        out = subprocess.run(["vcgencmd", "measure_temp"], capture_output=True,
                             text=True, timeout=2.0, check=False).stdout
    except (OSError, subprocess.SubprocessError):
        return "unavailable"
    try:
        return float(out.split("=", 1)[1].split("'", 1)[0])
    except (IndexError, ValueError):
        return "unavailable"


def _host_resources() -> dict:
    return {"cpu_loadavg_1_5_15": _loadavg(),
            "mem_available_mb": _mem_available_mb(),
            "peak_rss_mb": _peak_rss_mb(),
            "soc_temp_c": _soc_temp(),
            "unverified": False}


# -- frames -------------------------------------------------------------------

def _resolve_model(path: str) -> str:
    p = Path(path).expanduser()
    if p.is_absolute():
        return str(p)
    if p.exists():
        return str(p)
    return str(ROOT / p)


def discover_frames(directory: Path, limit: int) -> list[Path]:
    if not directory.is_dir():
        raise SystemExit(f"--frames {directory} is not a directory")
    found = sorted(p for p in directory.rglob("*")
                   if p.is_file() and p.suffix.lower() in IMAGE_SUFFIXES)
    if limit > 0:
        found = found[:limit]
    return found


def synthetic_frames(count: int, np) -> list:
    """Deterministic synthetic BGR frames, built in memory (never a real scene)."""
    frames = []
    for i in range(max(1, count)):
        img = np.full((480, 640, 3), 40 + 12 * i, dtype=np.uint8)
        cv2 = _require_cv2()
        cv2.rectangle(img, (120 + 20 * i, 120), (360 + 20 * i, 360), (30, 200, 30), -1)
        cv2.circle(img, (480, 240), 60, (20, 20, 220), -1)
        frames.append(img)
    return frames


# -- sections -----------------------------------------------------------------

def section_detector(frames: list, model_path: str, input_size: int,
                     threads: int, conf: float, reps: int) -> dict:
    """Cold + warm detect() timings, session-reuse proof. Raises SystemExit on a
    real run when the model/runtime is missing; marks unverified when told to."""
    from app.perception.vision.onnxdetect import OnnxDetector

    detector = OnnxDetector(model_path, input_size=input_size, threads=threads,
                            conf_thr=conf)
    error = detector.load_error()
    if error:
        return {"status": "unavailable", "load_error": error,
                "session_creations": 0, "single_session": False,
                "cold_first_call_ms": None, "load_time_s": None,
                "last_infer_ms": None, "same_frame": {"unverified": True},
                "distinct_frames": {"unverified": True}, "unverified": True}

    # Cold first call: this is the call that lazily creates the ONNX session.
    first = frames[0]
    started = _now_ms()
    detections = detector.detect(first)
    cold_ms = round(_now_ms() - started, 1)
    session_id = id(detector._session)  # noqa: SLF001 - bench observes reuse, no logic
    creations = 1

    same_times = []
    for _ in range(max(1, reps)):
        started = _now_ms()
        detector.detect(first)
        same_times.append(_now_ms() - started)
        if id(detector._session) != session_id:  # noqa: SLF001
            creations += 1
            session_id = id(detector._session)  # noqa: SLF001

    distinct_times = [cold_ms]
    for frame in frames:
        started = _now_ms()
        detector.detect(frame)
        distinct_times.append(_now_ms() - started)
        if id(detector._session) != session_id:  # noqa: SLF001
            creations += 1
            session_id = id(detector._session)  # noqa: SLF001

    return {"status": "measured",
            "model": model_path,
            "input_size": detector.input_size,
            "threads": threads,
            "conf": conf,
            "cold_first_call_ms": cold_ms,
            "load_time_s": detector.load_time_s,
            "last_infer_ms": detector.last_infer_ms,
            "first_call_detections": len(detections),
            "first_call_labels": sorted({d.class_id for d in detections}),
            "same_frame": _stats(same_times),
            "distinct_frames": _stats(distinct_times[1:]),
            "session_creations": creations,
            "single_session": creations == 1,
            "warm_is_faster_than_cold": bool(same_times) and min(same_times) < cold_ms,
            "unverified": False}


def section_split(detector_ready: bool, model_path: str, input_size: int,
                  threads: int, conf: float, frame, reps: int) -> dict:
    """Separate letterbox (pre), inference (run) and decode (post) costs using the
    public helpers, so awareness overhead is visible apart from the model."""
    if not detector_ready:
        return {"status": "unavailable", "note": "detector not loaded; nothing to split",
                "unverified": True}
    from app.perception.vision.onnxdetect import OnnxDetector, decode_yolo, letterbox

    detector = OnnxDetector(model_path, input_size=input_size, threads=threads,
                           conf_thr=conf)
    try:
        session = detector.load()
    except Exception as exc:  # noqa: BLE001 - a bench row, not a crash
        return {"status": "unavailable", "load_error": str(exc), "unverified": True}

    pre, infer, post = [], [], []
    kept = 0
    for _ in range(max(1, reps)):
        started = _now_ms()
        blob, box = letterbox(frame, detector.input_size)
        pre.append(_now_ms() - started)
        started = _now_ms()
        raw = session.run(None, {detector._feed_name: blob})[0]  # noqa: SLF001
        infer.append(_now_ms() - started)
        started = _now_ms()
        detections = decode_yolo(raw, box, conf_thr=conf,
                                 class_names=detector.class_names,
                                 input_size=detector.input_size)
        post.append(_now_ms() - started)
        kept = len(detections)
    return {"status": "measured", "reps": max(1, reps),
            "letterbox_pre": _stats(pre),
            "inference_run": _stats(infer),
            "decode_yolo_post": _stats(post),
            "detections": kept,
            "unverified": False}


def section_tiers(frames: list, model_path: str, input_size: int, threads: int,
                  conf: float, role: str, questions: list[str],
                  deadline_s: float) -> dict:
    """End-to-end `FastVision.answer(...)` latency, frames served in order."""
    from app.perception.vision.tiers import FastVision, resolve_tier

    config = SimpleNamespace(onnx_model_path=model_path,
                             confidence_threshold=conf,
                             detection_input_size=input_size,
                             detection_threads=threads)
    state = {"frame": None, "role": role, "simulated": False}

    def grab(_hint):
        return state["frame"], state["role"], state["simulated"]

    vision = FastVision(grab, config=config, deadline_s=deadline_s)
    out: dict[str, dict] = {}
    for question in questions:
        times: list[float] = []
        tiers = set()
        errors: list[str] = []
        unavailable = 0
        for frame, meta in frames:
            state.update(frame=frame, simulated=meta["simulated"])
            started = _now_ms()
            try:
                answer = vision.answer(question)
            except Exception as exc:  # noqa: BLE001 - report honestly, do not fabricate
                errors.append(f"{type(exc).__name__}: {str(exc)[:120]}")
                continue
            times.append(_now_ms() - started)
            if answer is not None:
                tiers.add(answer.tier)
                if not answer.available:
                    unavailable += 1
        out[question] = {"tier_for_question": resolve_tier(question),
                         "tiers_observed": sorted(tiers),
                         "questions_answered": len(times),
                         "unavailable_answers": unavailable,
                         "errors": sorted(set(errors)),
                         "answer_ms": _stats(times),
                         "unverified": not times or bool(errors) or unavailable > 0}
    return {"config_model": model_path, "role": role, "per_question": out,
            "detector_status": vision.detector_status(),
            "unverified": any(v["unverified"] for v in out.values())}


# -- reporting ----------------------------------------------------------------

def _fmt_ms(stats: dict) -> str:
    if stats.get("unverified") or not stats.get("n"):
        return "UNVERIFIED (no samples)"
    return (f"n={stats['n']} median={stats['median_ms']} "
            f"p95={stats['p95_ms']} min={stats['min_ms']} max={stats['max_ms']}")


def render(report: dict, simulate: bool) -> list[str]:
    def line(text: str) -> str:
        return f"[{BANNER}] {text}" if simulate else text

    lines = [line(f"object-awareness bench - mode={report['mode']}")]
    lines.append(line(f"model={report['model']['path']} exists={report['model']['exists']} "
                      f"onnxruntime_importable={report['model']['onnxruntime_importable']} "
                      f"load_error={report['model']['load_error'] or '(none)'}"))
    lines.append(line(f"frames={len(report['frames'])} "
                      f"sources={report['frame_provenance']}"))

    d = report["detector"]
    lines.append(line("== 1. detector detect() wall time =="))
    if d.get("status") == "measured":
        lines.append(line(f"  cold first call (lazy load) = {d['cold_first_call_ms']} ms "
                          f"load_time_s={d['load_time_s']} "
                          f"last_infer_ms={d['last_infer_ms']}"))
        lines.append(line(f"  same-frame warm calls : {_fmt_ms(d['same_frame'])} ms"))
        lines.append(line(f"  distinct-frame calls  : {_fmt_ms(d['distinct_frames'])} ms"))
        lines.append(line(f"  session creations={d['session_creations']} "
                          f"single_session={d['single_session']} "
                          f"warm_faster_than_cold={d['warm_is_faster_than_cold']}"))
        lines.append(line(f"  first-call detections={d['first_call_detections']} "
                          f"labels={d['first_call_labels']}"))
    else:
        lines.append(line(f"  UNVERIFIED: detector unavailable -> {d.get('load_error')}"))

    s = report["decode_split"]
    lines.append(line("== 2. letterbox / inference / decode split =="))
    if s.get("status") == "measured":
        lines.append(line(f"  pre  letterbox : {_fmt_ms(s['letterbox_pre'])} ms"))
        lines.append(line(f"  run  inference : {_fmt_ms(s['inference_run'])} ms"))
        lines.append(line(f"  post decode_yolo: {_fmt_ms(s['decode_yolo_post'])} ms"))
    else:
        lines.append(line(f"  UNVERIFIED: {s.get('note') or s.get('load_error')}"))

    lines.append(line("== 3. FastVision.answer end-to-end =="))
    for question, block in report["tiers"]["per_question"].items():
        status = "UNVERIFIED" if block["unverified"] else "measured"
        lines.append(line(f"  '{question}' tier={block['tier_for_question']} "
                          f"[{status}] {_fmt_ms(block['answer_ms'])} ms"))
        if block["errors"]:
            lines.append(line(f"    errors: {block['errors']}"))

    h = report["host_resources"]
    lines.append(line("== 4. host resources (best-effort) =="))
    lines.append(line(f"  loadavg={h['cpu_loadavg_1_5_15']} "
                      f"mem_avail_mb={h['mem_available_mb']} "
                      f"peak_rss_mb={h['peak_rss_mb']} "
                      f"soc_temp_c={h['soc_temp_c']}"))
    return lines


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Measure object-awareness latency on frames from disk (never a camera).")
    parser.add_argument("--frames", default="",
                        help="directory of saved frame images (required unless --simulate)")
    parser.add_argument("--limit", type=int, default=0,
                        help="max frames to use (default: all found)")
    parser.add_argument("--model", default="models/yolo11n.onnx",
                        help="ONNX model path (default models/yolo11n.onnx)")
    parser.add_argument("--input-size", type=int, default=640, help="detector input px")
    parser.add_argument("--threads", type=int, default=2, help="intra-op threads")
    parser.add_argument("--conf", type=float, default=0.4, help="confidence threshold")
    parser.add_argument("--reps", type=int, default=10,
                        help="warm repeats on the same frame (default 10)")
    parser.add_argument("--role", choices=("human", "ground"), default="ground",
                        help="label each frame is tagged with for the tiers")
    parser.add_argument("--questions", default="",
                        help="pipe-separated questions; default the two awareness asks")
    parser.add_argument("--deadline-s", type=float, default=2.5,
                        help="FastVision per-question deadline")
    parser.add_argument("--json-out", default="", help="write the JSON report here")
    parser.add_argument("--simulate", action="store_true",
                        help="use in-memory synthetic frames; mark every line SIMULATED")
    args = parser.parse_args()

    questions = ([q.strip() for q in args.questions.split("|") if q.strip()]
                 if args.questions else list(DEFAULT_QUESTIONS))

    # Assemble the frame list with per-frame provenance.
    frame_tuples: list[tuple] = []   # (array, meta)
    frames_meta: list[dict] = []
    if args.simulate:
        np = _require_numpy()
        for index, img in enumerate(synthetic_frames(args.limit or 3, np)):
            frame_tuples.append((img, {"simulated": True, "real": False,
                                       "file": f"synthetic#{index}"}))
            frames_meta.append({"file": f"synthetic#{index}", "real": False,
                                "simulated": True, "role": args.role,
                                "dimensions": f"{img.shape[1]}x{img.shape[0]}"})
    else:
        if not args.frames:
            raise SystemExit("--frames DIR is required unless --simulate is set")
        cv2 = _require_cv2()
        directory = Path(args.frames).expanduser()
        found = discover_frames(directory, args.limit)
        if not found:
            raise SystemExit(f"no image frames found under {directory} "
                             f"(looked for {', '.join(IMAGE_SUFFIXES)})")
        for path in found:
            img = cv2.imread(str(path))
            if img is None:
                frames_meta.append({"file": str(path), "real": True,
                                    "simulated": False, "role": args.role,
                                    "unreadable": True, "unverified": True})
                continue
            frame_tuples.append((img, {"simulated": False, "real": True,
                                       "file": str(path)}))
            frames_meta.append({"file": str(path), "real": True, "simulated": False,
                                "role": args.role,
                                "dimensions": f"{img.shape[1]}x{img.shape[0]}"})

    if not frame_tuples:
        raise SystemExit("no readable frames to measure - nothing to bench")

    model_path = _resolve_model(args.model)

    # Model / runtime facts, computed without loading (load_error never loads).
    onnxruntime_ok = True
    try:
        import onnxruntime  # noqa: F401
    except Exception:  # noqa: BLE001 - onnxruntime is an optional dependency
        onnxruntime_ok = False
    probe = {"path": model_path, "exists": Path(model_path).exists(),
             "onnxruntime_importable": onnxruntime_ok, "load_error": ""}
    try:
        from app.perception.vision.onnxdetect import OnnxDetector
        probe["load_error"] = OnnxDetector(model_path).load_error()
    except Exception as exc:  # noqa: BLE001
        probe["load_error"] = f"cannot construct detector: {exc}"

    # Fail loudly on a REAL run when the model / runtime is missing.
    if not args.simulate and probe["load_error"]:
        print(f"FATAL: object detector cannot run -> {probe['load_error']}", flush=True)
        print("Nothing was measured; not reporting zeros. "
              "Pass --simulate for a labelled synthetic dry run.", flush=True)
        return 2

    detector_report = section_detector([ft[0] for ft in frame_tuples], model_path,
                                       args.input_size, args.threads, args.conf, args.reps)
    ready = detector_report.get("status") == "measured"
    split_report = section_split(ready, model_path, args.input_size, args.threads,
                                 args.conf, frame_tuples[0][0], max(3, min(args.reps, 5)))
    tiers_report = section_tiers(frame_tuples, model_path, args.input_size,
                                 args.threads, args.conf, args.role, questions,
                                 args.deadline_s)

    unverified = (args.simulate
                  or detector_report.get("unverified", True)
                  or split_report.get("unverified", True)
                  or tiers_report.get("unverified", True))

    report = {
        "generated_by": "scripts/vision_awareness_bench.py",
        "mode": "simulate" if args.simulate else "real",
        "banner": BANNER if args.simulate else None,
        "unverified": bool(unverified),
        "frame_provenance": ("all synthetic frames" if args.simulate
                             else f"{len(frame_tuples)} real frame file(s) from {args.frames}"),
        "frames": frames_meta,
        "model": probe,
        "detector": detector_report,
        "decode_split": split_report,
        "tiers": tiers_report,
        "host_resources": _host_resources(),
    }

    for line_text in render(report, args.simulate):
        print(line_text, flush=True)
    if args.json_out:
        out_path = Path(args.json_out).expanduser()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
        prefix = f"[{BANNER}] " if args.simulate else ""
        print(f"{prefix}json written -> {out_path}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
