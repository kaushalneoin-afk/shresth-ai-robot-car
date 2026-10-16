"""Live robot status: a cached board served over a Unix socket.

Why a socket instead of letting the UI open the hardware: the ESP32 link is a
single serial port. If the kiosk process built its own runtime it would either
fail to open `/dev/ttyACM0` (the service already owns it) or steal it and leave
the watchdog-owned process blind. One process owns the hardware; the UI is a
read-only observer, plus an e-stop button whose request is *queued* for the
main loop.

Threading rules (these are the whole point of the design):
- Anything that touches the serial link runs on the runtime tick
  (`StatusBoard.refresh_fast()`), never in the socket thread.
- Non-serial probes (ALSA, /dev/video*, Ollama) run on their own thread and
  only write cached facts.
- Client commands are put on a queue and executed by the main loop.
"""

from __future__ import annotations

import json
import logging
import os
import socket
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.ui.preflight import (
    COMPONENTS,
    DEGRADED,
    FAIL,
    OK,
    SIMULATED,
    UNKNOWN,
    ComponentResult,
    PreflightFacts,
    evaluate,
    worst_status,
)

logger = logging.getLogger("robot.ui.status")

PROTOCOL_VERSION = 1


def default_socket_path() -> Path:
    runtime_dir = os.environ.get("XDG_RUNTIME_DIR", "")
    base = Path(runtime_dir) if runtime_dir else Path("/tmp")
    return base / "shresth-status.sock"


def resolve_socket_path(configured: str | None = None) -> Path:
    """Config value, then PIEBOT_STATUS_SOCKET, then the XDG default."""
    raw = configured or os.environ.get("PIEBOT_STATUS_SOCKET", "")
    return Path(raw) if raw else default_socket_path()


def listener_alive(path: Path | str, timeout_s: float = 0.25) -> bool:
    """True when something is actually accepting on this socket path.

    A leftover file from a crashed run is dead weight and must be unlinked. A
    path a live process is serving is a different thing entirely: taking it over
    silently would leave the touchscreen reading a test or a bench script
    instead of the robot.
    """
    if not hasattr(socket, "AF_UNIX"):
        return False
    try:
        probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    except OSError:
        return False
    probe.settimeout(timeout_s)
    try:
        probe.connect(str(path))
    except OSError:
        return False
    finally:
        probe.close()
    return True


@dataclass
class StatusBoard:
    """The one mutable view of the robot, read by the socket server."""

    facts: PreflightFacts = field(default_factory=PreflightFacts)
    results: dict[str, ComponentResult] = field(default_factory=dict)
    mode: str = "dev"
    simulated: bool = True
    # False in vision-only mode: no ESP32 link, so no duty path exists at all.
    # Kept separate from `simulated`, because a mock controller and an absent
    # one are different claims about the machine.
    motion_available: bool = True
    robot_state: str = ""
    gate_state: str = ""
    boot_phase: str = "booting"
    startup_ok: bool | None = None
    startup_failed: list[str] = field(default_factory=list)
    startup_warnings: list[str] = field(default_factory=list)
    mission: str = ""
    voice_activity: str = ""
    # The words, not just the state: with the 3.5 mm jack as the only audio sink
    # on this board, a reply nobody can hear is invisible unless the screen says
    # what was heard and what was answered.
    last_heard: str = ""
    last_spoken: str = ""
    last_command_detail: str = ""
    heartbeat_ok: bool | None = None
    sonar_channels: dict[str, float | None] = field(default_factory=dict)
    battery_mv: int | None = None
    battery_health: str = ""
    battery_note: str = ""
    esp32_flags: int | None = None
    esp32_uptime_ms: int | None = None
    estop_latched: bool | None = None
    watchdog_armed: bool | None = None
    updated_at: float = 0.0
    pid: int = field(default_factory=os.getpid)
    commands: list[dict[str, Any]] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    # -- writers ---------------------------------------------------------- #

    def push_command(self, command: dict[str, Any]) -> None:
        """Queue a UI request for the main loop (never executed here)."""
        with self._lock:
            self.commands.append(dict(command))

    def pop_commands(self) -> list[dict[str, Any]]:
        with self._lock:
            pending, self.commands = list(self.commands), []
        return pending

    def reevaluate(self) -> dict[str, ComponentResult]:
        """Copy cached facts into a snapshot-safe object and re-score."""
        with self._lock:
            facts = self._facts_locked()
        self.results = evaluate(facts)
        return self.results

    def _facts_locked(self) -> PreflightFacts:
        facts = PreflightFacts(
            mode=self.mode,
            simulated_backends=self.simulated,
            state_writable=self.facts.state_writable,
            motion_available=self.motion_available,
            esp32_ping_ok=self.facts.esp32_ping_ok,
            esp32_heartbeat_ok=self.heartbeat_ok,
            esp32_flags=self.esp32_flags,
            esp32_flag_names=self.facts.esp32_flag_names,
            esp32_uptime_ms=self.esp32_uptime_ms,
            esp32_port=self.facts.esp32_port,
            sonar=dict(self.sonar_channels),
            sonar_error=self.facts.sonar_error,
            battery_mv=self.battery_mv,
            battery_health=self.battery_health,
            battery_protection_enabled=self.facts.battery_protection_enabled,
            battery_note=self.battery_note,
            camera_devices=list(self.facts.camera_devices),
            camera_frame_ok=self.facts.camera_frame_ok,
            camera_frame_source=self.facts.camera_frame_source,
            camera_error=self.facts.camera_error,
            detector_enabled=self.facts.detector_enabled,
            detector_configured=self.facts.detector_configured,
            detector_loaded=self.facts.detector_loaded,
            detector_error=self.facts.detector_error,
            mic_devices=list(self.facts.mic_devices),
            speaker_devices=list(self.facts.speaker_devices),
            mic_capture_ok=self.facts.mic_capture_ok,
            audio_error=self.facts.audio_error,
            llm_enabled=self.facts.llm_enabled,
            llm_model=self.facts.llm_model,
            ollama_reachable=self.facts.ollama_reachable,
            ollama_version=self.facts.ollama_version,
            robot_state=self.robot_state,
            gate_state=self.gate_state,
            estop_latched=self.estop_latched,
            watchdog_armed=self.watchdog_armed,
            mission_running=bool(self.mission),
        )
        return facts

    def apply_slow_facts(self, **kwargs: Any) -> None:
        """Merge non-serial probe results (camera/audio/AI) into the facts."""
        with self._lock:
            for key, value in kwargs.items():
                setattr(self.facts, key, value)

    # -- readers ---------------------------------------------------------- #

    @property
    def face_state(self) -> str:
        """Face derived from real machine state only - never a decoration."""
        if self.robot_state in ("estop", "fault"):
            return "error"
        if self.boot_phase in ("booting", "initializing"):
            return "booting"
        worst = worst_status(self.results) if self.results else UNKNOWN
        if worst in (FAIL, UNKNOWN):
            return "warning"
        if self.voice_activity == "listening":
            return "listening"
        if self.voice_activity == "speaking":
            return "speaking"
        if self.mission:
            return "thinking"
        if worst == DEGRADED:
            return "degraded"
        if worst in (OK, SIMULATED):
            return "idle"
        return "idle"

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            results = dict(self.results)
            return {
                "protocol": PROTOCOL_VERSION,
                "ts": time.time(),
                "updated_at": self.updated_at,
                "pid": self.pid,
                "mode": self.mode,
                "simulated": self.simulated,
                "motion_available": self.motion_available,
                "robot_state": self.robot_state,
                "gate_state": self.gate_state,
                "boot_phase": self.boot_phase,
                "startup_ok": self.startup_ok,
                "startup_failed": list(self.startup_failed),
                "startup_warnings": list(self.startup_warnings),
                "mission": self.mission,
                "voice_activity": self.voice_activity,
                "last_heard": self.last_heard,
                "last_spoken": self.last_spoken,
                "face_state": self.face_state,
                "overall": worst_status(results) if results else "unknown",
                "components": {name: (results[name].to_dict() if name in results
                                      else {"name": name, "status": "unknown",
                                            "detail": "not evaluated yet",
                                            "simulated": self.simulated,
                                            "evidence": {}})
                               for name in COMPONENTS},
                "metrics": {
                    "battery_mv": self.battery_mv,
                    "battery_health": self.battery_health,
                    "battery_note": self.battery_note,
                    "battery_protected": self.facts.battery_protection_enabled,
                    "sonar_cm": dict(self.sonar_channels),
                    "esp32_flags": self.esp32_flags,
                    "esp32_flag_names": list(self.facts.esp32_flag_names),
                    "esp32_uptime_ms": self.esp32_uptime_ms,
                    "esp32_port": self.facts.esp32_port,
                    "heartbeat_ok": self.heartbeat_ok,
                    "watchdog_armed": self.watchdog_armed,
                    "estop_latched": self.estop_latched,
                    "last_command_detail": self.last_command_detail,
                },
            }


class StatusServer:
    """Serves newline-delimited JSON snapshots to any number of local clients.

    One writer (the robot process), many readers (kiosk, `robot_doctor`, tests).
    Readers cannot make the hardware do anything except queue an e-stop.
    """

    def __init__(
        self,
        board: StatusBoard,
        path: Path | str,
        interval_s: float = 0.5,
        on_command: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.board = board
        self.path = Path(path)
        self.interval_s = max(0.05, float(interval_s))
        self.on_command = on_command
        self._server: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._clients: list[socket.socket] = []
        self._clients_lock = threading.Lock()

    def start(self) -> StatusServer:
        self._stop.clear()
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            logger.debug("status socket dir %s not creatable", self.path.parent)
        if self.path.exists():
            if listener_alive(self.path):
                # Another live process owns this path. Unlinking it would blind
                # every reader and make them watch this process instead, so the
                # takeover is refused outright.
                logger.error("status socket %s is served by a live process; "
                             "refusing to take it over", self.path)
                return self
            # A stale socket from a crashed run would otherwise block the bind.
            try:
                os.unlink(self.path)
            except OSError as exc:
                logger.error("stale status socket %s could not be removed: %s",
                             self.path, exc)
                return self
        family = socket.AF_UNIX if hasattr(socket, "AF_UNIX") else None
        if family is None:  # pragma: no cover - Windows dev host
            logger.warning("AF_UNIX unavailable; live UI status disabled on this platform")
            return self
        try:
            server = socket.socket(family, socket.SOCK_STREAM)
            server.bind(str(self.path))
            os.chmod(self.path, 0o600)
            server.listen(4)
            server.settimeout(0.5)
        except OSError as exc:
            logger.error("status socket %s could not be served: %s", self.path, exc)
            return self
        self._server = server
        self._thread = threading.Thread(target=self._serve, name="status-server",
                                         daemon=True)
        self._thread.start()
        logger.info("status socket serving on %s (every %.2fs)", self.path, self.interval_s)
        return self

    def stop(self) -> None:
        self._stop.set()
        # Only the process that actually bound the path may remove it. A server
        # that was refused a takeover (see `start`) shares the path with its
        # owner, and deleting it on teardown would blind the live robot.
        owned = self._server is not None
        with self._clients_lock:
            for client in self._clients:
                try:
                    client.close()
                except OSError:
                    pass
            self._clients.clear()
        if self._server is not None:
            try:
                self._server.close()
            except OSError:
                pass
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
        if not owned:
            return
        try:
            self.path.unlink()
        except OSError:
            pass

    # -- internals -------------------------------------------------------- #

    def _serve(self) -> None:
        assert self._server is not None
        while not self._stop.is_set():
            try:
                conn, _ = self._server.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            with self._clients_lock:
                self._clients.append(conn)
            threading.Thread(target=self._session, args=(conn,),
                             name="status-client", daemon=True).start()

    def _session(self, conn: socket.socket) -> None:
        conn.settimeout(self.interval_s)
        buffer = b""
        try:
            while not self._stop.is_set():
                try:
                    payload = json.dumps(self.board.snapshot(), separators=(",", ":"))
                    conn.sendall(payload.encode("utf-8") + b"\n")
                except OSError:
                    break
                try:
                    chunk = conn.recv(4096)
                except TimeoutError:
                    continue
                except OSError:
                    break
                if not chunk:
                    break
                buffer += chunk
                while b"\n" in buffer:
                    line, buffer = buffer.split(b"\n", 1)
                    self._handle_line(line)
        finally:
            with self._clients_lock:
                if conn in self._clients:
                    self._clients.remove(conn)
            try:
                conn.close()
            except OSError:
                pass

    def _handle_line(self, line: bytes) -> None:
        try:
            message = json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            logger.warning("status client sent a non-JSON line; ignored")
            return
        if not isinstance(message, dict):
            return
        command = message.get("cmd")
        if command in ("estop", "stop", "clear_estop"):
            # `clear_estop` is queued like every other request and executed by
            # the runtime, which verifies the ESP32's live fault flags first.
            # Nothing here decides whether the robot is safe to re-arm.
            payload = {"cmd": str(command), "source": "ui"}
            if self.on_command is not None:
                self.on_command(payload)
            else:
                self.board.push_command(payload)
        elif command == "snapshot":
            logger.debug("client requested an immediate snapshot")


class StatusClient:
    """Read-only client used by the kiosk. Reconnects on its own."""

    def __init__(self, path: Path | str, timeout_s: float = 1.0) -> None:
        self.path = str(path)
        self.timeout_s = timeout_s
        self._sock: socket.socket | None = None
        self._buffer = b""
        self.last_error = ""

    def connect(self) -> bool:
        if self._sock is not None:
            return True
        if not hasattr(socket, "AF_UNIX"):
            # Windows dev hosts have no Unix sockets; this is a platform fact,
            # not a robot fault, so say which it is instead of showing blind.
            self.last_error = "AF_UNIX unsupported on this host (use the Pi)"
            return False
        try:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.settimeout(self.timeout_s)
            sock.connect(self.path)
        except OSError as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"
            return False
        self._sock = sock
        self._buffer = b""
        # The kiosk starts before the robot has bound the socket, so an early
        # connect failure is normal. Leaving last_error set after a successful
        # reconnect would keep the screen shouting STATUS STALE at a live feed.
        self.last_error = ""
        return True

    def close(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
        self._buffer = b""

    def poll(self) -> dict[str, Any] | None:
        """Return the newest snapshot without blocking past the timeout.

        Only the last line read this call is returned: the server may have
        already queued several snapshots and the newest is the truth.
        """
        if not self.connect():
            return None
        assert self._sock is not None
        newest: dict[str, Any] | None = None
        try:
            chunk = self._sock.recv(65536)
            if not chunk:
                raise ConnectionError("robot closed the status socket")
            self._buffer += chunk
            while b"\n" in self._buffer:
                line, self._buffer = self._buffer.split(b"\n", 1)
                if not line.strip():
                    continue
                try:
                    newest = json.loads(line.decode("utf-8"))
                except json.JSONDecodeError:
                    logger.warning("dropped malformed status line")
        except TimeoutError:
            # No new snapshot this pass: the caller keeps the previous one.
            return None
        except (OSError, ConnectionError) as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"
            self.close()
        return newest

    def send(self, message: dict[str, Any]) -> bool:
        if not self.connect():
            return False
        assert self._sock is not None
        try:
            self._sock.sendall((json.dumps(message) + "\n").encode("utf-8"))
        except OSError as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"
            self.close()
            return False
        return True


# --------------------------------------------------------------------------- #
# Non-serial probes. None of these touch the ESP32; they are safe off the loop.
# ALSA device discovery lives in app.audio.devices, shared with the voice layer
# so the screen and the microphone can never disagree about what is attached.
# --------------------------------------------------------------------------- #


def video_devices() -> list[str]:
    if not Path("/dev/video0").parent.exists():
        return []
    return sorted(p.name for p in Path("/dev").glob("video*"))


def ollama_version(base_url: str, timeout_s: float = 2.0) -> str | None:
    """Return the Ollama version string, or None when it is not reachable.

    Uses urllib rather than the AI client so a slow model load cannot be
    mistaken for an absent server: this only asks /api/version.
    """
    import urllib.request

    url = base_url.rstrip("/") + "/api/version"
    try:
        with urllib.request.urlopen(url, timeout=timeout_s) as response:
            data = json.loads(response.read().decode("utf-8"))
    except Exception as exc:  # noqa: BLE001 - probe failure is a result, not a crash
        logger.debug("ollama version probe failed: %s", exc)
        return None
    return str(data.get("version", "")) or "unknown"


__all__ = [
    "PROTOCOL_VERSION",
    "StatusBoard",
    "StatusClient",
    "StatusServer",
    "default_socket_path",
    "listener_alive",
    "ollama_version",
    "resolve_socket_path",
    "video_devices",
]
