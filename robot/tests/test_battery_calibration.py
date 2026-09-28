"""Battery ADC calibration tests.

Mirrors the firmware formula exactly (battery.cpp):

    pin_mv     = (raw * FW_ADC_FULLSCALE_MV) / 4096      (u32 integer math)
    battery_mv = (pin_mv * FW_BATTERY_DIVIDER_X100) / 100 (u32 integer math)

Bench divider for the 2S pack: 1k ohm upper + 330 ohm lower.
Actual ratio = (1000 + 330) / 330 = 4.0303... -> divider_x100 = 403.
"""

from app.config.loader import load_hardware_config

FULL_SCALE_MV = 3300
DIVIDER_X100 = 403
LOW_MV = 6600
CRITICAL_MV = 6200


def firmware_battery_mv(raw: int, full_scale_mv: int = FULL_SCALE_MV,
                        divider_x100: int = DIVIDER_X100) -> int:
    """Port of battery.cpp:15-17 to Python (same integer truncation)."""
    pin_mv = (raw * full_scale_mv) // 4096
    return (pin_mv * divider_x100) // 100


def is_critical(mv: int, critical_mv: int = CRITICAL_MV) -> bool:
    """Port of BatteryMonitor::critical() (battery.h): mv > 0 and <= threshold."""
    return mv > 0 and mv <= critical_mv


def is_low(mv: int, low_mv: int = LOW_MV) -> bool:
    """Port of BatteryMonitor::low() (battery.h): mv > 0 and <= threshold."""
    return mv > 0 and mv <= low_mv


def test_config_divider_matches_bench_resistors():
    hw = load_hardware_config()
    d = hw.controller.battery_divider_x100
    ratio = (1000 + 330) / 330
    assert round(ratio * 100) == 403
    assert d == 403
    assert hw.controller.battery_adc_pin == 9


def test_midpoint_voltage_stays_inside_adc_range():
    # Battery 6.2..8.4 V -> midpoint 6.2*0.248=1.54 .. 8.4*0.248=2.08 V.
    for battery_mv in (6200, 7400, 8400):
        pin_mv = int(battery_mv / 4.0303)
        assert 0 < pin_mv <= FULL_SCALE_MV


def test_raw_0_reports_zero_and_not_critical():
    mv = firmware_battery_mv(0)
    assert mv == 0
    assert not is_critical(mv)
    assert not is_low(mv)


def test_raw_2048_divider_403():
    mv = firmware_battery_mv(2048)
    assert mv == 6649
    assert not is_critical(mv)
    assert not is_low(mv)  # above LOW threshold (6600)


def test_raw_4095_saturated_reading():
    mv = firmware_battery_mv(4095)
    assert mv == 13294  # pin at full scale -> battery 4.03x; flags nothing


def test_old_divider_200_would_have_misread_saturation():
    # Retro-check: divider 200 at raw=4095 -> 6598 mV (LOW), masking a real
    # battery far above full voltage; 403 is the correct conversion.
    mv_old = firmware_battery_mv(4095, divider_x100=200)
    assert mv_old == 6598
