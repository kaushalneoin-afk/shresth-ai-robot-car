"""Real hardware backends that talk to the ESP32 over the serial link.

Only the hardware factory may construct these, and only in `hardware-test`
mode on a Linux Pi with the ESP32 present (see `require_hardware_host` /
`check_device`). Every value they produce carries `simulated=False` — it is
hardware truth.

The ESP32 is the only device connected to the motors (via the L298N) and to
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
    """Maps duty intent onto the ESP32's L298N differential driver.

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
    """Four HC-SR04 mounts read through the ESP32 SONAR_ALL telemetry."""

    def __init__(self, link: Esp32LinkClient) -> None:
        self.link = link

    @property
    def labels(self) -> list[str]:
        return list(_LABELS)

    def scan(self) -> UltrasonicScan:
        raw = self.link.read_sonar()
        samples: dict[str, DistanceSample] = {}
        for label in _LABELS:
            dist = raw.get(label)
            samples[label] = DistanceSample(
                label=label,
                angle_deg=_ANGLES[label],
                distance_cm=dist,
                simulated=False,
                note="" if dist is not None else "no-echo",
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

    Delegates to the existing multicam pipeline rather than inventing a second
    capture path, so the runtime and `scripts/camera_roles.py` exercise the same
    identity-based selection (libcamera Id/Model, never /dev/video* numbering).

    The pipeline is opened lazily on the first grab: libcamera startup must not
    be able to stall the robot's boot or hold the serial loop. `source` is
    carried in every frame dict so a synthetic frame can never be shown as a
    live capture, and a total failure returns `ok: False` with the reason
    instead of an empty frame.
    """

    def __init__(self, vision_config: VisionConfig, mode: str) -> None:
        self.config = vision_config
        self.mode = mode
        self._pipeline = None
        self._lock = threading.Lock()

    def _ensure_pipeline(self):
        from app.perception.vision.multicam import build_multicam_pipeline

        with self._lock:
            if self._pipeline is None:
                pipeline = build_multicam_pipeline(self.config, mode=self.mode)
                pipeline.open()
                self._pipeline = pipeline
            return self._pipeline

    def grab(self) -> dict:
        try:
            pipeline = self._ensure_pipeline()
        except Exception as exc:  # noqa: BLE001 - a dead sensor is a fact to show
            return {"ok": False, "data": None, "source": "none",
                    "error": f"camera pipeline unavailable: {type(exc).__name__}: {exc}"}
        try:
            frames = pipeline.grab_role_frames()
            statuses = pipeline.status()
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "data": None, "source": "none",
                    "error": f"capture raised {type(exc).__name__}: {exc}"}
        live = {role: frame for role, frame in frames.items() if frame is not None}
        if not live:
            detail = "; ".join(
                f"{role}={status.get('state')}"
                + (f"({status['detail']})" if status.get("detail") else "")
                for role, status in statuses.items()
            )
            return {"ok": False, "data": None, "source": "none",
                    "error": f"no frame from any camera role: {detail or 'no channels'}",
                    "roles": statuses}
        simulated = all(bool(frame.simulated) for frame in live.values())
        first = next(iter(live.values()))
        return {
            "ok": True,
            "width": first.width,
            "height": first.height,
            "data": {role: frame.array for role, frame in live.items()},
            "source": "simulated" if simulated else "real",
            "simulated": simulated,
            "roles": statuses,
            "note": ("SIMULATED frames - no real camera produced one"
                     if simulated else "real frames from the wired cameras"),
        }

    def close(self) -> None:
        with self._lock:
            if self._pipeline is not None:
                try:
                    self._pipeline.close()
                except Exception:  # noqa: BLE001 - teardown is best effort
                    logger.debug("camera teardown raised", exc_info=True)
                self._pipeline = None


__all__ = [
    "BATTERY_SETTLE_S",
    "Esp32MotorDriver",
    "RealBatteryMonitor",
    "RealCamera",
    "RealUltrasonic",
]
