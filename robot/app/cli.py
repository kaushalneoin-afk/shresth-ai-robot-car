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
        "--mode",
        choices=["dev", "simulation", "hardware-test", "vision-only", "auto"],
        help="override mode (vision-only: real camera and voice, no ESP32 or motion; "
             "auto: pick between those two from the ESP32 device node)"
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("env", help="print environment and mode resolution")
    sub.add_parser("diagnose", help="run local environment diagnostics")
    sub.add_parser("demo", help="safe simulated drive demo (motors stay simulated)")
    sub.add_parser("ollama-smoke", help="probe a local Ollama instance")
    sub.add_parser("hardware-test", help="hardware-test placeholder (requires the Pi + ESP32)")

    sim_nav = sub.add_parser(
        "sim-nav", help="simulated autonomous waypoint navigation (no real motors)"
    )
    sim_nav.add_argument("--cycles", type=int, default=300,
                        help="max decision cycles before forcing a stop")
    sim_nav.add_argument("--json", action="store_true",
                        help="emit final route summary as JSON")

    camera = sub.add_parser("camera", help="camera and vision diagnostics")
    camera.add_argument("action", choices=["test", "snapshot", "stream", "vision"],
                        help="camera test / snapshot / stream / vision diagnostics")
    camera.add_argument("--frames", type=int, default=10, help="frames for stream/vision")
    camera.add_argument("--out", default="camera_snapshot.png", help="snapshot output path")
    camera.add_argument("--exposure-us", type=int, default=0,
                        help="fixed exposure in microseconds (0 = auto)")
    camera.add_argument("--json", action="store_true", help="vision: emit final report as JSON")
    camera.add_argument("--model", default=None, help="vision: detection model (simulated|motion)")
    camera.add_argument("--role", choices=["human", "ground"], default=None,
                        help="camera role to test/snapshot/stream (default: legacy single camera)")
    return parser


def cmd_env(args: argparse.Namespace) -> int:
    from app.core.lifecycle import RobotApplication

    # The raw string, not RobotMode(...): `auto` is resolved inside
    # RobotApplication.start(), which is exactly what this command is for.
    app = RobotApplication(mode=args.mode or None)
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
    sim = SimulatedEsp32(battery_mv=11_800)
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


def cmd_sim_nav(args: argparse.Namespace) -> int:
    """Simulated autonomous waypoint navigation (no real motors).

    Runs the exact MISSION -> NAVIGATION -> SAFETY -> ESP32 chain used in
    production over the simulated ESP32/gate stack. A scripted obstacle field
    exercises reverse-safety and forward driving; everything here is SIMULATED.
    """
    import json

    from app.config.loader import load_hardware_config, load_robot_config
    from app.controllers.registry import build_controllers
    from app.hardware.base import DistanceSample, UltrasonicScan
    from app.hardware.factory import build_hardware
    from app.navigation.models import Waypoint

    config = load_robot_config()
    hw_config = load_hardware_config()
    hardware = build_hardware(config, hw_config)
    registry = build_controllers(config, hw_config, hardware)
    registry.start()

    nav = registry.navigation
    nav.route([
        Waypoint(label="wp1", x_m=1.5, y_m=0.0),
        Waypoint(label="wp2", x_m=2.5, y_m=0.0),
    ])

    def scan(front_cm: float, rear_cm: float = 300.0) -> UltrasonicScan:
        samples = {
            "front_left": DistanceSample("front_left", -45.0, 300.0, True),
            "front_center": DistanceSample("front_center", 0.0, front_cm, True),
            "front_right": DistanceSample("front_right", 45.0, 300.0, True),
            "rear": DistanceSample("rear", 180.0, rear_cm, True),
        }
        return UltrasonicScan(samples=samples, simulated=True)

    counts: dict[str, int] = {}
    last_state, last_reason = "", ""
    for cycle in range(args.cycles):
        # Scripted world: obstacle straight ahead for the first 40 cycles
        # (exercises reverse-safety), then clear to let the route complete.
        front = 12.0 if cycle < 40 else 300.0
        result = nav.tick(scan(front), dt=0.15)
        counts[result.state.value] = counts.get(result.state.value, 0) + 1
        last_state, last_reason = result.state.value, result.reason
        if result.state.value in ("route_done", "stuck", "lost"):
            break

    summary = {
        "simulated": True,
        "route": ["wp1", "wp2"],
        "final_state": last_state,
        "final_reason": last_reason,
        "state_counts": counts,
        "pose_m": {"x": nav.engine.fsm.pose.x_m, "y": nav.engine.fsm.pose.y_m},
        "gate_state": registry.motors.gate_state().value,
        "motor_log": list(getattr(registry.esp32.link, "link", None).motor_log or ())[-6:],
    }
    if args.json:
        print(json.dumps({k: v for k, v in summary.items() if k != "gate_state"},
                         indent=2, default=str))
    else:
        print("sim-nav simulated route complete: wp1 -> wp2")
        print(f"final state : {last_state} ({last_reason})")
        print(f"transitions : {counts}")
        print(f"pose (sim)  : x={nav.engine.fsm.pose.x_m:.2f} y={nav.engine.fsm.pose.y_m:.2f}")
        print("NOTE: all values above are SIMULATED (no motors moved).")
    registry.stop()
    hardware.safe_shutdown()
    return 0 if last_state == "route_done" else 1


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


def _open_role_camera(args, config):
    """Return (channel, status) for `--role`, else (None, None) for legacy."""
    if args.role is None:
        return None, None
    from app.perception.vision.multicam import build_multicam_pipeline

    pipe = build_multicam_pipeline(config.vision, mode=config.mode)
    pipe.open()
    channel = pipe.channel(args.role)
    return channel, pipe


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

    channel, pipe = _open_role_camera(args, config)

    if args.action == "test":
        print(f"mode               : {config.mode}")
        print(f"camera.enabled     : {config.vision.enabled}")
        print(f"camera_detected    : {camera_detected()}")
        if channel is not None:
            status = channel.status()
            print(f"role               : {args.role}")
            print(f"role_state         : {status['state']}")
            print(f"role_simulated     : {status['simulated']}")
            print(f"role_identity      : {status['camera'] or 'none'}")
            backend = None
        else:
            backend = build_camera_backend(config.vision)
            print(f"configured         : {config.vision.width}x{config.vision.height} "
                  f"@{config.vision.fps}fps exposure={exposure}us")
            if backend.simulated:
                print("note               : SIMULATED vision frame (no camera detected)")
        ok = 0
        for idx in range(1, args.frames + 1):
            frame = channel.grab() if channel is not None else backend.grab()
            if frame is None:
                print(f"[{idx}] grab: FAILED")
                continue
            ok += 1
            print(f"[{idx}] grab: ok {frame.width}x{frame.height} "
                  f"simulated={frame.simulated}")
        if channel is not None:
            status = channel.status()
            print(f"health             : state={status['state']} ok={status['ok']} "
                  f"captured={status['frames_ok']} failed={status['frames_failed']} "
                  f"fps={status['fps']}")
            pipe.close()
        else:
            health_ok, cap, fail = backend.health()
            print(f"health             : ok={health_ok} captured={cap} failed={fail}")
            backend.close()
        print(f"capture_result     : {'OK' if ok == args.frames else 'PARTIAL/FAILED'} "
              f"({ok}/{args.frames})")
        return 0 if ok == args.frames else 1

    if args.action == "snapshot":
        from app.perception.vision.camera import write_png

        if channel is not None:
            status = channel.status()
            frame = channel.grab()
            out = Path(args.out)
            if frame is not None:
                out.parent.mkdir(parents=True, exist_ok=True)
                write_png(out, frame.array)
                print(f"saved: {out.absolute()} ({frame.width}x{frame.height})")
                print("simulated: "
                      + ("true (SIMULATED frame - no camera detected)"
                         if frame.simulated else "false (real capture)"))
            print(f"role       : {args.role}")
            print(f"role_state : {status['state']}")
            pipe.close()
            return 0 if frame is not None else 1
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
        if channel is not None:
            status = channel.status()
            print(f"role stream: {args.role} state={status['state']} "
                  f"simulated={status['simulated']}")
            failed = 0
            for idx in range(1, args.frames + 1):
                frame = channel.grab()
                if frame is None:
                    failed += 1
                    print(f"[{idx}] FAILED (role {args.role} unavailable/failed)")
                    continue
                print(f"[{idx}] ok {frame.width}x{frame.height} sim={frame.simulated}")
            pipe.close()
            print(f"done: grab_failed={failed}/{args.frames}")
            return 0 if failed == 0 else 1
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
        "sim-nav": cmd_sim_nav,
    }
    return handlers[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
