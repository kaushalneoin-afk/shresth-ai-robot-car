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

    def grab(self, timeout_s: float = 8.0) -> Frame | None:
        """Blocking capture with a hard time bound. `timeout_s` guards against
        a stream that wedges (e.g. libcamera UVC starvation) so one camera can
        never hang the whole perception loop."""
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

    def grab(self, timeout_s: float = 8.0) -> Frame | None:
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

    Camera selection is by STABLE libcamera identity, never /dev/video*
    numbering: create with `camera_id` / `name` / `camera_num` and the camera
    index is resolved through `select_camera()` at open time. With none set
    this preserves the legacy default (libcamera camera 0 = OV5647).

    Marked SIMULATED=False; every frame is real hardware data.
    """

    simulated = False

    def __init__(
        self,
        *,
        camera_num: int | None = None,
        camera_id: str = "",
        name: str = "",
        resolved: dict | None = None,
    ) -> None:
        self._picam2 = None
        self._camera_num = camera_num
        self._camera_id = camera_id
        self._name = name
        self.resolved = dict(resolved or {})
        self._opened = False
        self._cfg = None
        self._cfg_size = (640, 480)
        self._ok = 0
        self._fail = 0
        self._window_start = time.monotonic()
        self._fps_target = 15

    def open(self) -> None:
        from picamera2 import Picamera2  # raised here if package missing

        if self._picam2 is not None:
            return  # idempotent: build_camera_backend may open before run()
        cam = select_camera(
            camera_id=self._camera_id,
            name=self._name,
            camera_num=self._camera_num,
        )
        if cam is None:
            num = self._camera_num if self._camera_num is not None else 0
        else:
            num = int(cam.get("Num", 0))
            self.resolved = dict(cam)
        self._picam2 = Picamera2(camera_num=num)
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
        if self._cfg is not None:
            try:
                picam2.stop()  # reconfigure requires the camera stopped
            except Exception:  # noqa: BLE001 - not running is fine
                pass
        # UVC cameras often do NOT advertise FrameDurationLimits; configure the
        # stream WITHOUT the fps control as a fallback instead of hard-failing.
        limits = (1_000_000 // max(1, self._fps_target),) * 2
        cfg = None
        for controls in ({"FrameDurationLimits": limits}, None):
            try:
                kwargs: dict = {"main": {"size": (int(width), int(height))}}
                if controls is not None:
                    kwargs["controls"] = controls
                cfg = picam2.create_video_configuration(**kwargs)
                picam2.configure(cfg)
                break
            except Exception:  # noqa: BLE001 - try the control-free stream
                cfg = None
        if cfg is None:
            raise RuntimeError(
                f"camera {self.resolved.get('Num', self._camera_num)} failed "
                f"to configure at {width}x{height}"
            )
        self._cfg_size = (int(width), int(height))
        if int(exposure_us or 0) > 0:
            try:
                picam2.set_controls({"ExposureTime": int(exposure_us)})
            except Exception:  # noqa: BLE001 - unsupported control is optional
                pass
        picam2.start()
        self._cfg = cfg

    def grab(self, timeout_s: float = 8.0) -> Frame | None:
        if self._picam2 is None:
            return None

        # Bounded capture: libcamera's capture_array can block indefinitely
        # when two cameras contend (the UVC camera starves while the OV5647
        # streams). Run the capture on a daemon worker and give up after
        # `timeout_s`; the worker is released when the camera is closed by the
        # caller's reconnect path. A bounded failure NEVER hangs the loop.
        import queue
        import threading

        result_q: queue.Queue = queue.Queue(maxsize=1)

        def _capture() -> None:
            try:
                result_q.put(self._picam2.capture_array("main"))
            except Exception as exc:  # noqa: BLE001 - reported as frame failure
                result_q.put(exc)

        worker = threading.Thread(
            target=_capture, daemon=True, name="picam2-grab"
        )
        worker.start()
        try:
            result = result_q.get(timeout=timeout_s)
        except queue.Empty:
            self._fail += 1
            return None
        if isinstance(result, Exception):
            self._fail += 1
            return None
        self._ok += 1
        array = _to_rgb_channels(result)
        return Frame(array, int(time.monotonic() * 1000), simulated=False)

    def health(self) -> tuple[bool, int, int]:
        ok = self._fail == 0
        return (ok, self._ok, self._fail)

    def reconnect(self, timeout_s: float = 8.0) -> bool:
        # Restarting the camera is also time-bounded: a wedged device must not
        # hang the channel's recovery loop.
        import queue
        import threading

        result_q: queue.Queue = queue.Queue(maxsize=1)

        def _restart() -> None:
            try:
                self.close()
                self.open()
                width, height = self._cfg_size
                self.configure(width, height, self._fps_target, 0)
                result_q.put(True)
            except Exception:  # noqa: BLE001 - reconnect must never raise
                self._opened = False
                result_q.put(False)

        worker = threading.Thread(
            target=_restart, daemon=True, name="picam2-reconnect"
        )
        worker.start()
        try:
            return bool(result_q.get(timeout=timeout_s))
        except queue.Empty:
            return False


_DETECTED_CACHE: bool | None = None


def list_libcamera_cameras() -> list[dict]:
    """Enumerate libcamera cameras as `global_camera_info()` records.

    Returns `[]` on any host where picamera2/libcamera is unavailable (dev
    hosts, missing package). Records carry at least `Num`, `Model`, `Id`.
    """
    try:
        from picamera2 import Picamera2

        return [dict(entry) for entry in Picamera2.global_camera_info()]
    except Exception:  # noqa: BLE001 - absence is a normal condition
        return []


def select_camera(
    *,
    camera_id: str = "",
    name: str = "",
    camera_num: int | None = None,
    cameras: list[dict] | None = None,
) -> dict | None:
    """Deterministic camera selection by STABLE libcamera identity.

    Only the highest-priority selector that is set is used, so an explicit
    identity can never silently fall through to another camera:
      camera_id (substring of the libcamera `Id`) > name (substring of the
      libcamera `Model`) > camera_num (explicit index).
    When no selector at all is given the legacy default is libcamera camera 0
    (the OV5647 on the Pi).

    Selection NEVER depends on /dev/video* numbering; the camera list is just
    the libcamera enumeration and the match is positional-agnostic. Returns
    `None` (resolver failure -> role "unavailable") when an explicit identity
    matches no camera — callers must not substitute another device.
    """
    if cameras is None:
        cameras = list_libcamera_cameras()

    def _norm(value: str) -> str:
        return (value or "").strip().lower()

    def _field(record: dict, key: str) -> str:
        return _norm(str(record.get(key, "")))

    wanted_id = _norm(camera_id)
    wanted_name = _norm(name)
    explicit_num = camera_num if camera_num is not None else None

    if wanted_id:
        for record in cameras:
            if wanted_id in _field(record, "Id"):
                return record
        return None
    if wanted_name:
        for record in cameras:
            if wanted_name in _field(record, "Model"):
                return record
        return None
    if explicit_num is not None:
        for record in cameras:
            if int(record.get("Num", -1)) == int(explicit_num):
                return record
        return None
    for record in cameras:  # legacy default: camera 0
        if int(record.get("Num", -1)) == 0:
            return record
    return None


def _to_rgb_channels(array):
    """Normalize captured arrays to HxWx3 RGB for the Frame contract.

    - UVC devices deliver packed YUYV (HxWx2) -> converted with BT.601.
    - Some picamera2 streams deliver 4-channel (XBGR/BGRA) -> keep RGB planes.
    Anything already 3-channel is returned untouched.
    """
    import numpy as np

    if not hasattr(array, "ndim") or array.ndim != 3:
        return array
    channels = int(array.shape[2])
    if channels == 2:
        return _yuyv422_to_rgb(array)
    if channels > 3:
        return array[..., :3].astype(np.uint8)
    return array


def _yuyv422_to_rgb(array):
    """BT.601 YUYV (packed, HxWx2) -> RGB. Width must be even (UVC default)."""
    import numpy as np

    y = array[..., 0].astype(np.float32)
    uv = array[..., 1].astype(np.float32)
    u = uv[:, 0::2]  # chroma at even columns
    v = uv[:, 1::2]  # chroma at odd columns
    needed = y.shape[1]
    if u.shape[1] < needed:
        u = np.repeat(u, 2, axis=1)
        v = np.repeat(v, 2, axis=1)
    if u.shape[1] < needed:
        pad = needed - u.shape[1]
        u = np.pad(u, ((0, 0), (0, pad)), mode="edge")
        v = np.pad(v, ((0, 0), (0, pad)), mode="edge")
    cb = u - 128.0
    cr = v - 128.0
    c = y - 16.0
    red = 1.164 * c + 1.596 * cr
    green = 1.164 * c - 0.392 * cb - 0.813 * cr
    blue = 1.164 * c + 2.017 * cb
    rgb = np.stack([red, green, blue], axis=-1)
    return np.clip(rgb, 0, 255).astype(np.uint8)


def camera_detected() -> bool:
    """True only when a real camera device can actually be enumerated right now.

    Cached per process. Probes the default libcamera camera (camera 0).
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
    "list_libcamera_cameras",
    "select_camera",
    "write_png",
]
