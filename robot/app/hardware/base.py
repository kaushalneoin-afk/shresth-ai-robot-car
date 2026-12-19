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

# What a HC-SR04 that works reports when its beam hits nothing at all: it never
# heard an echo inside the ESP32's 30 ms wait window, which is how far the
# firmware measures (`SONAR_MAX_RANGE_CM` in esp32 firmware src/sonar.h, the
# ceiling `UltrasonicConfig.max_range_cm` mirrors). A bare `None` cannot tell
# that apart from a cut echo wire - both are "no echo" - so this value is
# published ONLY for a channel that has already proven it can echo, and always
# with `no_target` set, so nothing downstream can call it a measured distance.
SONAR_NO_TARGET_CM = 400.0


@dataclass
class DistanceSample(SimulatedValueMixin):
    label: str  # front_left | front_center | front_right | rear
    angle_deg: float  # 0 = straight ahead, 180 = straight behind
    # None = no reading from a channel nobody has heard from yet: an unknown
    # hazard, and the gate and the ESP32 both refuse to drive on one.
    distance_cm: float | None
    simulated: bool = True
    note: str = ""
    # True when `distance_cm` is the range ceiling rather than a bounced echo:
    # the sensor is alive and this beam is simply pointing at nothing.
    no_target: bool = False


@dataclass
class UltrasonicScan:
    samples: dict[str, DistanceSample] = field(default_factory=dict)
    simulated: bool = True

    def distance(self, label: str) -> float | None:
        sample = self.samples.get(label)
        return None if sample is None else sample.distance_cm

    def no_target(self, label: str) -> bool:
        """Is this beam alive and empty (as opposed to unread)?"""
        sample = self.samples.get(label)
        return sample is not None and sample.no_target

    def front_clearance_cm(self) -> float | None:
        """Minimum front distance, or None when a front channel is unproven.

        An empty beam from a sensor that has echoed at least once since the port
        opened contributes `SONAR_NO_TARGET_CM`: "nothing inside 400 cm" is the
        widest clearance the array can honestly claim, not a gap in knowledge. A
        channel that has never answered is still None, and None is still an
        unknown hazard - the same rule the ESP32 applies before it will move a
        wheel.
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
