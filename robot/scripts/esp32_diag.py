"""ESP32 diagnostic CLI (Pi-side). Safe, read-only by default.

Talks to the ESP32 over the serial UART (hardware) or the in-process simulator
(--sim). This script NEVER issues motion commands: motors are exercised through
the normal stack (factory + safety gate), never this tool.

Examples (from robot/):
    python scripts/esp32_diag.py --sim all
    python scripts/esp32_diag.py --port /dev/ttyUSB0 all
    python scripts/esp32_diag.py --port /dev/ttyUSB0 diag STATS
    python scripts/esp32_diag.py --port /dev/ttyUSB0 estop   # explicit safety op
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from app.communication.link import (  # noqa: E402
    Esp32LinkClient,
    LinkError,
    SerialLink,
    SimulatedEsp32,
)
from app.communication.protocol import DiagCommand, StatusFlags  # noqa: E402
from app.config.loader import load_hardware_config  # noqa: E402

ACTIONS = ("all", "ping", "status", "battery", "sonar", "diag", "estop", "reset")


def _parse_args() -> argparse.Namespace:
    hw = load_hardware_config()
    c = hw.controller
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", default=c.uart_port,
                        help="serial port (default from hardware.yaml)")
    parser.add_argument("--baud", type=int, default=c.baudrate, help="baud rate")
    parser.add_argument("--timeout", type=float, default=0.5, help="reply timeout (s)")
    parser.add_argument("--retries", type=int, default=1, help="retries on link error")
    parser.add_argument("--sim", action="store_true",
                        help="use the simulator instead of real serial")
    parser.add_argument("action", choices=ACTIONS, help="what to run")
    parser.add_argument("diag_command", nargs="?", choices=[d.name for d in DiagCommand],
                        help="DIAG subcommand")
    return parser.parse_args()


def _flag_names(flags: int) -> list[str]:
    names: list[str] = []
    for flag in StatusFlags:
        if flags & flag.value:
            names.append(flag.name)
    return names or ["NONE"]


def _run(args: argparse.Namespace) -> int:
    simulated = args.sim
    print(f"target: {'SIMULATED (no hardware)' if simulated else f'{args.port} @ {args.baud}'}")

    link: SerialLink | SimulatedEsp32
    if simulated:
        link = SimulatedEsp32(battery_mv=7_300)
    else:
        link = SerialLink(args.port, args.baud, rx_timeout_s=args.timeout)

    client = Esp32LinkClient(link, default_timeout_s=args.timeout, retries=args.retries)
    try:
        client.open()
    except LinkError as exc:
        print(f"ERROR: {exc}")
        return 2

    try:
        do_all = args.action == "all"
        if do_all or args.action == "ping":
            print(f"ping: {'ok' if client.ping() else 'FAILED'}")

        if do_all or args.action == "status":
            flags, uptime_ms = client.read_status()
            print(f"status: flags={flags:#04x} ({', '.join(_flag_names(flags))}) "
                  f"uptime_ms={uptime_ms}")

        if do_all or args.action == "battery":
            print(f"battery: {client.read_battery_mv()} mV")

        if do_all or args.action == "sonar":
            print(f"sonar: {client.read_sonar()}")

        if args.action == "diag":
            command = DiagCommand[args.diag_command or "INFO"]
            sub, text = client.diagnostic(command)
            print(f"diag[{command.name}]: (sub={sub}) {text}")

        if do_all:
            for command in DiagCommand:
                sub, text = client.diagnostic(command)
                print(f"diag[{command.name}]: (sub={sub}) {text}")

        if args.action == "estop":
            client.request_estop()
            print("estop: latched on ESP32")
        if args.action == "reset":
            client.reset()
            print("reset: sent (latched faults cleared)")
        return 0
    except LinkError as exc:
        print(f"ERROR: {exc}")
        return 1
    finally:
        try:
            client.close()
        except LinkError:
            pass


def main() -> int:
    return _run(_parse_args())


if __name__ == "__main__":
    raise SystemExit(main())
