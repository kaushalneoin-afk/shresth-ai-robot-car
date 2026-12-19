#!/usr/bin/env python3
"""SHRESTH AI appliance boot screen / touchscreen kiosk entrypoint.

This script only ever *displays* what the robot process reports over the status
socket. There is deliberately no checklist simulation here: if the robot is not
answering, the screen says so instead of painting green ticks (AGENTS.md §2).

Usage
-----
  python3 scripts/shresth-start-full.py               # fullscreen kiosk
  python3 scripts/shresth-start-full.py --text        # terminal fallback
  python3 scripts/shresth-start-full.py --smoke 5     # auto-exit after 5 s
  python3 scripts/shresth-start-full.py --with-runtime  # run robot in-process (dev)
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def configure_logging() -> None:
    """Put the kiosk's own INFO lines on stdout, which is the only thing the journal reads.

    The render-budget and blink lines this screen is judged by were being produced
    and thrown away: this process never had a handler, so `logger.info` in
    app.ui.kiosk went nowhere and the Pi's frame cost could not be measured at all.
    Only the `robot` tree is turned up, so a third-party library's chatter cannot
    bury them.
    """
    handler = logging.StreamHandler(sys.stdout)
    # The same shape the robot process writes in, so one grep reads both services.
    handler.setFormatter(logging.Formatter(
        "%(asctime)s | %(levelname)-8s | %(name)s | "
        "%(processName)s:%(threadName)s | %(message)s"))
    board = logging.getLogger("robot")
    board.setLevel(logging.INFO)
    board.addHandler(handler)
    board.propagate = False


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--socket", default="", help="status socket path override")
    parser.add_argument("--text", action="store_true",
                        help="render to the terminal instead of the touchscreen")
    parser.add_argument("--smoke", type=float, default=0.0,
                        help="exit after this many seconds (0 = run until closed)")
    parser.add_argument("--width", type=int, default=1024)
    parser.add_argument("--height", type=int, default=600)
    parser.add_argument("--windowed", action="store_true", help="do not go fullscreen")
    parser.add_argument("--mode", default="", help="override ROBOT_MODE with --with-runtime")
    parser.add_argument("--with-runtime", action="store_true",
                        help="start a RobotRuntime in this process and serve status "
                             "from it (single-process dev/simulation only; never use "
                             "alongside shresth-robot.service on the same serial port)")
    parser.add_argument("--poll-interval", type=float, default=0.5)
    return parser


def resolve_path(override: str) -> str:
    if override:
        return override
    from app.ui.status import resolve_socket_path

    return str(resolve_socket_path(""))


def run_text_mode(client, args) -> int:
    started = time.monotonic()
    shown = ""
    while True:
        snapshot = client.poll()
        from app.ui.kiosk import format_snapshot

        frame = format_snapshot(snapshot)
        if frame != shown:
            shown = frame
            print(frame, flush=True)
        if args.smoke and time.monotonic() - started >= args.smoke:
            return 0
        if snapshot is not None and snapshot.get("robot_state") in ("shutdown",):
            return 0
        time.sleep(args.poll_interval)


def run_kiosk(client, args) -> int:
    from app.ui.kiosk import PygameKiosk

    kiosk = PygameKiosk(
        client,
        width=args.width,
        height=args.height,
        fullscreen=not args.windowed,
    )
    return kiosk.run(max_s=args.smoke or None)


def start_runtime(args):
    """Single-process mode: this process owns the hardware and the status board."""
    from app.main import RobotRuntime

    runtime = RobotRuntime(mode=args.mode or None)
    runtime.start()
    return runtime


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    configure_logging()
    if args.mode:
        os.environ["ROBOT_MODE"] = args.mode

    runtime = None
    if args.with_runtime:
        try:
            runtime = start_runtime(args)
        except Exception as exc:  # noqa: BLE001 - report the real reason, do not paint over it
            print(f"robot runtime failed to start: {exc}", file=sys.stderr)
            return 2

    path = resolve_path(args.socket)
    from app.ui.status import StatusClient

    client = StatusClient(path, timeout_s=args.poll_interval)
    print(f"[{DISPLAY}] status socket: {path}", flush=True)
    deadline = time.monotonic() + 8.0
    while not client.connect():
        if time.monotonic() >= deadline:
            print(f"WARNING: no robot service on {path} ({client.last_error}). "
                  "The screen will keep reporting 'waiting'; nothing here is faked.",
                  file=sys.stderr, flush=True)
            break
        time.sleep(0.5)

    try:
        return run_text_mode(client, args) if args.text else run_kiosk(client, args)
    finally:
        client.close()
        if runtime is not None:
            runtime.shutdown(reason="kiosk exit")


DISPLAY = "SHRESTH AI"

if __name__ == "__main__":
    sys.exit(main())
