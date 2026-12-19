"""Battery ADC calibration tests.

Mirrors the firmware formula exactly (battery.cpp):

    pin_mv     = (raw * FW_ADC_FULLSCALE_MV) / 4096      (u32 integer math)
    battery_mv = (pin_mv * FW_BATTERY_DIVIDER_X100) / 100 (u32 integer math)

Bench divider for the 2S pack: 1k ohm upper + 330 ohm lower.
Actual ratio = (1000 + 330) / 330 = 4.0303... -> divider_x100 = 403.
"""

from app.config.loader import load_hardware_config, load_robot_config
from app.diagnostics.battery import BatteryHealth, BatterySample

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


# --------------------------------------------------------------------------- #
# The Pi-side verdict for those same numbers, with the divider DISCONNECTED
# (the bench state measured 2026-10-18: nothing is wired to GPIO9).
# --------------------------------------------------------------------------- #


def _classify(mv):
    cfg = load_robot_config().battery
    return BatterySample.classify(
        mv, cfg.low_voltage_mv, cfg.critical_voltage_mv,
        plausible_min_mv=cfg.plausible_min_mv, plausible_max_mv=cfg.plausible_max_mv)


def test_a_floating_pin_is_not_reported_as_a_charged_pack():
    # raw=4095 through the 403 divider is 13294 mV. Above the window, so the
    # answer is "not measured" rather than a green 8.4 V line.
    sample = _classify(firmware_battery_mv(4095))
    assert sample.health is BatteryHealth.UNKNOWN
    assert "not a voltage" in sample.note


def test_a_groundedReader_is_not_reported_as_an_empty_pack():
    sample = _classify(firmware_battery_mv(0))
    assert sample.health is BatteryHealth.UNKNOWN
    assert sample.voltage_mv == 0  # the number is kept, the verdict is not


def test_a_real_pack_voltage_still_gets_a_real_verdict():
    for mv in (6_500, 6_000, 7_800):
        assert _classify(mv).health is not BatteryHealth.UNKNOWN


def test_no_reading_says_so_instead_of_naming_a_cause():
    # Once the firmware sentinel went live, None stopped meaning only "there is
    # no monitor" - it also means "the chip answered and the sense path is not
    # reading the pack". The note must not claim to know which.
    sample = _classify(None)
    assert sample.health is BatteryHealth.UNKNOWN
    assert sample.voltage_mv is None
    assert "unavailable" in sample.note
    assert "monitor" not in sample.note


def test_the_window_is_wider_than_the_protection_thresholds():
    # A guard that flagged a genuinely flat pack as "unmeasured" would hide a
    # real fault behind a diagnostic. The window must bracket both thresholds.
    cfg = load_robot_config().battery
    assert cfg.plausible_min_mv < cfg.critical_voltage_mv
    assert cfg.plausible_max_mv > cfg.full_voltage_mv


def test_the_window_spans_a_2s_pack_measured_by_the_multimeter():
    cfg = load_robot_config().battery
    for mv in (6_200, 7_400, 8_400):
        assert cfg.plausible_min_mv <= mv <= cfg.plausible_max_mv

