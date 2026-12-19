"""Battery state model and safety thresholds (2S Li-ion, mV coming from the ESP32 ADC)."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class BatteryHealth(str, Enum):
    OK = "ok"
    LOW = "low"
    CRITICAL = "critical"
    UNKNOWN = "unknown"


@dataclass
class BatterySample:
    voltage_mv: int | None
    simulated: bool
    health: BatteryHealth = BatteryHealth.UNKNOWN
    note: str = ""

    @classmethod
    def classify(cls, voltage_mv: int | None, low_mv: int, critical_mv: int, *,
                 plausible_min_mv: int | None = None,
                 plausible_max_mv: int | None = None) -> BatterySample:
        """Sort one reading into ok / low / critical / unknown.

        The plausible window is what keeps this honest on the current bench: the
        GPIO9 divider is disconnected, so the ADC reports either 0 mV or a
        floating number above the pack's own ceiling. Calling that "OK" would
        show a green battery line for a sensor that is not connected to anything,
        and calling it CRITICAL would claim the pack is empty when the sense path
        simply is not reading it. Both are lies. Outside the window the answer is
        UNKNOWN: unavailable, named, and never presented as the pack's state.
        """
        if voltage_mv is None:
            # After the sentinel went live this None means one of two things:
            # the chip answered "not measured", or there is no monitor at all.
            # Neither is a pack state, and "no battery monitor present" would
            # assert which one it was from a value that cannot tell them apart.
            return cls(None, simulated=False, note="battery unavailable: no plausible reading")
        if (plausible_min_mv is not None and voltage_mv < plausible_min_mv) or (
                plausible_max_mv is not None and voltage_mv > plausible_max_mv):
            return cls(voltage_mv, simulated=False, note=(
                f"{voltage_mv} mV is outside the plausible "
                f"{plausible_min_mv}-{plausible_max_mv} mV window: the sense path "
                f"is not reading the pack, so this is not a voltage"))
        if voltage_mv <= critical_mv:
            return cls(voltage_mv, simulated=False, health=BatteryHealth.CRITICAL)
        if voltage_mv <= low_mv:
            return cls(voltage_mv, simulated=False, health=BatteryHealth.LOW)
        return cls(voltage_mv, simulated=False, health=BatteryHealth.OK)
