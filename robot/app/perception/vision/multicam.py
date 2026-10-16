"""Role-aware multi-camera subsystem (Phase 4/5).

Two explicit camera roles — `human` (upper field / faces) and `ground`
(near-ground obstacles) — each select their device by STABLE libcamera
identity (`camera_id` / `Model` / `camera_num`), never by /dev/video*
numbering (AGENTS.md config rules).

Every role owns an independent `CameraChannel`: its own backend lifecycle
(open/configure/start/stop/close), health counters, frame timestamps, FPS
window, and failure state. A failure on one role is reported for THAT role and
never silently substitutes the other camera, and never falls back to a
simulated source on a host where real cameras exist. "Unknown" perception
(unavailable / stale / failed) must be treated by consumers as NOT clear
space.

Safety (AGENTS.md): this subsystem is perception-only. It emits Frames and
status dicts; it NEVER issues motor commands. HC-SR04 ultrasonic remains the
deterministic distance/safety layer.
"""

from __future__ import annotations

import time
from collections import deque
from enum import Enum

from app.config.models import CameraRoleConfig, VisionConfig
from app.core.modes import REAL_PERCEPTION_MODES
from app.perception.vision.camera import (
    CameraBackend,
    Frame,
    PiCameraBackend,
    SimulatedCameraBackend,
    list_libcamera_cameras,
    select_camera,
)

ROLE_NAMES = ("human", "ground")


class CameraRole(str, Enum):
    """The two supported physical camera roles."""

    HUMAN = "human"
    GROUND = "ground"


class ChannelState(str, Enum):
    """Independent per-channel state; never blended across roles."""

    DISABLED = "disabled"        # role not enabled in configuration
    UNAVAILABLE = "unavailable"  # enabled but identity unresolved / no camera
    OK = "ok"                    # frames flowing and fresh
    STALE = "stale"              # last frame older than stale_frame_ms
    FAILED = "failed"            # capture/reconnect failing, no usable frame


class CameraChannel:
    """One role's independent camera channel.

    Lifecycle and health are fully independent per instance: no shared state
    with other channels, so one camera failing cannot touch another.
    """

    def __init__(
        self,
        role: str,
        config: CameraRoleConfig,
        backend: CameraBackend | None = None,
        *,
        simulated: bool = True,
        disabled: bool = False,
        resolved: dict | None = None,
    ) -> None:
        self.role = role
        self.config = config
        self.backend = backend
        self.simulated = simulated
        self.resolved = dict(resolved or {})
        self._disabled = disabled
        self._last_frame: Frame | None = None
        self._frames_ok = 0
        self._frames_failed = 0
        self._consecutive_failures = 0
        self._fps_times: deque[float] = deque()
        self._detail = ""
        if disabled:
            self._state = ChannelState.DISABLED
        elif backend is None:
            self._state = ChannelState.UNAVAILABLE
        else:
            self._state = ChannelState.OK

    # -- lifecycle -----------------------------------------------------------

    def open(self) -> None:
        """Open + configure this channel's backend (bounded, isolated)."""
        if self._state == ChannelState.DISABLED or self.backend is None:
            return
        try:
            self.backend.open()
            self.backend.configure(
                self.config.width,
                self.config.height,
                self.config.fps,
                self.config.exposure_us,
            )
            self._state = ChannelState.OK
            self._detail = ""
        except Exception as exc:  # noqa: BLE001 - channel is self-contained
            self._state = (
                ChannelState.FAILED if self.resolved else ChannelState.UNAVAILABLE
            )
            self._frames_failed += 1
            self._detail = f"open/configure failed: {exc}"

    def close(self) -> None:
        if self.backend is not None:
            try:
                self.backend.close()
            except Exception:  # noqa: BLE001 - best-effort teardown
                pass
        self._last_frame = None
        self._fps_times.clear()

    # -- capture -------------------------------------------------------------

    def grab(self) -> Frame | None:
        """Grab one frame for THIS role. Never touches any other channel."""
        if self._state in (ChannelState.DISABLED, ChannelState.UNAVAILABLE):
            return None
        if self.backend is None:
            if not self._disabled:
                self._state = ChannelState.UNAVAILABLE
            return None
        frame = None
        try:
            frame = self.backend.grab()
        except Exception as exc:  # noqa: BLE001 - channel is self-contained
            self._frames_failed += 1
            self._consecutive_failures += 1
            self._detail = f"grab raised: {exc}"
            frame = None
        if frame is None:
            self._frames_failed += 1
            self._consecutive_failures += 1
            for _ in range(max(1, self.config.reconnect_attempts)):
                try:
                    self.backend.reconnect()
                    frame = self.backend.grab(timeout_s=1.0)
                except Exception:  # noqa: BLE001 - bounded, self-contained
                    frame = None
                if frame is not None:
                    break
            if frame is None:
                self._state = ChannelState.FAILED
                self._detail = "no frame after reconnect attempts"
                return None
        self._frames_ok += 1
        self._consecutive_failures = 0
        self._detail = ""
        self._last_frame = frame
        self._fps_times.append(time.monotonic())
        self._state = self._derive_state()
        return frame

    # -- health --------------------------------------------------------------

    @property
    def state(self) -> ChannelState:
        return self._derive_state()

    def _derive_state(self) -> ChannelState:
        if self._state in (ChannelState.DISABLED, ChannelState.UNAVAILABLE):
            return self._state
        if self._state == ChannelState.FAILED:
            return self._state
        if self._last_frame is None:
            return self._state
        age_ms = self.last_frame_age_ms()
        if age_ms is not None and age_ms > self.config.stale_frame_ms:
            return ChannelState.STALE
        return ChannelState.OK

    def last_frame_age_ms(self) -> int | None:
        if self._last_frame is None:
            return None
        now_ms = int(time.monotonic() * 1000)
        return now_ms - self._last_frame.timestamp_ms

    def fps(self) -> float:
        now = time.monotonic()
        cutoff = now - 2.0
        while self._fps_times and self._fps_times[0] < cutoff:
            self._fps_times.popleft()
        if len(self._fps_times) < 2:
            return 0.0
        return round(len(self._fps_times) / max(1e-6, now - self._fps_times[0]), 1)

    def status(self) -> dict:
        state = self._derive_state()
        frame = self._last_frame
        resolution = ""
        if frame is not None:
            resolution = f"{frame.width}x{frame.height}"
        camera = {}
        for key in ("Num", "Model", "Id", "Location"):
            if key in self.resolved:
                camera[key.lower()] = self.resolved[key]
        return {
            "role": self.role,
            "enabled": self.config.enabled,
            "state": state.value,
            "ok": state in (ChannelState.OK,),
            "simulated": bool(self.simulated),
            "frames_ok": self._frames_ok,
            "frames_failed": self._frames_failed,
            "fps": self.fps(),
            "last_frame_age_ms": self.last_frame_age_ms(),
            "resolution": resolution,
            "camera": camera,
            "detail": self._detail,
        }


class MultiCameraPipeline:
    """Role-aware capture: independent human + ground camera channels.

    `grab_role_frames()` returns a role-keyed map of frames; `status()` returns
    per-role health. Consumers treat a channel whose state is not OK as NOT
    clear space (never assume clear on unknown perception).
    """

    def __init__(
        self,
        config: VisionConfig,
        cameras: list[dict] | None = None,
        mode: str = "dev",
    ) -> None:
        self.config = config
        self.mode = str(mode or "dev").strip().lower()
        self.cameras = list(cameras) if cameras is not None else list_libcamera_cameras()
        # Real hardware is opened ONLY in the modes that have real perception
        # devices (AGENTS.md rule 3). In dev/simulation every channel is a
        # clearly-labelled simulated source, even when cameras are physically
        # present. `vision-only` is in the real list because it has working
        # cameras and no ESP32: gating on hardware-test alone made it read
        # synthetic pixels off live glass.
        self._use_real = self.mode in REAL_PERCEPTION_MODES
        self.channels: dict[str, CameraChannel] = {
            role: self._build_channel(role) for role in ROLE_NAMES
        }

    def _build_channel(self, role: str) -> CameraChannel:
        cfg: CameraRoleConfig = getattr(self.config, f"{role}_camera")
        disabled = not (self.config.enabled and cfg.enabled)
        if disabled:
            return CameraChannel(role, cfg, backend=None, simulated=True, disabled=True)
        if self._use_real:
            hit = select_camera(
                camera_id=cfg.camera_id,
                name=cfg.name,
                camera_num=cfg.camera_num,
                cameras=self.cameras,
            )
            if hit is None:
                # Enabled but unsatisfiable identity -> UNAVAILABLE. This role
                # must NOT fall back to the other camera nor to a simulated
                # source on a host where real cameras exist.
                return CameraChannel(role, cfg, backend=None, simulated=False)
            backend: CameraBackend = PiCameraBackend(
                camera_num=int(hit.get("Num", 0)),
                camera_id=cfg.camera_id,
                name=cfg.name,
                resolved=hit,
            )
            return CameraChannel(role, cfg, backend=backend, simulated=False,
                                 resolved=hit)
        # dev / simulation (or hardware-test without any camera): deterministic,
        # clearly labelled simulation.
        return CameraChannel(role, cfg, backend=SimulatedCameraBackend(),
                             simulated=True)

    # -- lifecycle -----------------------------------------------------------

    def open(self) -> None:
        for channel in self.channels.values():
            channel.open()

    def close(self) -> None:
        for channel in self.channels.values():
            channel.close()

    # -- role-aware interfaces ----------------------------------------------

    @property
    def human(self) -> CameraChannel:
        return self.channels[CameraRole.HUMAN.value]

    @property
    def ground(self) -> CameraChannel:
        return self.channels[CameraRole.GROUND.value]

    def channel(self, role: str) -> CameraChannel:
        if role not in self.channels:
            raise KeyError(f"unknown camera role: {role}")
        return self.channels[role]

    def grab_human(self) -> Frame | None:
        return self.human.grab()

    def grab_ground(self) -> Frame | None:
        return self.ground.grab()

    def grab_role_frames(self) -> dict[str, Frame | None]:
        return {role: channel.grab() for role, channel in self.channels.items()}

    def status(self) -> dict[str, dict]:
        return {role: channel.status() for role, channel in self.channels.items()}


def build_multicam_pipeline(
    config: VisionConfig,
    cameras: list[dict] | None = None,
    mode: str = "dev",
) -> MultiCameraPipeline:
    """Entry point: role-aware multi-camera capture over a VisionConfig.

    `mode` gates hardware access (AGENTS.md rule 3): only the modes listed in
    `REAL_PERCEPTION_MODES` (`hardware-test`, `vision-only`) may build real
    capture backends; dev / simulation always produce labelled simulated
    channels even when cameras are physically present.
    """
    return MultiCameraPipeline(config, cameras=cameras, mode=mode)


__all__ = [
    "CameraChannel",
    "CameraRole",
    "ChannelState",
    "MultiCameraPipeline",
    "ROLE_NAMES",
    "build_multicam_pipeline",
]
