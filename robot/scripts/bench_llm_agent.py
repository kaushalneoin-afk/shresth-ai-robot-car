"""Bench: local LLM agent against a REAL Ollama server. NEVER sends motor frames.

This harness has NO motor path: it constructs the agent with a mission
requester that only *records* requests, and never builds a MotorService, a
SafetyGate, or a link. So the worst case is a printed line saying a mission was
requested. Nothing can move.

It exists to answer three questions on the real Pi:
  1. Is Ollama reachable and is the model actually pulled?
  2. How long does one reply take on this hardware (is it usable at all)?
  3. Does the degraded/fallback path behave when the server is down?

Usage (from robot/, on the Pi):
    PIEBOT_UART_PORT=/dev/ttyACM0 venv/bin/python scripts/bench_llm_agent.py
    venv/bin/python scripts/bench_llm_agent.py --offline   # force the fallback
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from app.ai.agent import AIAgent, RobotStateView  # noqa: E402
from app.ai.conversation import ConversationLog  # noqa: E402
from app.config.loader import load_robot_config, resolve_state_dir  # noqa: E402

QUESTIONS = (
    "What is my battery voltage right now?",
    "Is there anything in front of me?",
    "What should I be careful about on this robot?",
)


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offline", action="store_true",
                        help="force the degraded path (no Ollama contact)")
    parser.add_argument("--question", action="append", default=None,
                        help="ask a specific question (repeatable)")
    return parser.parse_args()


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
