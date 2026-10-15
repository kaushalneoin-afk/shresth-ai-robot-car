"""Acceptance benchmark for the SHRESTH AI low-latency answer system (spec 7).

Runs on the Pi against the real Ollama and the deployed code. NO MOTOR PATH:
the agent is built with a mission requester that only records, and no
MotorService, gate, or serial link is ever constructed, so nothing can move
even while this runs. The ESP32 is absent anyway; the shresth-robot service
crash-loops, which is why the benchmark drives the same code paths the service
would, standalone and labelled.

What it measures, in order:
  1. deterministic router latency (arithmetic, time, status, greetings)
  2. model accuracy test set + per-request TTFT / first-sentence / total, warm
  3. cold-model cost (explicit Ollama eviction first)
  4. vision through moondream on a simulated frame (labelled SIMULATED)
  5. streamed speech and cancellation through the real VoiceService
  6. peak memory drain and thermals around the whole run

Output: one JSON document on stdout (and written to --out).

Usage (on the Pi):
    cd /home/krptech/piebot
    venv/bin/python scripts/acceptance_bench.py --out logs/acceptance.json
"""

from __future__ import annotations

import argparse
import json
import statistics
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from app.ai.agent import AIAgent, RobotStateView  # noqa: E402
from app.ai.answer import SpokenAnswerer  # noqa: E402
from app.ai.conversation import ConversationLog  # noqa: E402
from app.ai.ollama_client import OllamaClient  # noqa: E402
from app.config.loader import load_robot_config, resolve_state_dir  # noqa: E402
from app.voice.service import VoiceService  # noqa: E402


def _mem_available_mb() -> int:
    try:
        with open("/proc/meminfo", encoding="ascii") as handle:
            for line in handle:
                if line.startswith("MemAvailable"):
                    return int(line.split()[1]) // 1024
    except OSError:
        return -1


def _temp_c() -> float:
    try:
        return int(Path("/sys/class/thermal/thermal_zone0/temp").read_text()) / 1000.0
    except OSError:
        return -1.0


def _throttle_flags() -> str:
    for cmd in (["vcgencmd", "get_throttle"],
                ["sudo", "-n", "vcgencmd", "get_throttle"]):
        try:
            out = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
            if out.returncode == 0 and out.stdout.strip():
                return out.stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            continue
    return "unavailable"


class _MemWatch(threading.Thread):
    def __init__(self) -> None:
        super().__init__(daemon=True)
        self.low = _mem_available_mb()
        self.hi_temp = _temp_c()
        self._stop = threading.Event()

    def run(self) -> None:
        while not self._stop.is_set():
            self.low = min(self.low, _mem_available_mb())
            self.hi_temp = max(self.hi_temp, _temp_c())
            self._stop.wait(0.5)

    def stop(self) -> dict[str, Any]:
        self._stop.set()
        return {"min_mem_available_mb": self.low, "max_temp_c": round(self.hi_temp, 1)}


def _stats(values: list[float]) -> dict[str, Any]:
    clean = [round(v, 3) for v in values if v is not None]
    if not clean:
        return {"n": 0}
    clean_sorted = sorted(clean)
    p95 = clean_sorted[min(len(clean_sorted) - 1, int(0.95 * len(clean_sorted))) ]
    return {"n": len(clean), "median": round(statistics.median(clean), 3),
            "p95": round(p95, 3), "min": min(clean), "max": max(clean)}


# --------------------------------------------------------------------------- #
# 1 + 2a: deterministic router accuracy and latency
# --------------------------------------------------------------------------- #

DETERMINISTIC_CASES: list[tuple[str, tuple[str, ...]]] = [
    ("what is 17 plus 27", ("44",)),
    ("calculate 100 minus 37", ("63",)),
    ("what is 6 times 7", ("42",)),
    ("what is 144 divided by 12", ("12",)),
    ("what is twelve times twelve", ("144",)),
    ("what time is it", (":",)),
    ("what is today's date", ("october", "2026")),
]

# Same questions through the model with the instant router bypassed - this is
# what the robot would say if the deterministic layer did not exist.
MODEL_ARITHMETIC_CASES: list[tuple[str, tuple[str, ...]]] = [
    ("tell me, without using a calculator shortcut, what is 17 plus 27", ("44",)),
    ("in words, what is 6 times 7?", ("42",)),
]

CONVERSATION_CASES: list[tuple[str, tuple[str, ...]]] = [
    ("what is python", ("python",)),
    ("why is the sky blue", ("sky", "blue", "light")),
    ("what is the capital of France", ("paris",)),
    ("who wrote the play hamlet", ("shakespeare",)),
    ("how do you say hello in spanish", ("hola",)),
    ("what is a raspberry pi", ("pi", "computer", "raspberry")),
    ("give me a safety tip for working with batteries", ("batter", "safety", "care")),
    ("what do cats like to do", ("play", "sleep", "hunt", "like")),
    ("name one ocean", ("ocean", "pacific", "atlantic", "indian", "arctic",
                        "southern", "mediterranean", "sea")),
    ("what should i do if i spill water on electronics", ("dry", "unplug", "off")),
    ("how are you today", ("function", "ready", "ok", "good", "here", "well")),
]

REPEAT_CASES: list[str] = [
    "what is python", "what is the capital of Italy", "why do we need sleep",
    "what is a robot", "who built the pyramids", "tell me about the weather",
    "what is the speed of light", "explain what wifi is",
]


def run_deterministic(cfg: Any) -> list[dict[str, Any]]:
    """instant_answer + SpokenAnswerer, timed to the microsecond."""
    from app.ai.instant import instant_answer

    facts = {
        # The keys SpokenAnswerer actually reads, with a fresh-telemetry bound
        # so the staleness guards pass.
        "battery_mv": 8100, "battery_age_s": 2.0,
        "clearances_cm": {"front_center": 85.0}, "sonar_probed": True,
        "sonar_age_s": 3.0, "telemetry_max_age_s": 30.0,
        "camera": {"probed": True}, "uptime_s": 3600,
    }
    answerer = SpokenAnswerer(lambda: facts, robot_name=cfg.robot_name,
                              vendor=cfg.vendor, motion_ready=False)
    rows = []
    for text, keys in DETERMINISTIC_CASES:
        started = time.monotonic()
        text_answer = instant_answer(text) or ""
        if not text_answer:
            got = answerer.answer(text)
            text_answer = got.text if got is not None else ""
        latency_ms = round((time.monotonic() - started) * 1000, 3)
        low = text_answer.lower()
        rows.append({"request": text, "answer": text_answer,
                     "expected_any_of": list(keys),
                     "pass": any(k in low for k in keys),
                     "latency_ms": latency_ms, "router": "deterministic"})
    # greetings / status through the answerer directly
    for text, keys in [("hello there", ("hello", "hi")),
                       ("how are you", ("function", "ready", "ok", "good", "here")),
                       ("what is your battery level", ("8.1", "volt")),
                       ("is anything in front of you", ("85", "centimet"))]:
        started = time.monotonic()
        got = answerer.answer(text)
        latency_ms = round((time.monotonic() - started) * 1000, 3)
        text_answer = got.text if got is not None else ""
        low = text_answer.lower()
        rows.append({"request": text, "answer": text_answer,
                     "expected_any_of": list(keys),
                     "pass": any(k in low for k in keys),
                     "latency_ms": latency_ms, "router": "deterministic"})
    return rows


# --------------------------------------------------------------------------- #
# agent construction (no motors, ever)
# --------------------------------------------------------------------------- #

def build_agent(cfg: Any, *, with_vision: bool = False):
    llm = cfg.llm
    state = RobotStateView(lifecycle_state="idle", mode="simulation",
                           gate_state="disarmed",
                           battery_volts=None, simulated=True)
    requested: list[Any] = []

    def record_mission(cmd: Any) -> None:
        requested.append(cmd)

    vision = None
    if with_vision:
        from app.ai.bridge import RuntimeVisionAnalyzer
        from app.controllers.simulated import SimCameraController
        from app.hardware.simulation import MockCamera

        camera = SimCameraController(MockCamera(cfg.vision.width,
                                                cfg.vision.height))
        vision = RuntimeVisionAnalyzer(
            client=OllamaClient(llm.base_url, timeout_s=llm.request_timeout_s),
            camera=camera,
            model=llm.vision_model or llm.model,
            timeout_s=llm.vision_timeout_s,
            max_side=llm.vision_max_side,
            num_ctx=llm.num_ctx,
            structured_output=bool(llm.vision_structured_output),
        )
    agent = AIAgent(
        llm,
        lambda: state,
        mission_requester=record_mission,
        client=OllamaClient(llm.base_url, timeout_s=llm.request_timeout_s),
        log=ConversationLog(resolve_state_dir() / "logs" / "acceptance_bench.jsonl"),
        vision_analyzer=vision,
    )
    return agent, requested


def ask_timed(agent: AIAgent, text: str) -> dict[str, Any]:
    """One agent turn through the streaming path, with per-stage timings."""
    t0 = time.monotonic()
    first_sentence_at: float | None = None
    sentences: list[str] = []

    def on_sentence(sentence: str) -> None:
        nonlocal first_sentence_at
        if first_sentence_at is None:
            first_sentence_at = time.monotonic() - t0
        sentences.append(sentence)

    reply = agent.ask(text, on_sentence=on_sentence)
    total = time.monotonic() - t0
    return {
        "request": text,
        "answer": reply.text,
        "degraded": bool(getattr(reply, "degraded", False)),
        "model": getattr(reply, "model", ""),
        "ttft_first_sentence_s": round(first_sentence_at, 3)
            if first_sentence_at is not None else None,
        "total_s": round(total, 3),
        "sentences": sentences,
        "mem_after_mb": _mem_available_mb(),
        "temp_after_c": round(_temp_c(), 1),
    }


def run_model_set(agent: AIAgent, cases: list[tuple[str, tuple[str, ...]]],
                  router: str) -> list[dict[str, Any]]:
    rows = []
    for text, keys in cases:
        row = ask_timed(agent, text)
        low = row["answer"].lower()
        row["expected_any_of"] = list(keys)
        # keys are alternatives ("paris" or "france"), not a conjunction: an
        # answer passes when it carries any of the acceptable content words.
        row["pass"] = any(k in low for k in keys)
        row["router"] = router
        rows.append(row)
        print(json.dumps({"progress": row["request"],
                          "ttft_s": row["ttft_first_sentence_s"],
                          "total_s": row["total_s"], "pass": row["pass"]}),
              file=sys.stderr)
    return rows


# ---------------------------------------------------------------------------
# 5: streamed speech + cancellation through the real VoiceService
# ---------------------------------------------------------------------------

class _SilenceMic:
    """Produces a short fake recording; the room mic stays untouched."""

    simulated = True

    def is_available(self) -> bool:
        return True

    def record(self, duration: float | None = None, timeout: float = 5.0) -> bytes:
        time.sleep(0.05)
        return b"\x01\x02" * 4000

    def record_gated(self, **kwargs: Any) -> bytes:
        return self.record()


class _ScriptStt:
    simulated = True

    def __init__(self, transcripts: list[str]) -> None:
        self._ts = list(transcripts)

    def transcribe(self, audio: bytes) -> str:
        return self._ts.pop(0) if self._ts else "hello"


class _BenchSpeaker:
    """Records played seconds but touches no sound card (shared with kiosk)."""

    simulated = True

    def __init__(self) -> None:
        self.stopped = 0

    def play(self, audio: bytes) -> None:
        time.sleep(0.02)

    def stop(self) -> None:
        self.stopped += 1


def run_voice_streaming(cfg: Any, agent: AIAgent, espeak: Any) -> dict[str, Any]:
    """One streamed turn through the deployed orchestrator + VoiceService.

    Synthesis is the real espeak-ng path; the mic is a stub and the speaker
    only measures, because this box shares its sound card with the kiosk and
    its mic with nothing - the answer must not depend on the room being quiet.
    """
    from app.voice import VoiceOrchestrator

    question = "what is python"
    orch = VoiceOrchestrator(mic=_SilenceMic(), speaker=_BenchSpeaker(),
                             stt=_ScriptStt([question]), tts=espeak)
    service = VoiceService(orch, reply_timeout_s=180.0, retry_delay_s=0.05).start()
    row: dict[str, Any] = {"question": question}
    try:
        # Wait until the voice thread has *heard* the question and moved into
        # its collect phase before fragments flow: the listener clears stale
        # events at the top of each cycle, and a request still queued at the
        # drain point means the push would race that clear. In production the
        # main loop only asks after draining, so this ordering arrives for free.
        # The listener clears stale events at the top of each cycle, so wait
        # until the voice thread has heard the question and left its listen
        # block (the turn counter moves only after that) before fragments flow.
        # Production ordering gives this for free: the main loop only asks
        # after draining a request that was necessarily heard.
        deadline = time.monotonic() + 5.0
        while service._requests.qsize() < 1 and time.monotonic() < deadline:
            time.sleep(0.02)
        service.drain_requests()
        while service.turns < 1 and time.monotonic() < deadline:
            time.sleep(0.02)
        service.expect_slow_reply(180.0)
        t0 = time.monotonic()
        reply = agent.ask(question, on_sentence=service.reply_fragment)
        stream_s = time.monotonic() - t0
        service.reply(reply.text)
        # `turns` counts what was heard, not what was answered - it is already 1
        # while the listener is still collecting. The finished turn is what
        # `last_turn` publishes, so this waits for the record, not the request.
        deadline = time.monotonic() + 120.0
        while not service.last_turn and time.monotonic() < deadline:
            time.sleep(0.05)
        row["streamed_turn"] = dict(service.last_turn)
        row["agent_stream_s"] = round(stream_s, 3)
        # cancellation leg: sentence one is spoken, stop lands, nothing after
        # the stop may start speaking again.
        orch2 = VoiceOrchestrator(mic=_SilenceMic(), speaker=_BenchSpeaker(),
                                  stt=_ScriptStt(["tell me a long story"]),
                                  tts=espeak)
        service2 = VoiceService(orch2, reply_timeout_s=60.0,
                                retry_delay_s=0.05).start()
        try:
            deadline = time.monotonic() + 5.0
            while service2._requests.qsize() < 1 and time.monotonic() < deadline:
                time.sleep(0.02)
            while service2.turns < 1 and time.monotonic() < deadline:
                time.sleep(0.02)
            service2.reply_fragment("First sentence arrives and is spoken.")
            time.sleep(0.3)
            service2.cancel_speaking()
            service2.reply_fragment("Second sentence must never be spoken.")
            service2.reply("First sentence arrives and is spoken. "
                           "Second sentence must never be spoken.")
            deadline = time.monotonic() + 30.0
            while not service2.last_turn and time.monotonic() < deadline:
                time.sleep(0.05)
            turn2 = dict(service2.last_turn)
            row["cancel_turn"] = turn2
            # exactly one fragment spoken; the `final` after the stop must not
            # have restarted speech (fragments==1 and tts only for one sentence)
            row["cancel_ok"] = turn2.get("fragments") == 1
        finally:
            service2.stop()
    finally:
        service.stop()
    return row


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #

def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default="", help="write the JSON here too")
    parser.add_argument("--skip-vision", action="store_true")
    parser.add_argument("--skip-cold", action="store_true")
    args = parser.parse_args()

    cfg = load_robot_config()
    result: dict[str, Any] = {
        "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "host": subprocess.run(["hostname"], capture_output=True,
                               text=True).stdout.strip(),
        "config": {"model": cfg.llm.model, "vision_model": cfg.llm.vision_model,
                   "stream_chat": bool(getattr(cfg.llm, "stream_chat", False)),
                   "keep_alive": cfg.llm.keep_alive,
                   "chat_max_tokens": getattr(cfg.llm, "chat_max_tokens", None),
                   "num_ctx": cfg.llm.num_ctx},
        "hardware_note": "ESP32 absent; motors not built, not driven. Camera "
                         "frame SIMULATED. No serial link is opened by this "
                         "benchmark.",
    }
    watch = _MemWatch()
    watch.start()
    result["throttle_start"] = _throttle_flags()
    result["mem_start_mb"] = _mem_available_mb()

    result["deterministic"] = run_deterministic(cfg)

    agent, requested = build_agent(cfg, with_vision=not args.skip_vision)
    print(f"missions requested (must be 0): {len(requested)}", file=sys.stderr)

    # keep the model resident the way the deployed service does
    client = OllamaClient(cfg.llm.base_url, timeout_s=cfg.llm.request_timeout_s)
    client.generate("hello", model=cfg.llm.model, system="Reply with one word.",
                    options={"num_predict": 4}, keep_alive=cfg.llm.keep_alive)

    result["model_warm"] = run_model_set(agent, MODEL_ARITHMETIC_CASES,
                                         "model_arithmetic")
    result["model_warm"] += run_model_set(agent, CONVERSATION_CASES, "model_chat")
    result["model_repeats"] = [ask_timed(agent, text) for text in REPEAT_CASES]
    for r in result["model_repeats"]:
        r["router"] = "model_chat"
        print(json.dumps({"progress": "repeat: " + r["request"],
                          "ttft_s": r["ttft_first_sentence_s"],
                          "total_s": r["total_s"]}), file=sys.stderr)

    warm_rows = result["model_warm"] + result["model_repeats"]
    warm_ttft = [r["ttft_first_sentence_s"] for r in warm_rows
                 if r["ttft_first_sentence_s"] is not None]
    warm_total = [r["total_s"] for r in warm_rows]
    result["warm_stats"] = {"ttft_first_sentence_s": _stats(warm_ttft),
                            "total_s": _stats(warm_total)}

    if not args.skip_cold:
        client._request("/api/generate", {"model": cfg.llm.model, "prompt": "",
                                          "stream": False, "keep_alive": "0"})
        time.sleep(2.0)
        cold = ask_timed(agent, "tell me one fact about the moon")
        cold["router"] = "model_cold"
        result["model_cold"] = cold

    if not args.skip_vision:
        # Evict everything first. Measured 2026-10-14: a look asked while the
        # text model shared the RAM did not finish in 300 s; the same look on a
        # board whose only model was moondream answered in 34-49 s. The robot's
        # own release path covers this in service; the bench reproduces the
        # one-resident condition deterministically rather than racing it.
        for name in list(client.loaded_models()):
            client.generate("hi", model=name,
                            options={"num_predict": 1, "num_ctx": 512},
                            keep_alive="0", timeout_s=180.0)
        time.sleep(2.0)
        result["vision_loaded_before"] = client.loaded_models()
        looked = ask_timed(agent, "what do you see in front of you?")
        looked["router"] = "agent_vision_route"
        looked["expected_via"] = "moondream via _answer_by_looking"
        looked["frame"] = "SIMULATED MockCamera pattern"
        result["vision_routed"] = looked

    try:
        from app.voice.hardware import EspeakTTS

        espeak = EspeakTTS()
    except Exception as exc:  # noqa: BLE001
        espeak = None
        result["voice_error"] = f"espeak unavailable: {exc}"
    if espeak is not None:
        # The vision leg hands the text model's RAM back; warm it again so the
        # spoken-stream leg is measured warm, the way a normal conversation is.
        agent.warm_up()
        result["voice_streaming"] = run_voice_streaming(cfg, agent, espeak)

    result["watch"] = watch.stop()
    result["throttle_end"] = _throttle_flags()
    result["mem_end_mb"] = _mem_available_mb()
    result["temp_end_c"] = round(_temp_c(), 1)

    all_rows = (result["deterministic"] + result["model_warm"]
                + result["model_repeats"])
    result["summary"] = {
        "requests_timed": len(all_rows) + 1 + (2 if "vision_direct" in result
                                               or "vision_routed" in result else 0),
        "deterministic_pass": sum(1 for r in result["deterministic"] if r["pass"]),
        "deterministic_total": len(result["deterministic"]),
        "model_pass": sum(1 for r in result["model_warm"] if r.get("pass")),
        "model_total": len(result["model_warm"]),
        "model_repeat_errors": sum(1 for r in result["model_repeats"]
                                   if r["degraded"]),
        "missions_requested": len(requested),
    }
    blob = json.dumps(result, indent=2, ensure_ascii=False)
    print(blob)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(blob, encoding="utf-8")


if __name__ == "__main__":
    main()
