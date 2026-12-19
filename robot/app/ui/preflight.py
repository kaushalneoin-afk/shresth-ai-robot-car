"""Pre-flight evaluation: raw facts -> honest per-subsystem verdicts.

This module is the single source of truth for what the boot screen and the
kiosk claim about the robot. It is pure: it does no I/O. Callers gather facts
(see `app.ui.status`) and this maps them to verdicts.

Two rules are absolute, because the boot screen is the operator's only view of
the machine:

1. UNKNOWN IS NEVER OK. A missing reading, a probe that never ran, or a
   subsystem with no source maps to `unknown`/`fail`, never to `ok`. This is
   the same fail-closed principle the safety gate uses for a blind sonar flank.
2. SIMULATED IS LABELLED. A value that came from a simulation backend is
   reported as `simulated`, not as a hardware pass (AGENTS.md §2).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

# Verdict vocabulary. Ordered from best to worst for the UI's overall banner.
OK = "ok"
DEGRADED = "degraded"
SIMULATED = "simulated"
DISABLED = "disabled"
UNKNOWN = "unknown"
FAIL = "fail"

# `disabled` is deliberately NOT a fault for the banner. It means "this
# subsystem is switched off or absent by design", and the rows that can produce
# it are the advisory AI row, the fast-vision row, and - in vision-only mode -
# the ESP32, Sensors and Safety rows. AGENTS.md forbids presenting a model's
# availability as hardware status, so a robot with everything real and
# `llm.enabled=false` must read "ok", not "Pre-flight: disabled". The row itself
# still says DISABLED with its reason, and vision-only mode additionally gets a
# headline that says motion is unavailable rather than a green READY.
SEVERITY = {OK: 0, DISABLED: 0, SIMULATED: 1, DEGRADED: 2, UNKNOWN: 3, FAIL: 4}

# The kiosk's startup rows, in the order the screen draws them.
COMPONENTS = ("ESP32", "Sensors", "Drive", "Cameras", "Vision", "Audio", "AI System", "Safety")

_FRONT_CHANNELS = ("front_left", "front_center", "front_right")


@dataclass
class ComponentResult:
    """One subsystem verdict with the evidence string shown to the operator."""

    name: str
    status: str = UNKNOWN
    detail: str = ""
    simulated: bool = False
    # Extra machine-readable evidence (distances, mV, uptime, versions...).
    evidence: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.status == OK

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class PreflightFacts:
    """Everything the evaluators know, as collected by the status board.

    `None` means "not measured" everywhere. A `False` means "measured, failed".
    """

    mode: str = "dev"
    simulated_backends: bool = True
    state_writable: bool = True

    # ESP32 link
    esp32_ping_ok: bool | None = None
    esp32_heartbeat_ok: bool | None = None
    esp32_flags: int | None = None
    esp32_flag_names: list[str] = field(default_factory=list)
    esp32_uptime_ms: int | None = None
    esp32_port: str = ""

    # Sonar (None per channel = unknown / dead)
    sonar: dict[str, float | None] = field(default_factory=dict)
    sonar_error: str = ""

    # Battery
    battery_mv: int | None = None
    battery_health: str = ""
    battery_protection_enabled: bool = True
    battery_note: str = ""

    # Cameras / vision
    camera_devices: list[str] = field(default_factory=list)
    camera_frame_ok: bool | None = None
    camera_frame_source: str = ""
    camera_error: str = ""

    # Fast vision tiers (the ONNX object/person detector, not the VLM)
    detector_enabled: bool = False
    detector_configured: bool = False
    detector_loaded: bool = False
    detector_error: str = ""

    # Audio
    mic_devices: list[str] = field(default_factory=list)
    speaker_devices: list[str] = field(default_factory=list)
    mic_capture_ok: bool | None = None
    audio_error: str = ""

    # AI
    llm_enabled: bool = False
    llm_model: str = ""
    ollama_reachable: bool | None = None
    ollama_version: str = ""

    # Motion availability. False means no drive system exists in this process at
    # all (vision-only mode): the ESP32 row then reports an absent chip, not a
    # dead one, and the safety row reports a watchdog with no subject.
    motion_available: bool = True

    # Safety / runtime
    robot_state: str = ""
    gate_state: str = ""
    estop_latched: bool | None = None
    watchdog_armed: bool | None = None
    mission_running: bool = False

    # Drive / autonomy. None means the loop has not reported it yet, which is not
    # the same answer as "switched off".
    navigation_enabled: bool | None = None
    route_loaded: bool | None = None
    route_configured: bool | None = None


def _sim_or_ok(simulated: bool, detail: str) -> str:
    """A pass that came from simulation is a `simulated` pass, never a green one."""
    return SIMULATED if simulated else OK


def _esp32(f: PreflightFacts) -> ComponentResult:
    flags = f.esp32_flags
    evidence = {
        "ping_ok": f.esp32_ping_ok,
        "heartbeat_ok": f.esp32_heartbeat_ok,
        "uptime_ms": f.esp32_uptime_ms,
        "flags": flags,
        "flags_named": list(f.esp32_flag_names),
        "port": f.esp32_port,
        "absent": not f.motion_available,
    }
    if not f.motion_available:
        # Vision-only mode: the chip was never wired into this process. Calling
        # this FAIL would be a hardware verdict about a device nobody asked for;
        # calling it OK would claim a link. `disabled` with the reason is the
        # only honest third state, and motors are separately reported as off.
        return ComponentResult("ESP32", DISABLED,
                               "not connected (vision-only mode): no controller link",
                               f.simulated_backends, evidence)
    if f.esp32_ping_ok is None and f.esp32_heartbeat_ok is None:
        return ComponentResult("ESP32", UNKNOWN, "link not probed",
                               f.simulated_backends, evidence)
    if f.esp32_ping_ok is False:
        return ComponentResult("ESP32", FAIL, f"no PONG on {f.esp32_port or 'link'}",
                               f.simulated_backends, evidence)
    if f.esp32_heartbeat_ok is False:
        return ComponentResult("ESP32", FAIL, "heartbeat not acknowledged",
                               f.simulated_backends, evidence)
    up = (f"{f.esp32_uptime_ms / 1000:.1f}s up" if f.esp32_uptime_ms is not None
          else "uptime unknown")
    faulted = [n for n in f.esp32_flag_names if n != "POWERED_ON"]
    if faulted:
        return ComponentResult("ESP32", DEGRADED,
                               f"reachable, {up}, firmware holds: {', '.join(faulted)}",
                               f.simulated_backends, evidence)
    return ComponentResult("ESP32", _sim_or_ok(f.simulated_backends, ""),
                           f"reachable ({'sim ' if f.simulated_backends else 'real '}"
                           f"{up}{', ' + f.esp32_port if f.esp32_port else ''})",
                           f.simulated_backends, evidence)


def _sensors(f: PreflightFacts) -> ComponentResult:
    evidence = {"channels": dict(f.sonar), "error": f.sonar_error,
                "absent": not f.motion_available}
    if not f.motion_available:
        # The sonar heads live on the ESP32, so in vision-only mode there are no
        # distances to score. Unknown-but-possible and absent-by-design are not
        # the same message to an operator standing at the bench.
        return ComponentResult("Sensors", DISABLED,
                               "ultrasonic not connected (vision-only mode): "
                               "no distance readings exist",
                               f.simulated_backends, evidence)
    if f.sonar_error:
        return ComponentResult("Sensors", FAIL, f"scan failed: {f.sonar_error}",
                               f.simulated_backends, evidence)
    if not f.sonar:
        return ComponentResult("Sensors", UNKNOWN, "no sonar scan yet",
                               f.simulated_backends, evidence)
    missing = [c for c in _FRONT_CHANNELS if f.sonar.get(c) is None]
    rear_missing = "rear" if f.sonar.get("rear") is None else ""
    present = {k: v for k, v in f.sonar.items() if v is not None}
    readings = " ".join(f"{k}={v:.0f}cm" for k, v in sorted(present.items())) or "none"
    if not present:
        return ComponentResult("Sensors", FAIL, f"all channels dead ({readings})",
                               f.simulated_backends, evidence)
    if missing or rear_missing:
        blind = ", ".join(missing + ([rear_missing] if rear_missing else []))
        # A blind flank is not a pass: the ESP32 withholds motors for it and the
        # gate must refuse forward, so the screen must say so.
        return ComponentResult("Sensors", DEGRADED,
                               f"blind: {blind} ({readings})",
                               f.simulated_backends, evidence)
    return ComponentResult("Sensors", _sim_or_ok(f.simulated_backends, ""),
                           f"{'sim ' if f.simulated_backends else 'real '}{readings}",
                           f.simulated_backends, evidence)


def _cameras(f: PreflightFacts) -> ComponentResult:
    evidence = {"devices": list(f.camera_devices), "frame_ok": f.camera_frame_ok,
                "source": f.camera_frame_source, "error": f.camera_error}
    if f.camera_error:
        return ComponentResult("Cameras", FAIL, f.camera_error, f.simulated_backends, evidence)
    # The frame says where it came from, and that is checked before anything
    # else: a backend that produces synthetic pixels while the wired sensor is
    # dead must not light this row green just because the mode says hardware.
    if f.camera_frame_source == "simulated":
        detail = ("simulated backend, no pixels captured"
                  if not f.camera_frame_ok else "simulated frame, no real capture")
        return ComponentResult("Cameras", SIMULATED, detail, True, evidence)
    if f.camera_frame_ok:
        suffix = f" from {', '.join(f.camera_devices)}" if f.camera_devices else ""
        if f.camera_frame_source == "real":
            return ComponentResult("Cameras", OK, f"real live frame{suffix}",
                                   f.simulated_backends, evidence)
        return ComponentResult("Cameras", UNKNOWN,
                               f"frame received but its source is unverified{suffix}",
                               f.simulated_backends, evidence)
    if not f.camera_devices:
        return ComponentResult("Cameras", FAIL, "no camera device and no camera backend",
                               f.simulated_backends, evidence)
    if f.camera_frame_ok is None:
        devices = ", ".join(f.camera_devices)
        return ComponentResult("Cameras", UNKNOWN,
                               f"device present ({devices}), frame not verified",
                               f.simulated_backends, evidence)
    return ComponentResult("Cameras", FAIL,
                           f"no frame from {', '.join(f.camera_devices)}",
                           f.simulated_backends, evidence)


def _device_label(names: list[str]) -> str:
    """Short, screen-safe label. Full lists stay in `evidence`."""
    if not names:
        return "-"
    first = names[0]
    return first if len(names) == 1 else f"{first} +{len(names) - 1}"


def _vision(f: PreflightFacts) -> ComponentResult:
    """The fast vision tiers - a tool availability verdict, never a hardware one.

    AGENTS.md forbids presenting a model's availability as hardware status, so
    this row is `disabled` (severity-neutral) when no detector is configured: an
    operator with a working camera and no ONNX model has a robot that still
    answers visual questions, just through the slow vision model instead.
    """
    evidence = {"enabled": f.detector_enabled, "configured": f.detector_configured,
                "loaded": f.detector_loaded, "error": f.detector_error}
    if f.detector_error:
        return ComponentResult("Vision", FAIL, f"detector failed to load: {f.detector_error}",
                               f.simulated_backends, evidence)
    if not f.detector_enabled:
        return ComponentResult("Vision", DISABLED,
                               "fast tiers off: visual questions use the vision model",
                               f.simulated_backends, evidence)
    if not f.detector_configured:
        return ComponentResult("Vision", DISABLED,
                               "no detector model configured: object and person "
                               "questions fall back to the vision model",
                               f.simulated_backends, evidence)
    if not f.detector_loaded:
        return ComponentResult("Vision", UNKNOWN, "detector configured, not loaded yet",
                               f.simulated_backends, evidence)
    return ComponentResult("Vision", _sim_or_ok(f.simulated_backends, ""),
                           f"{'sim ' if f.simulated_backends else 'real '}ONNX detector loaded",
                           f.simulated_backends, evidence)


def _audio(f: PreflightFacts) -> ComponentResult:
    evidence = {"mic_devices": list(f.mic_devices), "speaker_devices": list(f.speaker_devices),
                "capture_ok": f.mic_capture_ok, "error": f.audio_error}
    if f.audio_error:
        return ComponentResult("Audio", FAIL, f.audio_error, f.simulated_backends, evidence)
    if not f.mic_devices and not f.speaker_devices:
        return ComponentResult("Audio", FAIL, "no ALSA capture or playback device",
                               f.simulated_backends, evidence)
    label = f"mic {_device_label(f.mic_devices)} / out {_device_label(f.speaker_devices)}"
    if not f.speaker_devices:
        return ComponentResult("Audio", DEGRADED, f"{label}: cannot speak",
                               f.simulated_backends, evidence)
    if not f.mic_devices:
        return ComponentResult("Audio", DEGRADED, f"{label}: cannot hear",
                               f.simulated_backends, evidence)
    if f.mic_capture_ok is False:
        return ComponentResult("Audio", FAIL, f"{label}: capture produced no audio",
                               f.simulated_backends, evidence)
    if f.mic_capture_ok is None:
        return ComponentResult("Audio", UNKNOWN, f"{label}: capture not verified",
                               f.simulated_backends, evidence)
    return ComponentResult("Audio", _sim_or_ok(f.simulated_backends, ""),
                           f"{label}, capture verified", f.simulated_backends, evidence)


def _ai(f: PreflightFacts) -> ComponentResult:
    evidence = {"llm_enabled": f.llm_enabled, "model": f.llm_model,
                "ollama_reachable": f.ollama_reachable, "version": f.ollama_version}
    if not f.llm_enabled:
        return ComponentResult("AI System", DISABLED,
                               "llm.enabled=false; deterministic paths only",
                               f.simulated_backends, evidence)
    if f.ollama_reachable is None:
        return ComponentResult("AI System", UNKNOWN, "Ollama not probed",
                               f.simulated_backends, evidence)
    if not f.ollama_reachable:
        return ComponentResult("AI System", FAIL, "Ollama unreachable (AI degraded; "
                               "hardware unaffected)", f.simulated_backends, evidence)
    return ComponentResult("AI System", OK,
                           f"Ollama {f.ollama_version or '?'} / model {f.llm_model or '?'}",
                           False, evidence)


def _drive(f: PreflightFacts) -> ComponentResult:
    """Whether this robot can drive itself, and what is stopping it.

    A patrol that refuses to arm leaves the wheels still and puts the reason only
    in the log. This row reads the operator's own two switches back to them -
    `navigation.enabled` and whether the loaded route is one the runtime is
    allowed to drive - so "why won't it patrol" has a screen answer.
    """
    evidence = {"navigation_enabled": f.navigation_enabled,
                "route_loaded": f.route_loaded,
                "route_configured": f.route_configured,
                "mission_running": f.mission_running,
                "motion_available": f.motion_available}
    if not f.motion_available:
        return ComponentResult("Drive", DISABLED,
                               "no drive system in this process (vision-only)",
                               f.simulated_backends, evidence)
    if f.navigation_enabled is None or f.route_loaded is None:
        return ComponentResult("Drive", UNKNOWN, "drive state not reported yet",
                               f.simulated_backends, evidence)
    if f.route_loaded:
        if f.route_configured:
            running = ", mission running" if f.mission_running else ""
            return ComponentResult("Drive", OK, f"patrol route armed{running}",
                                   f.simulated_backends, evidence)
        # A route the planner built from its own placeholder coordinates. The
        # runtime refuses to step it and unarms it on the next tick, so a route
        # that is still loaded is a real anomaly rather than a config state.
        return ComponentResult("Drive", DEGRADED,
                               "placeholder route loaded; it will not be driven",
                               f.simulated_backends, evidence)
    if not f.navigation_enabled:
        return ComponentResult("Drive", DISABLED,
                               "autonomy off; spoken moves still drive",
                               f.simulated_backends, evidence)
    return ComponentResult("Drive", DISABLED,
                           "autonomy on, patrol_route empty; patrol will not arm",
                           f.simulated_backends, evidence)


def _safety(f: PreflightFacts) -> ComponentResult:
    evidence = {"robot_state": f.robot_state, "gate_state": f.gate_state,
                "estop_latched": f.estop_latched, "watchdog_armed": f.watchdog_armed,
                "battery_protection_enabled": f.battery_protection_enabled,
                "sonar_fault": "SONAR_FAULT" in f.esp32_flag_names,
                "motion_available": f.motion_available}
    if f.estop_latched:
        return ComponentResult("Safety", FAIL, f"e-stop latched (state={f.robot_state})",
                               f.simulated_backends, evidence)
    if not f.state_writable:
        # Applies to every mode: a robot that cannot persist its state is broken
        # whether or not it can currently move.
        return ComponentResult("Safety", FAIL, "state store not writable",
                               f.simulated_backends, evidence)
    if not f.motion_available:
        # Nothing to protect: there is no duty path in this process, so the
        # heartbeat watchdog has no subject and the gate has no wire. The row
        # says so instead of failing an unarmed watchdog that was never armed.
        return ComponentResult("Safety", DISABLED,
                               f"motion disabled (vision-only): no drive system "
                               f"exists, so the watchdog has nothing to watch "
                               f"(state={f.robot_state or 'unknown'})",
                               f.simulated_backends, evidence)
    if f.watchdog_armed is False:
        return ComponentResult("Safety", FAIL, "heartbeat watchdog is not armed",
                               f.simulated_backends, evidence)
    problems: list[str] = []
    if "SONAR_FAULT" in f.esp32_flag_names:
        problems.append("ESP32 sonar fault: motors held")
    if "OBSTACLE_STOP" in f.esp32_flag_names:
        problems.append("ESP32 obstacle stop active")
    if f.gate_state and f.gate_state.upper() not in ("ARMED",):
        problems.append(f"gate={f.gate_state}")
    if not f.battery_protection_enabled:
        problems.append("battery protection BYPASSED")
    note = f"watchdog armed, gate={f.gate_state or 'unknown'}"
    if problems:
        return ComponentResult("Safety", DEGRADED, f"{note}; {'; '.join(problems)}",
                               f.simulated_backends, evidence)
    if f.watchdog_armed is None or not f.gate_state:
        return ComponentResult("Safety", UNKNOWN, "safety state not reported",
                               f.simulated_backends, evidence)
    return ComponentResult("Safety", _sim_or_ok(f.simulated_backends, ""), note,
                           f.simulated_backends, evidence)


_EVALUATORS = {
    "ESP32": _esp32,
    "Sensors": _sensors,
    "Drive": _drive,
    "Cameras": _cameras,
    "Vision": _vision,
    "Audio": _audio,
    "AI System": _ai,
    "Safety": _safety,
}


def evaluate(facts: PreflightFacts) -> dict[str, ComponentResult]:
    """Evaluate every boot-screen component from collected facts."""
    return {name: _EVALUATORS[name](facts) for name in COMPONENTS}


def worst_status(results: dict[str, ComponentResult]) -> str:
    """The overall banner: the most severe verdict wins."""
    if not results:
        return UNKNOWN
    return max((r.status for r in results.values()),
               key=lambda s: SEVERITY.get(s, SEVERITY[UNKNOWN]))


def describe_flag_names(flags: int | None) -> list[str]:
    """Decode ESP32 status flags into names, in declaration order."""
    if flags is None:
        return []
    from app.communication.protocol import StatusFlags

    return [f.name for f in StatusFlags
            if f is not StatusFlags.NONE and int(flags) & int(f)]


__all__ = [
    "COMPONENTS",
    "DEGRADED",
    "DISABLED",
    "FAIL",
    "OK",
    "SIMULATED",
    "UNKNOWN",
    "ComponentResult",
    "PreflightFacts",
    "describe_flag_names",
    "evaluate",
    "worst_status",
]
