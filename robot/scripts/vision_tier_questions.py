"""Ask the goal questions through the shipping fast-vision path, on real frames.

Section B of the vision brief is only satisfied when the questions a person
actually says - "how many fingers am I showing?", "what colour is this?" - come
back from the deterministic tiers in about a second on this board. This script
exercises the real objects (`RealCamera` -> `FrameStream` ->
`RuntimeVisionAnalyzer.describe_fast`) rather than a reimplementation, and prints
the answer, the tier that produced it, the milliseconds it took, and what the
frame actually was.

It never sends a question to Ollama: a tier that falls through is reported as
falling through, which is the honest result for an open-ended question.

Vision only - no serial link, no motor path, no GPIO.
"""

from __future__ import annotations

import argparse
import os
import statistics
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.ai.bridge import RuntimeVisionAnalyzer  # noqa: E402
from app.config.loader import load_robot_config  # noqa: E402
from app.hardware.real.backends import RealCamera  # noqa: E402
from app.perception.vision.tiers import resolve_tier  # noqa: E402

# The exact question shapes from the brief, in the order a bench would run them.
QUESTIONS = [
    "How many fingers am I showing?",
    "What colour is this?",
    "Is there a person in front of you?",
    "What is in front of you?",
    "What is this object?",
    "Is this a cup?",
    "Is this a box?",
    "Describe what you see.",
]


def _temp_c() -> str:
    try:
        return subprocess.run(["vcgencmd", "measure_temp"], capture_output=True,
                              text=True, timeout=2.0).stdout.strip() or "n/a"
    except Exception:  # noqa: BLE001 - a missing tool is a fact, not a crash
        return "n/a"


def _mem_available_mb() -> str:
    try:
        with open("/proc/meminfo", encoding="utf-8") as handle:
            for line in handle:
                if line.startswith("MemAvailable:"):
                    return f"{int(line.split()[1]) // 1024} MB"
    except OSError:
        pass
    return "n/a"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeat", type=int, default=2,
                        help="how many times to ask each question")
    parser.add_argument("--questions", nargs="*", default=None,
                        help="override the question list")
    parser.add_argument("--model", default="",
                        help="ONNX model to use for object/person questions")
    args = parser.parse_args()

    cfg = load_robot_config()
    if args.model:
        cfg.vision.onnx_model_path = args.model
        cfg.vision.detection_model = "onnx"
    questions = args.questions or QUESTIONS

    camera = RealCamera(cfg.vision, mode="hardware-test")
    # No Ollama client: the fast tiers must answer from the frame alone, and a
    # question that needs the model is reported as such instead of being asked.
    analyzer = RuntimeVisionAnalyzer(client=None, camera=camera, model="none",
                                     vision_config=cfg.vision)

    print(f"vision: detection_model={cfg.vision.detection_model} "
          f"onnx={cfg.vision.onnx_model_path or '-'} "
          f"threads={cfg.vision.detection_threads} "
          f"fast_tiers={cfg.vision.fast_tiers_enabled} "
          f"deadline={cfg.vision.fast_tier_deadline_s}s")
    print(f"start: temp={_temp_c()} mem={_mem_available_mb()}")

    warm = camera.grab()
    print(f"warm-up grab: {warm.get('source')} stale={warm.get('stale')} "
          f"roles={sorted((warm.get('data') or {}).keys())}")

    timings: dict[str, list[int]] = {}
    for question in questions:
        tier = resolve_tier(question)
        for _attempt in range(args.repeat):
            started = time.perf_counter()
            answer = analyzer.describe_fast(question)
            elapsed = int((time.perf_counter() - started) * 1000)
            if answer is None:
                verdict = (f"no tier for this question -> VLM path "
                           f"({tier or 'open-ended'})")
            elif not answer.get("available"):
                verdict = f"tier {answer.get('tier')} unavailable -> {answer.get('reason')}"
            else:
                verdict = (f"{answer.get('answer')} "
                           f"[confident={answer.get('confident')} "
                           f"camera={answer.get('camera')} "
                           f"simulated={answer.get('simulated')}]")
                timings.setdefault(str(answer.get("tier")), []).append(
                    answer.get("elapsed_ms", elapsed))
            print(f"  {question!r:45} -> {verdict}")
            time.sleep(0.2)

    print("tier medians (as reported by the tier itself):")
    for name, values in sorted(timings.items()):
        print(f"  {name:<9} n={len(values)} median={statistics.median(values):.0f}ms "
              f"max={max(values)}ms")
    print(f"end: temp={_temp_c()} mem={_mem_available_mb()} "
          f"captures={camera.stream.grabs if camera.stream else '-'}")
    camera.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
