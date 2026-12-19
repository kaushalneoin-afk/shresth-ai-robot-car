// Battery telemetry: periodic ADC sampling, EMA smoothing, mV conversion.
//
// The ADC wiring (divider ratio) and full-scale are calibration constants in
// config/runtime.h and are UNVERIFIED until a multimeter check is recorded in
// docs/HARDWARE_BASELINE.md.
#pragma once

#include "hal.h"

#include "../config/runtime.h"

namespace pie {

constexpr u32 BATTERY_SAMPLE_MS = 100;
constexpr float BATTERY_EMA_ALPHA = 0.2f;
constexpr u8 BATTERY_BAD_LIMIT = 3;

// The pack behind this divider can only produce a bounded pin voltage. Two
// answers cannot come from the pack at all:
//   * 0 mV                      - the pin is not being driven (divider removed,
//                                 wire off, or nothing sampled yet), and
//   * >= FW_BATTERY_UNSENSED_MV - the pin is at the ADC's own rail. Through the
//                                 4.03:1 divider that is 3300 x 4.03 = 13299 mV,
//                                 which a full 3S pack (12.6 V) cannot reach, so
//                                 it only happens when the divider is missing.
//                                 Set this below the rail or a healthy pack reads
//                                 as unmeasured - which is exactly what the old
//                                 2S-era 9000 did from 2026-10-22 onwards.
// Both mean "the sense path is not reading the battery", and the chip says so
// with FW_BATTERY_UNAVAILABLE_MV instead of inventing a voltage.
//
// A low-but-plausible number deliberately STAYS a real reading: a genuinely
// flat pack must keep tripping low()/critical(). Relabelling it as
// "unmeasured" would turn a discharged battery into permission to run.
class BatteryMonitor {
public:
    explicit BatteryMonitor(Hal& hal);

    void tick(u32 now);

    u16 mV() const { return mv_; }
    bool unavailable() const { return mv_ == FW_BATTERY_UNAVAILABLE_MV; }
    bool low() const { return !unavailable() && mv_ > 0 && mv_ <= FW_BATTERY_LOW_MV; }
    bool critical() const {
        return !unavailable() && mv_ > 0 && mv_ <= FW_BATTERY_CRITICAL_MV;
    }
    bool sampledYet() const { return samples_ > 0; }
    // Consecutive samples the sense path could not resolve. Reaching the limit
    // is what flips the report to the sentinel, so one ADC blip cannot make the
    // Pi lose sight of a pack it is reading correctly.
    bool senseBroken() const { return bad_streak_ >= BATTERY_BAD_LIMIT; }

private:
    Hal& hal_;
    u32 last_sample_ms_ = 0;
    // "Not measured" at boot: until the first plausible sample the chip does not
    // know the pack, and 0 would be shown to the Pi as a voltage.
    u16 mv_ = FW_BATTERY_UNAVAILABLE_MV;
    u16 samples_ = 0;
    u8 bad_streak_ = 0;
};

}  // namespace pie
