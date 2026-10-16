"""Backends for a robot whose drive system is not present.

These exist for `vision-only` mode: the Pi has real cameras, a real microphone
and a working AI stack, but no ESP32 is attached, so there is nothing to command
and nothing to read. The alternative - reusing the simulation backends - would
put invented battery voltages and fake sonar distances in front of an operator
who cannot tell them apart from chip readings, which AGENTS.md rule 2 forbids.

So every class here answers in one of two ways: *refuse*, or *report unknown*.
None of them ever produce a plausible number, and none of them pretend a chip
answered. `simulated=False` throughout, because "simulated" would claim the
mock backend is running when the truth is that the device is absent.
"""

from __future__ import annotations

from app.hardware.base import (
    BatteryMonitor,
    HardwareUnavailableError,
    MotorDriver,
    MotorState,
    UltrasonicArray,
    UltrasonicScan,
)

# One sentence, used everywhere, so a log line, a refusal and the screen all say
# the same thing about why the chassis cannot move.
MOTION_DISABLED_REASON = ("ESP32 not connected: vision-only mode has no motor "
                          "link, so motion is unavailable rather than refused by "
                          "a safety check")


class MotionDisabledError(HardwareUnavailableError):
    """Raised when a drive-system call is attempted with no controller present."""


class DisabledMotorDriver(MotorDriver):
    """A motor backend that cannot drive, and says so instead of faking it.

    `stop()` is the one tolerant call: shutdown paths, the watchdog and the
    touchscreen all halt first, and a halt on a chassis with no controller is
    already satisfied - it must not raise its way into a crash loop.
    """

    name = "disabled-motor"

    def set_duty(self, left_duty: int, right_duty: int, brake: bool = False) -> None:
        raise MotionDisabledError(MOTION_DISABLED_REASON)

    def stop(self) -> None:
        return None

    def state(self) -> MotorState:
        raise MotionDisabledError(
            f"no motor state available. {MOTION_DISABLED_REASON}"
        )


class DisabledUltrasonicArray(UltrasonicArray):
    """Sonar that reports *no channels*, not zero centimetres.

    An empty scan makes `front_clearance_cm()` return None, which the safety
    context already treats as "unknown hazard, do not move" rather than clear
    space. That is the honest shape of a missing sensor.
    """

    name = "disabled-ultrasonic"

    @property
    def labels(self) -> list[str]:
        return []

    def scan(self) -> UltrasonicScan:
        return UltrasonicScan(samples={}, simulated=False)


class DisabledBatteryMonitor(BatteryMonitor):
    """No ADC, no link, therefore no voltage - reported as None."""

    name = "disabled-battery"

    def read_mv(self) -> int | None:
        return None
