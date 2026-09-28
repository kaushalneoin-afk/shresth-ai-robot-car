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

class BatteryMonitor {
public:
    explicit BatteryMonitor(Hal& hal);

    void tick(u32 now);

    u16 mV() const { return mv_; }
    bool low() const { return mv_ > 0 && mv_ <= FW_BATTERY_LOW_MV; }
    bool critical() const {
        return mv_ > 0 && mv_ <= FW_BATTERY_CRITICAL_MV;
    }
    bool sampledYet() const { return samples_ > 0; }

private:
    Hal& hal_;
    u32 last_sample_ms_ = 0;
    u16 mv_ = 0;
    u16 samples_ = 0;
};

}  // namespace pie