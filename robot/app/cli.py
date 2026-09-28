"""PieBot command line interface.

Every subcommand is inherently safe to run on the dev host EXCEPT those
gated behind `--mode hardware-test`, which the factory refuses on non-Linux.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from app.version import __version__


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="piebot", description="PieBot robot CLI")
    parser.add_argument(
        "--mode", choices=["dev", "simulation", "hardware-test"], help="override mode"
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("env", help="print environment and mode resolution")
    sub.add_parser("diagnose", help="run local environment diagnostics")
    sub.add_parser("demo", help="safe simulated drive demo (motors stay simulated)")
    sub.add_parser("ollama-smoke", help="probe a local Ollama instance")
    sub.add_parser("hardware-test", help="hardware-test placeholder (requires the Pi + ESP32)")
    return parser


def cmd_env(args: argparse.Namespace) -> int:
    from app.core.lifecycle import RobotApplication
    from app.core.modes import RobotMode

    app = RobotApplication(mode=RobotMode(args.mode) if args.mode else None)
    app.start()
    h = app.hardware
    print(f"robot_name : {app.config.robot_name}")
    print(f"mode       : {app.mode.value}")
    print(f"platform   : {app.config.platform}")
    print(f"hardware   : {h}")
    print(f"simulated  : {h.simulated}")
    app.stop()
    return 0


def cmd_diagnose(args: argparse.Namespace) -> int:  # noqa: ARG001
    import platform
    import sys

    from app.core.modes import resolve_mode
    from app.diagnostics.health import collect_health

    mode = resolve_mode()
    snapshot = collect_health(mode.value, simulated=["* (all backends)"], real=[])
    print(f"python : {sys.version.split()[0]} @ {platform.machine()}")
    print(f"host   : {platform.node()} on {platform.system()}")
    print(f"mode   : {mode.value}")
    print("ollama :", _probe_ollama())
    for warning in snapshot.warnings:
        print(f"warn   : {warning}")
    return 0


def _probe_ollama() -> str:
    try:
        from app.ai.ollama_client import OllamaClient

        client = OllamaClient(timeout_s=5)
        version = client.ping()
        if not version:
            return "not reachable"
        models = client.list_models()
        return f"reachable ({version}), models: {', '.join(models) or 'none'}"
    except Exception:  # noqa: BLE001
        return "not reachable"


def cmd_demo(args: argparse.Namespace) -> int:
    from app.communication.link import Esp32LinkClient, SimulatedEsp32
    from app.config.loader import load_robot_config
    from app.safety import DeterministicMotionController, SafetyContext, SafetyGate
    from app.safety.service import MotorService

    config = load_robot_config()
    sim = SimulatedEsp32(battery_mv=7_800)
    sim.open()
    link = Esp32LinkClient(sim, retries=1)
    link.open()

    gate = SafetyGate(config)
    gate.arm()
    motor = MotorService(
        DeterministicMotionController(config.motion, config.calibration), gate, link
    )

    print(f"PieBot simulated drive demo ({config.mode})")
    scenario = [
        ("forward", {"linear_mps": 0.4}, 34.0),
        ("estop-close-obstacle", {"linear_mps": 0.4}, 12.0),
        ("rear", {"linear_mps": -0.3}, 120.0),
    ]
    from app.safety.models import LinearAngular

    for step, vel, front_cm in scenario:
        ctx = SafetyContext(
            battery_ok=True, heartbeat_ok=True, front_clearance_cm=front_cm, rear_clearance_cm=300.0
        )
        if step == "estop-close-obstacle":
            motor.emergency_stop("demo", "simulated obstacle breach")
            print(f"  {step}: E-STOP latched, gate state={gate.state.value}")
            break
        decision = motor.request(LinearAngular(**vel), ctx, dt=0.1)
        print(
            f"  {step}: approved={decision.approved} reason={decision.reason} "
            f"last={sim.last_motor}"
        )

    print(f"gate state : {gate.state.value}")
    print(f"motor log  : {sim.motor_log}")
    print(f"battery    : {link.read_battery_mv()} mV (simulated)")
    print("Demo complete. All values SIMULATED.")
    link.close()
    sim.close()
    return 0


def cmd_ollama_smoke(args: argparse.Namespace) -> int:  # noqa: ARG001
    version = _probe_ollama()
    print(version)
    return 0 if "reachable" in version else 1


def cmd_hardware_test(args: argparse.Namespace) -> int:
    from app.core.modes import resolve_mode

    mode = resolve_mode(args.mode)
    if not mode.is_hardware:
        print("hardware-test requires --mode hardware-test (and the Pi + ESP32)")
        return 2
    print("hardware-test suite not yet implemented; see docs/ROADMAP.md")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    handlers = {
        "env": cmd_env,
        "diagnose": cmd_diagnose,
        "demo": cmd_demo,
        "ollama-smoke": cmd_ollama_smoke,
        "hardware-test": cmd_hardware_test,
    }
    return handlers[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
