"""Bench: local LLM agent against a REAL Ollama server. NEVER sends motor frames.

This harness has NO motor path: it constructs the agent with a mission
requester that only *records* requests, and never builds a MotorService, a
SafetyGate, or a link. So the worst case is a printed line saying a mission was
requested. Nothing can move.

It exists to answer four questions on the real Pi:
  1. Is Ollama reachable and is the model actually pulled?
  2. How long does one reply take on this hardware (is it usable at all)?
  3. Does the degraded/fallback path behave when the server is down?
  4. (--look) What does one vision turn cost, and does the answer come from
     the camera the question points at?

Usage (from robot/, on the Pi):
    PIEBOT_UART_PORT=/dev/ttyACM0 venv/bin/python scripts/bench_llm_agent.py
    venv/bin/python scripts/bench_llm_agent.py --offline   # force the fallback
    venv/bin/python scripts/bench_llm_agent.py --look "how many fingers am I holding up?"
    venv/bin/python scripts/bench_llm_agent.py --look ... --hardware-camera
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from app.ai.agent import AIAgent, RobotStateView  # noqa: E402
from app.ai.bridge import RuntimeVisionAnalyzer  # noqa: E402
from app.ai.conversation import ConversationLog  # noqa: E402
from app.ai.ollama_client import OllamaClient  # noqa: E402
from app.config.loader import load_robot_config, resolve_state_dir  # noqa: E402

QUESTIONS = (
    "What is my battery voltage right now?",
    "Is there anything in front of me?",
    "What should I be careful about on this robot?",
)

ROBOT_UNIT = "shresth-robot"


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offline", action="store_true",
                        help="force the degraded path (no Ollama contact)")
    parser.add_argument("--question", action="append", default=None,
                        help="ask a specific question (repeatable)")
    parser.add_argument("--look", action="append", default=None, metavar="QUESTION",
                        help="answer QUESTION from one camera frame through the "
                             "vision model and time it (repeatable). Runs instead "
                             "of the text questions, and uses a simulated frame "
                             "unless --hardware-camera is given.")
    parser.add_argument("--hardware-camera", action="store_true",
                        help="with --look, open the real capture backend. Refuses "
                             "while the live robot service is active, because two "
                             "processes on one libcamera device wedged this bench "
                             "on 2026-10-12.")
    parser.add_argument("--vision-format", choices=("config", "plain", "json"),
                        default="config",
                        help="with --look, which prompt format to ask in. The "
                             "default follows llm.vision_structured_output so the "
                             "bench measures the same thing the deployed robot "
                             "does. Forcing 'json' on a small model is not a "
                             "measurement: moondream cost 232.1 s on the Pi "
                             "2026-10-13 and returned no answer text at all, "
                             "while the plain form answered the same frame in "
                             "39-55 s.")
    return parser.parse_args()


def _mem_available_mb() -> int:
    try:
        with open("/proc/meminfo", encoding="ascii") as handle:
            for line in handle:
                if line.startswith("MemAvailable"):
                    return int(line.split()[1]) // 1024
    except OSError:
        pass
    return -1


class _MemWatch(threading.Thread):
    """Low MemAvailable during a model turn - the number that decides
    whether a second question in a row gets refused by the worker floor."""

    def __init__(self) -> None:
        super().__init__(daemon=True)
        self.low = _mem_available_mb()
        self._stop = threading.Event()

    def run(self) -> None:
        while not self._stop.is_set():
            self.low = min(self.low, _mem_available_mb())
            self._stop.wait(0.2)

    def stop(self) -> int:
        self._stop.set()
        return self.low


def _bench_camera(config, args):
    """(camera controller, label). Simulated unless the operator opts in."""
    from app.controllers.simulated import SimCameraController
    from app.hardware.simulation import MockCamera

    if not args.hardware_camera:
        cam = SimCameraController(MockCamera(config.vision.width,
                                             config.vision.height))
        return cam, "simulated MockCamera (no device opened)"

    active = ""
    if shutil.which("systemctl"):
        try:
            active = subprocess.run(["systemctl", "is-active", ROBOT_UNIT],
                                    capture_output=True, text=True,
                                    timeout=10).stdout.strip()
        except Exception:  # noqa: BLE001 - a bench must not die on a probe
            active = "unknown"
    if active == "active":
        raise SystemExit(
            f"refusing to open the cameras: {ROBOT_UNIT} is holding them.\n"
            f"  sudo systemctl stop {ROBOT_UNIT}\n"
            f"  <run this bench>\n"
            f"  sudo systemctl start {ROBOT_UNIT}")

    from app.controllers.real import RealCameraController
    from app.hardware.real.backends import RealCamera

    backend = RealCamera(config.vision, mode=config.mode)
    return RealCameraController(backend), f"RealCamera (mode={config.mode})"


def _run_looks(args, config, llm) -> int:
    camera, label = _bench_camera(config, args)
    structured = (llm.vision_structured_output if args.vision_format == "config"
                  else args.vision_format == "json")
    analyzer = RuntimeVisionAnalyzer(
        client=OllamaClient(llm.base_url, timeout_s=llm.request_timeout_s),
        camera=camera,
        model=llm.vision_model or llm.model,
        timeout_s=llm.vision_timeout_s,
        max_side=llm.vision_max_side,
        num_ctx=llm.num_ctx,
        structured_output=structured,
    )
    print(f"\n{'=' * 70}")
    print(f"LOOK BENCH   model={llm.vision_model or llm.model} "
          f"max_tokens={llm.vision_max_tokens} ctx={llm.num_ctx} "
          f"max_side={llm.vision_max_side} "
          f"format={'json' if structured else 'plain sentence'} "
          f"(from --vision-format={args.vision_format})")
    print(f"camera       : {label}")
    print(f"mem_before_mb: {_mem_available_mb()}")
    failures = 0
    try:
        for question in args.look:
            watch = _MemWatch()
            watch.start()
            started = time.monotonic()
            try:
                result = analyzer.describe(question,
                                           max_tokens=llm.vision_max_tokens)
            except Exception as exc:  # noqa: BLE001 - the reason IS the result
                elapsed = time.monotonic() - started
                failures += 1
                print(f"\nQ: {question}\nLOOK FAILED [{elapsed:.1f}s]: "
                      f"{type(exc).__name__}: {exc}")
                continue
            elapsed = time.monotonic() - started
            tries = result.get("attempts")
            print(f"\nQ: {question}")
            print(f"A [{elapsed:.1f}s eye={result.get('camera')} "
                  f"simulated={result.get('simulated')}"
                  f"{' tries=' + str(tries) if tries else ''} "
                  f"low_mem={watch.stop()} MB]: {result.get('answer')}")
            print(f"   people_visible={result.get('people_visible')} "
                  f"obstacles={result.get('obstacles')!r}")
            if result.get("note"):
                print(f"   note: {result['note']}")
    finally:
        camera.close()
    print(f"\n{'=' * 70}")
    print("MOTOR FRAMES SENT: 0 (bench has no motor path)")
    print(f"mem_after_mb : {_mem_available_mb()}")
    return 1 if failures else 0


def main() -> int:
    args = _parse_args()
    config = load_robot_config()
    llm = config.llm

    print("=" * 70)
    print("LLM AGENT BENCH - advisory only, NO motor path")
    print("=" * 70)
    print(f"configured : enabled={llm.enabled} model={llm.model}")
    print(f"endpoint   : {llm.base_url}")
    print(f"vision     : {llm.vision_enabled}")
    print(f"fallback   : {llm.fallback}")
    if args.offline:
        print("MODE       : --offline (forcing degraded path)")

    if args.look:
        if args.offline:
            raise SystemExit("--look needs Ollama; drop --offline")
        return _run_looks(args, config, llm)

    # Real-looking state for the prompt. Values are clearly labelled as bench
    # input, NOT hardware truth: this bench does not open the UART.
    def state_provider() -> RobotStateView:
        return RobotStateView(
            lifecycle_state="ready",
            mode=config.mode,
            gate_state="armed",
            estop_latched=False,
            battery_volts=7.51,
            battery_ok=True,
            clearances_cm={
                "front_left": None,
                "front_center": 149.0,
                "front_right": 201.0,
                "rear": 191.0,
            },
            camera={"enabled": False, "simulated": False},
        )

    requests: list[tuple[str, dict]] = []

    def mission_spy(action: str, args_: dict) -> dict:
        requests.append((action, args_))
        return {"ok": False, "reason": "bench: mission NOT executed (no motor path)"}

    log = ConversationLog(resolve_state_dir() / "logs" / "llm_bench.jsonl")

    agent = AIAgent(
        config=llm.model_copy(
            update={
                "enabled": not args.offline,
                "base_url": "http://127.0.0.1:1" if args.offline else llm.base_url,
            }
        ),
        state_provider=state_provider,
        mission_requester=mission_spy,
        log=log,
    )

    print(f"\nreachability: {agent.probe()}")
    print(f"agent status: {agent.status()}")
    if not agent.available and not args.offline:
        print("\nOllama unreachable. Try:")
        print("  systemctl status ollama")
        print("  ollama list          # is the model pulled?")
        print(f"  ollama pull {llm.model}")

    questions = tuple(args.question) if args.question else QUESTIONS
    print(f"\n{'=' * 70}")
    for q in questions:
        t0 = time.monotonic()
        reply = agent.ask(q)
        elapsed = time.monotonic() - t0
        flag = "DEGRADED" if reply.degraded else "OK"
        print(f"\nQ: {q}")
        print(f"A [{flag} {elapsed:.1f}s]: {reply.text}")
        if reply.reason:
            print(f"   reason: {reply.reason}")
        for res in reply.tool_results:
            state = "ok" if res.ok else ("unavailable" if res.unavailable else "failed")
            print(f"   tool {res.tool}: {state} {res.error or res.data}")

    print(f"\n{'=' * 70}")
    print("MOTOR FRAMES SENT: 0 (bench has no motor path)")
    print(f"mission requests recorded: {len(requests)} (none executed)")
    for action, payload in requests:
        print(f"  - {action}: {payload}")
    print(f"conversation log: {log.path} ({log.size_bytes()} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
