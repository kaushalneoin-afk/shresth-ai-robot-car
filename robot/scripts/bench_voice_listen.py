"""Read what the running robot heard and said - the voice bench's evidence line.

`voice_bench.py` opens the microphone and speaker itself, which is useless for
the thing that actually matters on this board: the live service owns those
devices, so a second process hears nothing. This script asks the running
process instead. It reads the AF_UNIX status socket, so it can observe a spoken
turn without contending for any device, and it sends nothing at all - no
command, no motor frame, no e-stop.

    python3 scripts/bench_voice_listen.py                 # one snapshot
    python3 scripts/bench_voice_listen.py --turns 3       # watch three spoken
    python3 scripts/bench_voice_listen.py --socket /run/user/1000/shresth-status.sock

Read-only. Safe to run while the robot is in front of someone.
"""
from __future__ import annotations

import argparse
import json
import socket
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

DEFAULT_SOCKET = ""  # resolved by app.ui.status, so $XDG_RUNTIME_DIR is honoured


def read_snapshot(path: str) -> dict:
    """One NDJSON snapshot from the status socket, then hang up."""
    from app.ui.status import resolve_socket_path

    target = str(resolve_socket_path(path or None))
    client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    client.settimeout(10.0)
    try:
        client.connect(target)
        buffer = b""
        while b"\n" not in buffer:
            chunk = client.recv(65536)
            if not chunk:
                raise SystemExit(f"status socket {target} closed without a snapshot")
            buffer += chunk
    finally:
        client.close()
    return json.loads(buffer.split(b"\n")[0])


def voice_view(snapshot: dict) -> dict:
    """The fields a voice turn is judged on, and nothing else."""
    components = snapshot.get("components", {})
    return {
        "mode": snapshot.get("mode"),
        "motion_available": snapshot.get("motion_available"),
        "gate_state": snapshot.get("gate_state"),
        "face_state": snapshot.get("face_state"),
        "voice_activity": snapshot.get("voice_activity"),
        "last_heard": snapshot.get("last_heard"),
        "last_spoken": snapshot.get("last_spoken"),
        "audio": (components.get("Audio") or {}).get("detail"),
        "vision": (components.get("Vision") or {}).get("detail"),
        "cameras": (components.get("Cameras") or {}).get("detail"),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--socket", default=DEFAULT_SOCKET)
    parser.add_argument("--turns", type=int, default=1,
                        help="wait for this many NEW spoken answers before exit")
    parser.add_argument("--timeout-s", type=float, default=120.0)
    parser.add_argument("--interval-s", type=float, default=0.5)
    args = parser.parse_args()

    seen: list[str] = []
    last_spoken = str(read_snapshot(args.socket).get("last_spoken") or "")
    deadline = time.time() + args.timeout_s
    while True:
        snapshot = read_snapshot(args.socket)
        spoken = str(snapshot.get("last_spoken") or "")
        if spoken and spoken != last_spoken:
            last_spoken = spoken
            seen.append(spoken)
            print(json.dumps({**voice_view(snapshot), "turn": len(seen)}))
            if len(seen) >= max(1, args.turns):
                return 0
        elif len(seen) == 0 and args.turns == 1:
            print(json.dumps(voice_view(snapshot)))
            return 0
        if time.time() > deadline:
            print(json.dumps({"timeout_after_s": args.timeout_s,
                              "turns_seen": len(seen)}))
            return 1
        time.sleep(max(0.1, args.interval_s))


if __name__ == "__main__":
    raise SystemExit(main())
