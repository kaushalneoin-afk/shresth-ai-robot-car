"""Real hardware backends that talk to the ESP32 over the serial link.

Only the hardware factory may construct these, and only in `hardware-test`
mode on a Linux Pi with the ESP32 present (see `require_hardware_host` /
`check_device`). Every value they produce carries `simulated=False` — it is
hardware truth.

The ESP32 is the only device connected to the motors (via 2x BTS7960) and to
the four HC-SR04 units; the Pi speaks UART to it. These backends therefore
encode/decode over `Esp32LinkClient`, never touch pins directly.
"""

from __future__ import annotations

import threading
import time
from typing import TYPE_CHECKING

from app.config.models import VisionConfig
from app.diagnostics.logging_setup import get_logger
from app.hardware.base import (
    SONAR_NO_TARGET_CM,
    BatteryMonitor,
    Camera,
    DistanceSample,
    MotorDriver,
    MotorState,
    UltrasonicArray,
    UltrasonicScan,
)

if TYPE_CHECKING:
    from app.communication.link import Esp32LinkClient

logger = get_logger("hardware.real")

# Matches configs/hardware.yaml `ultrasonic.*.angle_deg`.
_ANGLES: dict[str, float] = {
    "front_left": -45.0,
    "front_center": 0.0,
    "front_right": 45.0,
    "rear": 180.0,
}
_LABELS = ("front_left", "front_center", "front_right", "rear")

# The firmware battery EMA starts at 0 and takes its first sample after
# BATTERY_SAMPLE_MS; polling before that returns 0 mV. The factory waits this
# long once after opening the real link so telemetry is live from the start.
BATTERY_SETTLE_S = 3.0


def _clamp_duty(value: int) -> int:
    return max(-100, min(100, int(value)))


class Esp32MotorDriver(MotorDriver):
    """Maps duty intent onto the ESP32's two BTS7960 modules, one per side.

    Construction is the only place a caller names this driver; every motor
    command still flows `MotorService -> gate -> ES32LinkClient` in the normal
    chain (this driver is the low-level backend handle on the bundle).
    """

    def __init__(self, link: Esp32LinkClient) -> None:
        self.link = link
        self._last = MotorState(simulated=False)

    def set_duty(self, left_duty: int, right_duty: int, brake: bool = False) -> None:
        left = _clamp_duty(left_duty)
        right = _clamp_duty(right_duty)
        self.link.send_motor(left, right, brake)
        self._last = MotorState(left_duty=left, right_duty=right, brake=brake,
                                simulated=False)

    def stop(self) -> None:
        if not self.link.is_open:
            # The app shuts the ESP32 link LAST after motors are stopped; the
            # hardware bundle may be asked to stop again after the link closed.
            self._last = MotorState(left_duty=0, right_duty=0, brake=True,
                                    simulated=False)
            return
        self.set_duty(0, 0, brake=True)

    def state(self) -> MotorState:
        return self._last


class RealUltrasonic(UltrasonicArray):
    """Four HC-SR04 mounts read through the ESP32 SONAR_ALL telemetry.

    Per-channel proof of life, held for as long as the port stays open. One
    delivered distance from a beam proves that beam's whole path - TRIG pin,
    wire, 5V->3.3V echo divider, transducer, ECHO pin - so every later silence
    from it is an empty channel, and `SONAR_NO_TARGET_CM` is published with
    `no_target` set: nothing inside the 400 cm the firmware measures to. A beam
    that has never echoed stays `None`, which is what the gate refuses and the
    ESP32 will not move under.

    The latch is one-way on purpose. Absence of an echo cannot renew proof of a
    wire, so this cannot tell "pointing down a long corridor" from "the echo wire
    fell out after boot" - no HC-SR04 can. That is the limitation the operator
    accepted instead of a robot that cannot leave a room; the remaining three
    beams, the ESP32's own obstacle hold and the command watchdog still apply.
    """

    def __init__(self, link: Esp32LinkClient) -> None:
        self.link = link
        self._proven: set[str] = set()

    @property
    def labels(self) -> list[str]:
        return list(_LABELS)

    @property
    def proven(self) -> frozenset[str]:
        """Channels that have echoed at least once since the port opened."""
        return frozenset(self._proven)

    def scan(self) -> UltrasonicScan:
        raw = self.link.read_sonar()
        samples: dict[str, DistanceSample] = {}
        for label in _LABELS:
            dist = raw.get(label)
            no_target = False
            if dist is not None:
                self._proven.add(label)
                note = ""
            elif label in self._proven:
                dist, no_target = SONAR_NO_TARGET_CM, True
                note = "no target within 400 cm"
            else:
                note = "has not echoed since the port opened"
            samples[label] = DistanceSample(
                label=label,
                angle_deg=_ANGLES[label],
                distance_cm=dist,
                simulated=False,
                note=note,
                no_target=no_target,
            )
        return UltrasonicScan(samples=samples, simulated=False)


class RealBatteryMonitor(BatteryMonitor):
    """Pack voltage from the ESP32 battery ADC (via BATTERY_RESP)."""

    def __init__(self, link: Esp32LinkClient, settle_s: float = 0.0) -> None:
        self.link = link
        self.settle_s = settle_s
        self._settled = False

    def read_mv(self) -> int | None:
        if not self._settled:
            if self.settle_s > 0:
                time.sleep(self.settle_s)
            self._settled = True
        for attempt in range(2):
            try:
                mv = self.link.read_battery_mv()
            except Exception:  # noqa: BLE001 - unknown is safer than a fake value
                mv = None
            # 0 mV is never a plausible healthy reading (EMA not sampled yet,
            # or the pack is truly missing); report None so the gate refuses
            # motion. A transient 0/dropped reply is retried once before
            # declaring the pack unknown, so a single UART blip can't latch a
            # false battery E-stop.
            if mv not in (None, 0):
                return mv
            # A valid 0.04s is the transient-glitch window; a pack tied to GND
            # (divider removed -> advisory) returns 0 persistently, so keep the
            # retry short to avoid stalling every battery read.
            if attempt == 0:
                time.sleep(0.04)
        return None


class RealCamera(Camera):
    """Role-aware camera capture for `hardware-test` mode.

    Delegates to the existing multicam pipeline through one `FrameStream` rather
    than inventing a second capture path, so the runtime and
    `scripts/camera_roles.py` exercise the same identity-based selection
    (libcamera Id/Model, never /dev/video* numbering).

    The stream owns the only capture thread: cameras are opened once and kept
    open, and `grab()` reads the newest frame the thread has already produced.
    That matters beyond speed - two concurrent openers of the same USB device
    have wedged this board, and every consumer (the vision bridge and the UI
    status probe) used to call `grab_role_frames()` itself. A spoken question
    therefore never reopens a camera and never races another reader.

    Lazy on first grab: libcamera startup must not stall the robot's boot. The
    very first call fills the cache synchronously so a one-shot script still
    gets pixels without waiting for the loop. `source` is carried in every frame
    dict so a synthetic frame can never be shown as a live capture, `age_ms` and
    `stale` say how current the pixels really are so an old frame can never be
    announced as a new observation, and a total failure returns `ok: False` with
    the reason instead of an empty frame.
    """

    def __init__(self, vision_config: VisionConfig, mode: str) -> None:
        self.config = vision_config
        self.mode = mode
        self._stream = None
        self._lock = threading.Lock()

    def _ensure_stream(self):
        from app.perception.vision.multicam import build_multicam_pipeline
        from app.perception.vision.stream import FrameStream

        with self._lock:
            if self._stream is None:
                pipeline = build_multicam_pipeline(self.config, mode=self.mode)
                stream = FrameStream(
                    pipeline,
                    cadence_s=self.config.stream_cadence_s,
                    stale_ms=self.config.stream_stale_ms,
                    idle_after_s=self.config.stream_idle_after_s,
                )
                # Only publish a started stream: a libcamera refusal on the very
                # first call must be reported again rather than cached as a
                # half-open stream that silently returns no frames forever.
                stream.start()
                self._stream = stream
            return self._stream

    @property
    def stream(self):
        """The shared capture loop, or None before the first grab."""
        return self._stream

    def _failed(self, reason: str, roles: dict | None = None) -> dict:
        stream = self._stream
        out = {"ok": False, "data": None, "source": "none", "error": reason}
        if roles is not None:
            out["roles"] = roles
        elif stream is not None:
            out["roles"] = stream.channel_status()
        return out

    def grab(self) -> dict:
        try:
            stream = self._ensure_stream()
        except Exception as exc:  # noqa: BLE001 - a dead sensor is a fact to show
            return self._failed(
                f"camera pipeline unavailable: {type(exc).__name__}: {exc}", {}
            )
        try:
            if stream.is_stale():
                # Either nothing has been captured yet (the loop just started,
                # or it was idle-paused) or every cached frame is too old to
                # describe as now. One locked fill, here and now, keeps a
                # one-shot caller from waiting on the thread and a spoken
                # question from being answered with the past.
                stream.capture_once()
            live = stream.frames()
            statuses = stream.channel_status()
        except Exception as exc:  # noqa: BLE001
            return self._failed(f"capture raised {type(exc).__name__}: {exc}")
        if not live:
            detail = "; ".join(
                f"{role}={status.get('state')}"
                + (f"({status['detail']})" if status.get("detail") else "")
                for role, status in statuses.items()
            )
            return self._failed(
                f"no frame from any camera role: {detail or 'no channels'}", statuses
            )
        simulated = all(bool(frame.simulated) for frame in live.values())
        first = next(iter(live.values()))
        ages = {role: frame.age_ms() for role, frame in live.items()}
        newest_ms = min(ages.values())
        return {
            "ok": True,
            "width": first.width,
            "height": first.height,
            "data": {role: frame.array for role, frame in live.items()},
            "source": "simulated" if simulated else "real",
            "simulated": simulated,
            "roles": statuses,
            "age_ms": ages,
            "newest_frame_ms": newest_ms,
            "stale": newest_ms > stream.stale_ms,
            "stale_ms": stream.stale_ms,
            "note": ("SIMULATED frames - no real camera produced one"
                     if simulated else "real frames from the wired cameras"),
        }

    def close(self) -> None:
        with self._lock:
            stream = self._stream
            self._stream = None
        if stream is not None:
            try:
                stream.stop()
            except Exception:  # noqa: BLE001 - teardown is best effort
                logger.debug("camera teardown raised", exc_info=True)


__all__ = [
    "BATTERY_SETTLE_S",
    "Esp32MotorDriver",
    "RealBatteryMonitor",
    "RealCamera",
    "RealUltrasonic",
]
