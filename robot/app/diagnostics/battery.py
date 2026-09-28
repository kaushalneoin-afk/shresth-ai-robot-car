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
    def classify(cls, voltage_mv: int | None, low_mv: int, critical_mv: int) -> BatterySample:
        if voltage_mv is None:
            return cls(None, simulated=False, note="no battery monitor present")
        if voltage_mv <= critical_mv:
            return cls(voltage_mv, simulated=False, health=BatteryHealth.CRITICAL)
        if voltage_mv <= low_mv:
            return cls(voltage_mv, simulated=False, health=BatteryHealth.LOW)
        return cls(voltage_mv, simulated=False, health=BatteryHealth.OK)
