"""Camera backend for the vision subsystem.

Responsibilities:
- init / resolution / exposure configuration
- frame capture with an explicit SIMULATED flag
- frame health monitoring (frames ok / failed, FPS)
- camera reconnect on failures

The real backend (picamera2 / libcamera) is used ONLY when a camera device is
actually detected. On any other host the pipeline uses the simulated frame
generator and labels everything `simulated=True` — never fabricating hardware
truth (AGENTS.md).
"""

from __future__ import annotations

import time
from pathlib import Path

from app.config.models import VisionConfig

SIMULATED_FRAME_NOTE = "SIMULATED vision frame: no camera detected on this host"


class Frame:
    """One captured frame. `array` is a numpy HxWx3 uint8 BGR image."""

    __slots__ = ("array", "timestamp_ms", "simulated", "width", "height")

    def __init__(self, array, timestamp_ms: int, simulated: bool) -> None:
        self.array = array
        self.timestamp_ms = timestamp_ms
        self.simulated = simulated
        rows = getattr(array, "shape", (0, 0))
        self.height = int(rows[0]) if rows else 0
        self.width = int(rows[1]) if len(rows) > 1 else 0


class CameraBackend:
    """Interface: any real or simulated capture source."""

    simulated: bool = True

    def open(self) -> None:  # pragma: no cover - interface
        raise NotImplementedError

    def close(self) -> None:  # pragma: no cover - interface
        raise NotImplementedError

    def configure(self, width: int, height: int, fps: int, exposure_us: int) -> None:
        """Resolution / frame rate / exposure. exposure_us<=0 means auto."""
        raise NotImplementedError

    def grab(self) -> Frame | None:
        raise NotImplementedError

    def health(self) -> tuple[bool, int, int]:
        """(ok, frames_captured, frames_failed) for the last window."""
        raise NotImplementedError

    def reconnect(self) -> bool:
        raise NotImplementedError


class SimulatedCameraBackend(CameraBackend):
    """Deterministic frame generator. Clearly labelled simulated."""

    simulated = True

    def __init__(self) -> None:
        self._opened = False
        self._width, self._height = 640, 480
        self._fps = 15
        self._exposure_us = 0
        self._ok = 0
        self._fail = 0
        self._t0 = time.monotonic()
        self._frame_no = 0

    def open(self) -> None:
        self._opened = True

    def close(self) -> None:
        self._opened = False

    def configure(self, width: int, height: int, fps: int, exposure_us: int) -> None:
        self._width, self._height = int(width), int(height)
        self._fps = int(fps or 15)
        self._exposure_us = int(exposure_us)

    def grab(self) -> Frame | None:
        if not self._opened:
            return None
        self._frame_no += 1
        self._ok += 1
        return self._frames_for(self._frame_no)

    def health(self) -> tuple[bool, int, int]:
        return (True, self._ok, self._fail)

    def reconnect(self) -> bool:
        self._opened = True
        return True

    def _frames_for(self, index: int) -> Frame:
        import numpy as np

        w, h = self._width, self._height
        y, x = np.mgrid[0:h, 0:w].astype(np.float32)
        t = index / max(1, self._fps)
        shade = ((np.sin(x / 40.0 + t) + 1.0) * 0.5 * 255).astype(np.uint8)
        u = ((np.cos(y / 30.0 - t) + 1.0) * 0.5 * 255).astype(np.uint8)
        gray = (0.5 * shade + 0.5 * u).astype(np.uint8)
        array = np.stack([gray, gray, gray], axis=-1)
        return Frame(array, int(time.monotonic() * 1000), simulated=True)


class PiCameraBackend(CameraBackend):
    """picamera2/libcamera backend for the Raspberry Pi.

    Only ever constructed after a real camera has been detected. Raises
    RuntimeError during open/configure if picamera2 is missing or the camera
    disappears (the caller's reconnect path handles that).

    Marked SIMULATED=False; every frame is real hardware data.
    """

    simulated = False

    def __init__(self) -> None:
        self._picam2 = None
        self._opened = False
        self._cfg = None
        self._ok = 0
        self._fail = 0
        self._window_start = time.monotonic()
        self._fps_target = 15

    def open(self) -> None:
        from picamera2 import Picamera2  # raised here if package missing

        if self._picam2 is not None:
            return  # idempotent: build_camera_backend may open before run()
        self._picam2 = Picamera2()
        self._opened = True

    def close(self) -> None:
        if self._picam2 is not None:
            try:
                self._picam2.stop()
                self._picam2.close()
            except Exception:  # noqa: BLE001 - best-effort teardown
                pass
        self._picam2 = None
        self._opened = False

    def configure(
        self, width: int, height: int, fps: int, exposure_us: int
    ) -> None:
        if self._picam2 is None:
            raise RuntimeError("camera not open")
        picam2 = self._picam2
        self._fps_target = int(fps or 15)
        config = picam2.create_video_configuration(
            main={"size": (int(width), int(height))},
            controls={"FrameDurationLimits": (1_000_000 // self._fps_target,) * 2},
        )
        if self._cfg is not None:
            try:
                picam2.stop()  # reconfigure requires the camera stopped
            except Exception:  # noqa: BLE001 - not running is fine
                pass
        picam2.configure(config)
        if int(exposure_us or 0) > 0:
            picam2.set_controls({"ExposureTime": int(exposure_us)})
        picam2.start()
        self._cfg = config

    def grab(self) -> Frame | None:
        if self._picam2 is None:
            return None
        try:
            array = self._picam2.capture_array("main")
            self._ok += 1
            return Frame(array, int(time.monotonic() * 1000), simulated=False)
        except Exception:  # noqa: BLE001 - the caller decides recovery
            self._fail += 1
            return None

    def health(self) -> tuple[bool, int, int]:
        ok = self._fail == 0
        return (ok, self._ok, self._fail)

    def reconnect(self) -> bool:
        try:
            self.close()
            self.open()
            if self._cfg is not None:
                self.configure(
                    self._cfg.get("size", (640, 480))[0],
                    self._cfg.get("size", (640, 480))[1],
                    self._fps_target,
                    0,
                )
            return True
        except Exception:  # noqa: BLE001 - reconnect must never raise to loop
            self._opened = False
            return False


_DETECTED_CACHE: bool | None = None


def camera_detected() -> bool:
    """True only when a real camera device can actually be enumerated right now.

    Cached per process. On the current Pi this returns False (no unicam node,
    picamera2 reports "No camera number 0 found").
    """
    global _DETECTED_CACHE
    if _DETECTED_CACHE is not None:
        return _DETECTED_CACHE
    detected = False
    try:
        from picamera2 import Picamera2

        picam2 = Picamera2()
        props = picam2.camera_properties
        detected = bool(props) and "Model" in props
        picam2.close()
    except Exception:  # noqa: BLE001 - absence is a normal condition
        detected = False
    _DETECTED_CACHE = detected
    return detected


def write_png(path, array) -> None:
    """Minimal PNG writer using zlib/struct; avoids an OpenCV dependency.

    Strips extra channels (picamera2 "main" captures can be BGRA/BGRX) so the
    output is always a valid 8-bit RGB PNG.
    """
    import struct
    import zlib

    if array.ndim == 3 and array.shape[2] > 3:
        array = array[..., :3]
    h, w = array.shape[0], array.shape[1]

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    header = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)  # 8-bit RGB
    raw = bytearray()
    for row in array:
        raw.append(0)  # filter: None
        raw.extend(row.tobytes())
    png = (b"\x89PNG\r\n\x1a\n"
           + chunk(b"IHDR", header)
           + chunk(b"IDAT", zlib.compress(bytes(raw), 6))
           + chunk(b"IEND", b""))
    Path(path).write_bytes(png)


def build_camera_backend(config: VisionConfig) -> CameraBackend:
    """Pick the backend: real picamera2 when hardware detected, else simulated.

    The returned backend is already opened and configured so callers can
    `grab()` immediately; the pipeline's `run()` still calls `open()` which is
    idempotent for both backends.
    """
    if config.enabled and camera_detected():
        backend: CameraBackend = PiCameraBackend()
        try:
            backend.open()
            backend.configure(
                config.width, config.height, config.fps, config.exposure_us
            )
        except Exception:  # noqa: BLE001
            backend.close()
            return _open_simulated(config)
        return backend
    return _open_simulated(config)


def _open_simulated(config: VisionConfig) -> CameraBackend:
    backend = SimulatedCameraBackend()
    backend.open()
    backend.configure(config.width, config.height, config.fps, config.exposure_us)
    return backend


__all__ = [
    "CameraBackend",
    "Frame",
    "PiCameraBackend",
    "SIMULATED_FRAME_NOTE",
    "SimulatedCameraBackend",
    "build_camera_backend",
    "camera_detected",
    "write_png",
]
