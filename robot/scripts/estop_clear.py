"""Clear a latched e-stop from a terminal, through the running robot process.

The ESP32 holds its latch across a Pi reboot, and a second process cannot open
/dev/ttyACM0 to tell it otherwise - the runtime owns the port. So the request
goes over the same AF_UNIX control socket the touchscreen uses, and the runtime
decides. It will refuse while the firmware reports a live sonar, motor or
obstacle fault, and this script prints that refusal rather than hiding it.

    python3 scripts/estop_clear.py            # ask, then show the truth
    python3 scripts/estop_clear.py --status   # only read the current state
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.ui.status import StatusClient, resolve_socket_path  # noqa: E402

DEFAULT_SOCKET = "/run/user/1000/shresth-status.sock"


def _show(snapshot: dict) -> None:
    print(f"robot_state : {snapshot.get('robot_state')}")
    print(f"gate_state  : {snapshot.get('gate_state')}")
    metrics = snapshot.get("metrics") or {}
    print(f"esp32 flags : {metrics.get('esp32_flag_names')}")
    safety = (snapshot.get("components") or {}).get("Safety") or {}
    print(f"Safety      : {safety.get('status')} - {safety.get('detail')}")
    sensors = (snapshot.get("components") or {}).get("Sensors") or {}
    print(f"Sensors     : {sensors.get('status')} - {sensors.get('detail')}")


def _latest(client: StatusClient, timeout_s: float) -> dict | None:
    deadline = time.monotonic() + timeout_s
    newest: dict | None = None
    while time.monotonic() < deadline:
        snapshot = client.poll()
        if snapshot is not None:
            newest = snapshot
        elif newest is not None:
            break
        time.sleep(0.05)
    return newest


def _reply(snapshot: dict | None) -> str:
    """The runtime's own verdict on the last UI command, verbatim."""
    return str(((snapshot or {}).get("metrics") or {})
               .get("last_command_detail") or "")


def classify(pre_state: str | None, post: dict) -> tuple[str, int]:
    """Turn the before/after states into an honest operator message.

    Three outcomes, and only one of them is a success: a latch that actually
    cleared. Saying "cleared" when nothing was latched would train an operator
    to trust a green line that meant nothing, and a refusal that quietly timed
    out must not read as a no-op.
    """
    state = post.get("robot_state")
    if state == "estop":
        return ("STILL LATCHED. The runtime refused, or the ESP32 re-braked: "
                f"{_reply(post) or 'no reply from the runtime yet'}\n"
                "Fix what the Sensors row names, then ask again.", 1)
    if pre_state == "estop":
        return ("Latch cleared. Motion still needs the safety gate's own "
                f"checks. Runtime said: {_reply(post)}", 0)
    return ("Nothing was latched, so there was nothing to clear. "
            f"The runtime answered: {_reply(post) or pre_state}", 0)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--socket", default=DEFAULT_SOCKET)
    parser.add_argument("--status", action="store_true",
                        help="only read the current state, do not clear")
    parser.add_argument("--wait-s", type=float, default=3.0,
                        help="how long to watch for the state to change")
    args = parser.parse_args(argv)

    path = resolve_socket_path(args.socket)
    if not Path(path).exists():
        print(f"no status socket at {path}; is shresth-robot running?")
        return 2

    client = StatusClient(path, timeout_s=1.0)
    if args.status:
        snapshot = _latest(client, args.wait_s)
        if snapshot is None:
            print(f"no snapshot received: {client.last_error or 'silent'}")
            return 2
        _show(snapshot)
        return 0

    if not client.connect():
        print(f"cannot reach {path}: {client.last_error}")
        return 2

    pre = _latest(client, 1.0) or {}
    pre_state = pre.get("robot_state")
    pre_reply = _reply(pre)

    if not client.send({"cmd": "clear_estop"}):
        print(f"cannot send to {path}: {client.last_error}")
        return 2
    print(f"asked the runtime to clear the e-stop (state was: {pre_state})...")

    snapshot = pre
    deadline = time.monotonic() + args.wait_s
    while time.monotonic() < deadline:
        snapshot = _latest(client, 0.5) or snapshot
        # The runtime answers on its own tick, so wait for its verdict to move
        # rather than guessing from a fixed sleep.
        if _reply(snapshot) != pre_reply or snapshot.get("robot_state") != pre_state:
            break
        time.sleep(0.1)

    print(json.dumps({
        "robot_state": snapshot.get("robot_state"),
        "gate_state": snapshot.get("gate_state"),
        "flags": (snapshot.get("metrics") or {}).get("esp32_flag_names"),
        "runtime_reply": _reply(snapshot),
    }, indent=2))
    _show(snapshot)
    message, code = classify(pre_state, snapshot)
    print(f"\n{message}")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
