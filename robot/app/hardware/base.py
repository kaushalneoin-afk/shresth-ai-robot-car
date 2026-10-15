"""Hardware abstraction: interfaces every backend (real and simulated) obeys.

Why this exists:
- The deterministic controller + safety gate produce *values*; only these
  backends touch devices, and the ESP32 serial backend is the only real path.
- Every backend must label its data as `simulated` or real, satisfying the
  truthfulness rule.
- Backends are swappable per operating mode (dev/simulation/hardware-test).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field


class HardwareUnavailableError(RuntimeError):
    """Raised when real hardware is required but absent or not permitted."""


class SimulatedValueMixin:
    """Marks a dataclass/sample as produced by a simulation backend."""

    simulated: bool = True


# --------------------------------------------------------------------------- #
# Samples
# --------------------------------------------------------------------------- #


@dataclass
class DistanceSample(SimulatedValueMixin):
    label: str  # front_left | front_center | front_right | rear
    angle_deg: float  # 0 = straight ahead, 180 = straight behind
    distance_cm: float | None  # None = out of range / invalid
    simulated: bool = True
    note: str = ""


@dataclass
class UltrasonicScan:
    samples: dict[str, DistanceSample] = field(default_factory=dict)
    simulated: bool = True

    def distance(self, label: str) -> float | None:
        sample = self.samples.get(label)
        return None if sample is None else sample.distance_cm

    def front_clearance_cm(self) -> float | None:
        """Minimum front distance, or None when ANY front channel is unknown.

        A dead/timeout channel is an unknown hazard, not clear space: returning
        the min of only the surviving channels would report "clear" while the
        robot is blind on that flank, and would disagree with the ESP32, which
        holds the motors unless every sonar reads valid.
        """
        vals = [
            self.distance("front_left"),
            self.distance("front_center"),
            self.distance("front_right"),
        ]
        if any(v is None for v in vals):
            return None
        return min(v for v in vals if v is not None)

    def rear_clearance_cm(self) -> float | None:
        return self.distance("rear")

    def most_open_front(self) -> str:
        """Label with the largest free distance among the three front sensors."""
        candidates = {k: self.distance(k) for k in ("front_left", "front_center", "front_right")}
        present = {k: v for k, v in candidates.items() if v is not None}
        if not present:
            return "front_center"
        return max(present, key=present.get)


@dataclass
class MotorState:
    left_duty: int = 0
    right_duty: int = 0
    brake: bool = False
    simulated: bool = True


# --------------------------------------------------------------------------- #
# Backend interfaces
# --------------------------------------------------------------------------- #


class MotorDriver(ABC):
    """Drives one two-channel (left/right) motor set.

    The safety gate holds the *only* call site that constructs commands.
    `set_duty` refuses out-of-range values — the same clamp the ESP32 applies
    independently.
    """

    @abstractmethod
    def set_duty(self, left_duty: int, right_duty: int, brake: bool = False) -> None:
        raise NotImplementedError

    @abstractmethod
    def stop(self) -> None:
        raise NotImplementedError

    @abstractmethod
    def state(self) -> MotorState:
        raise NotImplementedError


class UltrasonicArray(ABC):
    """Four HC-SR04 mounts: front-left/center/right at 45deg/0/45deg, rear at 180deg."""

    @property
    @abstractmethod
    def labels(self) -> list[str]:
        raise NotImplementedError

    @abstractmethod
    def scan(self) -> UltrasonicScan:
        raise NotImplementedError


class BatteryMonitor(ABC):
    """Voltage monitor (ESP32 ADC for real hardware)."""

    @abstractmethod
    def read_mv(self) -> int | None:
        raise NotImplementedError


class Camera(ABC):
    """Camera grabber. Real backend uses libcamera/picamera2 on the Pi."""

    @abstractmethod
    def grab(self) -> dict:
        raise NotImplementedError

    @abstractmethod
    def close(self) -> None:
        raise NotImplementedError
