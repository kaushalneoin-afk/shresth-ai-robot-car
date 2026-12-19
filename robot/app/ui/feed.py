"""Feeds the status board from a live runtime.

Two cadences, deliberately separated:

- `refresh()` runs on the runtime tick. It is the ONLY place that touches the
  ESP32 serial link, so the socket thread can never interleave frames with the
  motor/heartbeat path.
- `probe_slow()` runs on a daemon thread and only reads the host (ALSA device
  lists, /dev/video*, Ollama /api/version, `hostname -I`, a 1 s microphone
  capture). None of those can move a motor, so a slow probe can never delay the
  watchdog.

Nothing here decides what is "green": it collects facts and
`app.ui.preflight` judges them.
"""

from __future__ import annotations

import array
import json
import logging
import math
import subprocess
import threading
import time
import urllib.request
from collections.abc import Sequence
from typing import Any

from app.audio.devices import capture_devices, playback_devices
from app.communication.protocol import StatusFlags
from app.network import local_ip
from app.ui.preflight import describe_flag_names
from app.ui.status import StatusBoard, video_devices

logger = logging.getLogger("robot.ui.feed")


class StatusFeed:
    """Mirrors runtime state into a StatusBoard and evaluates pre-flight."""

    def __init__(self, runtime: Any, board: StatusBoard, ui_config: Any) -> None:
        self.runtime = runtime
        self.board = board
        self.ui = ui_config
        self._last_link_read = 0.0
        self._probe_thread: threading.Thread | None = None
        self._probe_stop = threading.Event()
        board.facts.esp32_port = esp32_port_of(runtime)
        self.sync()

    # -- main-loop side --------------------------------------------------- #

    def sync(self) -> None:
        """Copy non-serial runtime facts onto the board (cheap, every tick)."""
        board, runtime = self.board, self.runtime
        board.mode = runtime.mode.value
        board.simulated = runtime.hardware.simulated
        board.motion_available = bool(getattr(runtime.hardware, "motion_available", True))
        board.robot_state = runtime.state.state.value
        board.watchdog_armed = runtime.watchdogs.heartbeat.armed
        # The two switches that decide whether a spoken patrol moves the wheels,
        # read from the running config and the engine the runtime just armed.
        nav = runtime.registry.navigation
        board.facts.navigation_enabled = bool(runtime.config.navigation.enabled)
        board.facts.route_loaded = bool(nav.has_route())
        board.facts.route_configured = bool(nav.route_configured())
        board.facts.mode = runtime.mode.value
        board.facts.simulated_backends = runtime.hardware.simulated
        board.facts.state_writable = bool(getattr(runtime, "state_writable", True))
        board.facts.battery_protection_enabled = runtime.config.battery.protect_motion
        board.facts.llm_enabled = runtime.config.llm.enabled
        board.facts.llm_model = runtime.config.llm.model
        board.last_command_detail = str(getattr(runtime, "last_ui_action", ""))
        if runtime.startup_report is not None:
            board.startup_ok = runtime.startup_report.all_ok
            board.startup_failed = list(runtime.startup_report.failed)
            board.startup_warnings = list(runtime.startup_report.warnings)

    def on_heartbeat(self, ok: bool) -> None:
        self.board.heartbeat_ok = ok

    def refresh(self) -> None:
        """Refresh cached facts, poll the link on its own cadence, re-score."""
        board = self.board
        self.sync()
        now = time.monotonic()

        try:
            board.gate_state = self.runtime.registry.motors.gate_state().value
        except Exception:  # noqa: BLE001 - a status read must not break the loop
            logger.debug("gate state unavailable", exc_info=True)

        self._collect_health()

        if now - self._last_link_read >= self.ui.status_read_interval_s:
            self._last_link_read = now
            self._poll_link()

        board.updated_at = time.time()
        board.reevaluate()

    def _collect_health(self) -> None:
        board = self.board
        health = self.runtime.health
        report = getattr(health, "last_report", None)
        if report is not None:
            board.battery_mv = report.battery_mv
            board.battery_health = report.battery_health.value
            board.battery_note = report.warnings[0] if report.warnings else ""
        scan = getattr(health, "last_scan", None)
        if scan is None:
            board.sonar_channels = {}
            board.facts.sonar_error = getattr(health, "last_scan_error", "") or ""
        else:
            board.sonar_channels = {
                label: sample.distance_cm for label, sample in scan.samples.items()
            }
            board.facts.sonar_error = ""
        board.estop_latched = bool(
            (board.esp32_flags or 0) & int(StatusFlags.ESTOP_LATCHED)
        ) or board.robot_state in ("estop", "fault")

    def _poll_link(self) -> None:
        """Ping + telemetry register, one pair of frames every cadence.

        Skipped while the heartbeat is already failing: a dead link costs a
        full rx timeout per transaction, and stacking that on top of the
        heartbeat's own timeout would delay the watchdog that protects the
        motors. The board keeps the last known values and shows them as stale.
        """
        board = self.board
        board.facts.esp32_heartbeat_ok = board.heartbeat_ok
        if board.heartbeat_ok is False:
            board.facts.esp32_ping_ok = False
            return
        try:
            board.facts.esp32_ping_ok = bool(self.runtime.registry.esp32.ping())
        except Exception as exc:  # noqa: BLE001 - a dropped link is shown, not raised
            logger.debug("esp32 ping failed: %s", exc)
            board.facts.esp32_ping_ok = False
            return

        link = getattr(self.runtime.registry.esp32, "link", None)
        reader = getattr(link, "read_status", None)
        if reader is None:
            return
        try:
            flags, uptime_ms = reader()
        except Exception as exc:  # noqa: BLE001
            logger.debug("esp32 status read failed: %s", exc)
            board.esp32_flags = None
            board.esp32_uptime_ms = None
            board.facts.esp32_flag_names = []
            return
        board.esp32_flags = int(flags)
        board.esp32_uptime_ms = int(uptime_ms)
        board.facts.esp32_flag_names = describe_flag_names(int(flags))

    # -- slow side (never serial) ----------------------------------------- #

    def start_prober(self) -> None:
        if self._probe_thread is not None:
            return
        self._probe_stop.clear()
        self._probe_thread = threading.Thread(target=self._probe_loop,
                                              name="status-probes", daemon=True)
        self._probe_thread.start()

    def stop_prober(self) -> None:
        self._probe_stop.set()
        if self._probe_thread is not None:
            self._probe_thread.join(timeout=2.0)
            self._probe_thread = None

    def _probe_loop(self) -> None:
        while not self._probe_stop.is_set():
            try:
                self.probe_slow()
            except Exception:  # noqa: BLE001 - a broken probe must not kill the thread
                logger.exception("slow status probe failed")
            self._probe_stop.wait(self.ui.slow_probe_interval_s)

    def probe_slow(self) -> None:
        board = self.board
        mics = capture_devices()
        speakers = playback_devices()
        facts: dict[str, Any] = {
            "mic_devices": [d.name for d in mics],
            "speaker_devices": [d.name for d in speakers],
            "camera_devices": video_devices(),
            "ollama_reachable": False,
            "ollama_version": "",
        }
        facts.update(self._probe_camera())
        facts.update(self._probe_detector())
        if self.runtime.config.llm.enabled:
            version = http_version(self.runtime.config.llm.base_url)
            if version is not None:
                facts["ollama_reachable"] = True
                facts["ollama_version"] = version
        if self.ui.mic_probe_enabled and mics:
            if board.voice_activity:
                # The voice listener holds the microphone; a second arecord
                # would fail with "device busy" and read as a dead mic. Use the
                # buffer the listener actually captured instead.
                evidence = self._mic_evidence_from_listener()
                if evidence is not None:
                    facts["mic_capture_ok"] = evidence
            else:
                # ONE device, always. The Pi has two capture nodes and the second
                # one is the webcam's microphone - recording it while libcamera
                # streams the same USB device wedged the board on the bench.
                specs = [self.ui.mic_device] if self.ui.mic_device else [mics[0].spec]
                facts["mic_capture_ok"] = microphone_capture_ok(specs)
        board.apply_slow_facts(**facts)
        # `address` is a board field, not a pre-flight fact: nothing scores it.
        # It shells out to `hostname -I`, so it belongs on this thread and never
        # on the tick. An empty result is left empty - the screen shows unknown
        # rather than an address this machine was never given.
        board.set_address(local_ip())

    def _mic_evidence_from_listener(self) -> bool | None:
        """Did the voice thread's microphone really stream samples recently?

        None means the listener has nothing to report, which the screen shows as
        unknown rather than as a pass.

        The listener's own verdict comes first when it has one: with energy-
        gated capture a quiet room legitimately returns zero bytes to the
        recogniser while the device streamed the whole time, and byte counting
        alone would call that working microphone dead.
        """
        service = getattr(self.runtime, "voice_service", None)
        mic = getattr(getattr(service, "voice", None), "mic", None)
        verdict = getattr(mic, "last_capture_ok", None)
        if verdict is not None:
            return bool(verdict)
        last_bytes = getattr(mic, "last_bytes", None)
        expected = getattr(mic, "expected_bytes", 0)
        if last_bytes is None or not expected:
            return None
        return last_bytes >= expected * 0.5

    def _probe_camera(self) -> dict[str, Any]:
        """Ask the wired camera controller for one frame.

        A frame from the backend is the only proof that counts: a /dev/video*
        node can exist while the sensor is dead, and a simulated backend has no
        node at all but still owes the screen an honest answer. The frame's own
        `source` travels with the verdict, because a synthetic frame must never
        be shown as a live capture just because the mode says hardware.
        """
        camera = getattr(self.runtime.registry, "camera", None)
        vision = getattr(self.runtime.registry, "vision", None)
        if camera is None and vision is None:
            return {"camera_frame_ok": None, "camera_frame_source": "",
                    "camera_error": ("no camera controller is wired in "
                                     f"{self.runtime.mode.value} mode")}
        try:
            frame = camera.grab() if camera is not None else vision.perceive()
        except Exception as exc:  # noqa: BLE001 - a dead sensor is a fact to show
            return {"camera_frame_ok": False, "camera_frame_source": "",
                    "camera_error": f"{type(exc).__name__}: {exc}"}
        if not isinstance(frame, dict) or not frame:
            return {"camera_frame_ok": False, "camera_frame_source": "",
                    "camera_error": "camera returned no frame"}
        if frame.get("error"):
            return {"camera_frame_ok": False, "camera_frame_source": "",
                    "camera_error": str(frame["error"])}
        source = str(frame.get("source")
                     or ("simulated" if frame.get("simulated") else ""))
        if frame.get("stale"):
            # The backend already tried to refresh this frame before handing it
            # over, so an old one means the sensor stopped producing - which the
            # screen must not present as a live picture.
            return {"camera_frame_ok": False, "camera_frame_source": source,
                    "camera_error": (
                        f"last frame is {int(frame.get('newest_frame_ms') or 0)} ms old"
                        f" (limit {int(frame.get('stale_ms') or 0)} ms)")}
        roles = _role_labels(frame.get("roles"))
        if frame.get("data") is None:
            # A mock backend never claims pixels, so it is labelled simulated.
            # A real backend that returns none has failed, and the screen has
            # to tell those two apart.
            verdict = {"camera_frame_ok": None if source == "simulated" else False,
                       "camera_frame_source": source, "camera_error": ""}
            if source != "simulated":
                verdict["camera_error"] = (
                    f"{source or 'camera'} backend returned no pixels")
            verdict.update(roles)
            return verdict
        return {"camera_frame_ok": True, "camera_frame_source": source,
                "camera_error": "", **roles}

    def _probe_detector(self) -> dict[str, Any]:
        """Fast-tier detector facts, with the one-time warm-up paid on this thread.

        Three states must stay distinguishable on screen - no model configured,
        model loaded, model configured but failed to load - because only the last
        one is an install to fix. The warm-up belongs here and nowhere else:
        measured on this Pi 2026-10-16, the detector's first inference takes
        4.1-4.4 s, and an operator must not wait through it after asking.
        """
        agent = getattr(self.runtime, "agent", None)
        if agent is None:
            return {"detector_enabled": False, "detector_configured": False,
                    "detector_loaded": False, "detector_error": ""}
        facts_fn = getattr(agent, "detector_facts", None)
        if facts_fn is None:
            return {"detector_enabled": False, "detector_configured": False,
                    "detector_loaded": False,
                    "detector_error": "this build exposes no fast vision tiers"}
        try:
            status = dict(facts_fn())
            if status.get("configured") and not status.get("warmed"):
                status = dict(agent.warm_up_detector())
        except Exception as exc:  # noqa: BLE001 - an unavailable detector is a fact
            logger.debug("detector probe failed", exc_info=True)
            return {"detector_enabled": True, "detector_configured": True,
                    "detector_loaded": False,
                    "detector_error": f"{type(exc).__name__}: {exc}"}
        return {"detector_enabled": bool(status.get("enabled")),
                "detector_configured": bool(status.get("configured")),
                "detector_loaded": bool(status.get("loaded")),
                "detector_error": str(status.get("error") or "")}

    # -- UI commands ------------------------------------------------------ #

    def drain_commands(self) -> list[dict[str, Any]]:
        """UI requests queued by the socket thread, for the main loop to run."""
        return self.board.pop_commands()


def _role_labels(roles: Any) -> dict[str, Any]:
    """Per-role camera status turned into identity labels for the screen.

    The panel has to name the sensors that produced the frames. A /dev/video*
    glob lists 17 nodes on the Pi (codecs and ISP planes included) and proves
    nothing, which is exactly why the multicam layer selects by libcamera
    identity instead of by node number.
    """
    if not isinstance(roles, dict) or not roles:
        return {}
    labels: list[str] = []
    for role in sorted(roles):
        status = roles[role] or {}
        model = str((status.get("camera") or {}).get("model") or "")
        short = model.split(":")[0].strip()
        state = str(status.get("state") or "unknown")
        labels.append(f"{role}:{short or state}")
    return {"camera_devices": labels}


def esp32_port_of(runtime: Any) -> str:
    """Best-effort port label for the screen; never opens anything."""
    link = getattr(runtime.hardware, "link", None)
    port = getattr(link, "port", None) if link is not None else None
    inner = getattr(link, "link", None) if link is not None else None
    port = port or getattr(inner, "port", None)
    return str(port) if port else ""


def http_version(base_url: str, timeout_s: float = 2.0) -> str | None:
    url = base_url.rstrip("/") + "/api/version"
    try:
        with urllib.request.urlopen(url, timeout=timeout_s) as response:
            data = json.loads(response.read().decode("utf-8"))
    except Exception as exc:  # noqa: BLE001 - unreachable is a normal outcome
        logger.debug("ollama probe failed: %s", exc)
        return None
    return str(data.get("version", "")) or "unknown"


def microphone_capture_ok(specs: Sequence[str], duration_s: float = 2.0) -> bool:
    """Record a short clip from each capture device; True when one delivers audio.

    Proves the capture device is live. Room silence is not a failure: the test
    is that the device delivered a near-full buffer of samples. The device spec
    is required - the Pi's ALSA *default* is not the wired microphone, and
    recording it yields a couple of hundred bytes that look like a dead mic.
    """
    for spec in specs:
        # arecord only accepts a whole-second -d; "2.0" makes it exit 1 before
        # opening the device, which reads as a dead microphone.
        seconds = max(1, int(round(duration_s)))
        command = ["arecord", "-q", "-D", spec, "-t", "raw", "-f", "S16_LE",
                   "-r", "16000", "-c", "1", "-d", str(seconds)]
        try:
            proc = subprocess.run(command, capture_output=True,
                                  timeout=seconds + 5.0)
        except (OSError, subprocess.TimeoutExpired) as exc:
            logger.debug("microphone capture probe on %s failed: %s", spec, exc)
            continue
        payload = proc.stdout or b""
        if proc.returncode != 0 or len(payload) < 512:
            logger.debug("microphone %s returned %d bytes (rc=%s) %s", spec,
                         len(payload), proc.returncode, proc.stderr[:120])
            continue
        samples = array.array("h")
        samples.frombytes(payload[: len(payload) - len(payload) % 2])
        rms = (math.sqrt(sum(v * v for v in samples) / len(samples))
               if samples else 0.0)
        expected_bytes = int(16000 * seconds) * 2
        if len(payload) >= expected_bytes * 0.5 and rms > 0.0:
            logger.debug("microphone capture verified on %s (rms=%.1f)", spec, rms)
            return True
    return False


__all__ = ["StatusFeed", "esp32_port_of", "http_version", "microphone_capture_ok"]
