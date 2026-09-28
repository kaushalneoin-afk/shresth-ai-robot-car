"""PieBot command line interface.

Every subcommand is inherently safe to run on the dev host EXCEPT those
gated behind `--mode hardware-test`, which the factory refuses on non-Linux.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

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

    camera = sub.add_parser("camera", help="camera and vision diagnostics")
    camera.add_argument("action", choices=["test", "snapshot", "stream", "vision"],
                        help="camera test / snapshot / stream / vision diagnostics")
    camera.add_argument("--frames", type=int, default=10, help="frames for stream/vision")
    camera.add_argument("--out", default="camera_snapshot.png", help="snapshot output path")
    camera.add_argument("--exposure-us", type=int, default=0,
                        help="fixed exposure in microseconds (0 = auto)")
    camera.add_argument("--json", action="store_true", help="vision: emit final report as JSON")
    camera.add_argument("--model", default=None, help="vision: detection model (simulated|motion)")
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


def cmd_camera(args: argparse.Namespace) -> int:
    """Camera test / snapshot / stream / vision diagnostics (safe, read-only).

    Vision never touches motors. When no camera is detected every value is a
    SIMULATED frame, clearly labelled.
    """
    from app.config.loader import load_robot_config
    from app.perception.vision.camera import build_camera_backend, camera_detected
    from app.perception.vision.pipeline import build_pipeline

    config = load_robot_config()
    exposure = args.exposure_us or config.vision.exposure_us

    if args.action == "test":
        print(f"mode               : {config.mode}")
        print(f"camera.enabled     : {config.vision.enabled}")
        print(f"camera_detected    : {camera_detected()}")
        backend = build_camera_backend(config.vision)
        print(f"configured         : {config.vision.width}x{config.vision.height} "
              f"@{config.vision.fps}fps exposure={exposure}us")
        if backend.simulated:
            print("note               : SIMULATED vision frame (no camera detected)")
        ok = 0
        for idx in range(1, args.frames + 1):
            frame = backend.grab()
            if frame is None:
                print(f"[{idx}] grab: FAILED")
                continue
            ok += 1
            print(f"[{idx}] grab: ok {frame.width}x{frame.height} "
                  f"simulated={frame.simulated}")
        health_ok, cap, fail = backend.health()
        print(f"health             : ok={health_ok} captured={cap} failed={fail}")
        print(f"capture_result     : {'OK' if ok == args.frames else 'PARTIAL/FAILED'} "
              f"({ok}/{args.frames})")
        backend.close()
        return 0 if ok == args.frames else 1

    if args.action == "snapshot":
        from app.perception.vision.camera import write_png

        backend = build_camera_backend(config.vision)
        frame = backend.grab()
        if frame is None:
            print("ERROR: could not grab a frame")
            backend.close()
            return 1
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        write_png(out, frame.array)
        print(f"saved: {out.absolute()} ({frame.width}x{frame.height})")
        print("simulated: " + ("true (SIMULATED frame - no camera detected)"
                               if frame.simulated else "false (real capture)"))
        backend.close()
        return 0

    if args.action == "stream":
        backend = build_camera_backend(config.vision)
        print(f"camera stream: {config.vision.width}x{config.vision.height} "
              f"@ {config.vision.fps}fps exposure={exposure}us simulated={backend.simulated}")
        failed = 0
        for idx in range(1, args.frames + 1):
            frame = backend.grab()
            if frame is None:
                failed += 1
                print(f"[{idx}] FAILED (no frame)")
                continue
            print(f"[{idx}] ok {frame.width}x{frame.height} sim={frame.simulated}")
        backend.close()
        print(f"done: grab_failed={failed}/{args.frames}")
        return 0 if failed == 0 else 1

    if args.action == "vision":
        import json

        if args.model:
            config.vision.detection_model = args.model
        pipeline = build_pipeline(config.vision)
        pipeline.open()
        reports = []
        for idx in range(args.frames):
            frame = pipeline._grab()
            report = pipeline.process(frame)
            reports.append(report)
            print(f"[{idx+1:03d}] fps={report.health.fps if report.health else 0:5.1f} "
                  f"objects={len(report.objects)} obstacles={len(report.obstacles)} "
                  f"people={len(report.people)} tracked={len(report.tracked_objects)} "
                  f"conf={report.confidence:.2f} sim={report.simulated}")
        best = max(reports, key=lambda r: r.confidence)
        header = json.dumps(best.to_dict(), indent=2)
        print("perception_dump:")
        print(header)
        if best.simulated:
            print("NOTE: all outputs above are SIMULATED - no camera detected.")
        pipeline.close()
        return 0

    print(f"unknown camera action: {args.action}")
    return 2


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    handlers = {
        "env": cmd_env,
        "diagnose": cmd_diagnose,
        "demo": cmd_demo,
        "ollama-smoke": cmd_ollama_smoke,
        "hardware-test": cmd_hardware_test,
        "camera": cmd_camera,
    }
    return handlers[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
