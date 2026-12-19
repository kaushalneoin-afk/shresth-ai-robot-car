""" simulated/... -> mock backends used in dev & simulation modes.

Every value produced here is explicitly `simulated=True` so no one can mistake
it for hardware truth.
"""

from __future__ import annotations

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

# --------------------------------------------------------------------------- #
# Motors
# --------------------------------------------------------------------------- #


class MockMotorDriver(MotorDriver):
    """No motors; records every command and validates its range like the ESP32 would."""

    def __init__(self) -> None:
        self._state = MotorState(left_duty=0, right_duty=0, brake=False, simulated=True)
        self.history: list[dict] = []

    def set_duty(self, left_duty: int, right_duty: int, brake: bool = False) -> None:
        for duty in (left_duty, right_duty):
            if not -100 <= duty <= 100:
                raise ValueError(f"duty {duty} out of range [-100, 100]")
        self._state = MotorState(left_duty, right_duty, brake, simulated=True)
        self.history.append(
            {"left": left_duty, "right": right_duty, "brake": brake, "simulated": True}
        )

    def stop(self) -> None:
        self.set_duty(0, 0, brake=True)

    def state(self) -> MotorState:
        return self._state


# --------------------------------------------------------------------------- #
# Ultrasonic
# --------------------------------------------------------------------------- #


class MockUltrasonicArray(UltrasonicArray):
    """Deterministic ultrasonic scenario, configurable for tests/demos."""

    _LABELS = ("front_left", "front_center", "front_right", "rear")

    def __init__(
        self,
        distances_cm: dict[str, float] | None = None,
        angle_deg: dict[str, float] | None = None,
    ) -> None:
        self.distances_cm = distances_cm or {
            "front_left": 120.0,
            "front_center": 34.0,
            "front_right": 85.0,
            "rear": 200.0,
        }
        self.angle_deg = angle_deg or {
            "front_left": -45.0,
            "front_center": 0.0,
            "front_right": 45.0,
            "rear": 180.0,
        }

    @property
    def labels(self) -> list[str]:
        return list(self._LABELS)

    def scan(self) -> UltrasonicScan:
        return UltrasonicScan(
            samples={
                label: DistanceSample(
                    label=label,
                    angle_deg=self.angle_deg[label],
                    distance_cm=self.distances_cm[label],
                    simulated=True,
                    note="simulated",
                    # A scenario written at the range ceiling means "this beam
                    # sees nothing", so it gets the same sentence the real
                    # backend gets instead of one that claims a bounced echo.
                    no_target=self.distances_cm[label] == SONAR_NO_TARGET_CM,
                )
                for label in self._LABELS
            },
            simulated=True,
        )

    def set_scenario(self, distances_cm: dict[str, float]) -> None:
        self.distances_cm.update(distances_cm)


# --------------------------------------------------------------------------- #
# Battery / Camera
# --------------------------------------------------------------------------- #


class MockBatteryMonitor(BatteryMonitor):
    # A healthy 3S pack at rest, matching configs/robot.default.yaml.
    def __init__(self, voltage_mv: int = 11_800) -> None:
        self._voltage_mv = voltage_mv

    def set_voltage(self, voltage_mv: int) -> None:
        self._voltage_mv = voltage_mv

    def read_mv(self) -> int | None:
        return self._voltage_mv  # simulated value, documented as such upstream


class MockCamera(Camera):
    """No camera. Returns a synthetic, clearly-labelled frame.

    Pixels rather than `data: None` because the description path needs something
    to encode, and a simulated robot that answers "I have no frame" is testing a
    code path the real robot never takes. The frame is deterministic, carries
    `source: simulated` in every dict, and no caller may present it as a capture.
    """

    def __init__(self, width: int = 1280, height: int = 720) -> None:
        self.width, self.height = width, height

    def _pattern(self):
        import numpy as np

        x = np.linspace(0.0, 1.0, self.width, dtype=np.float32)[None, :]
        y = np.linspace(0.0, 1.0, self.height, dtype=np.float32)[:, None]
        wave = (np.sin(x * 12.0) * np.cos(y * 8.0) + 1.0) * 0.5
        gray = (32.0 + 180.0 * wave).astype(np.uint8)
        array = np.repeat(gray[..., None], 3, axis=2)
        # A bright square so a simulated detector has a stable target to find.
        array[self.height // 3:self.height // 2, self.width // 3:self.width // 2] = 255
        return array

    def grab(self) -> dict:
        return {
            "ok": True,
            "width": self.width,
            "height": self.height,
            "data": self._pattern(),
            "source": "simulated",
            "simulated": True,
            "note": "SIMULATED frame; real capture requires hardware-test mode",
        }

    def close(self) -> None:
        return None
