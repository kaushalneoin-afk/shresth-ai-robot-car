#include "battery.h"

namespace pie {

BatteryMonitor::BatteryMonitor(Hal& hal) : hal_(hal) {}

void BatteryMonitor::tick(u32 now) {
    if (now - last_sample_ms_ < BATTERY_SAMPLE_MS) {
        return;
    }
    last_sample_ms_ = now;

    u16 raw = hal_.readBatteryAdc();
    // raw 12-bit ADC -> mV at the pin, scaled by the external divider.
    u32 pin_mv = static_cast<u32>(raw) * FW_ADC_FULLSCALE_MV / 4096u;
    u32 total_mv = pin_mv * static_cast<u32>(FW_BATTERY_DIVIDER_X100) / 100u;

    if (total_mv == 0u || total_mv >= static_cast<u32>(FW_BATTERY_UNSENSED_MV)) {
        // The sense path is not reading a pack. Keep the last real voltage if we
        // ever had one and this streak has not yet reached the limit; once it
        // has, publish the sentinel so the Pi cannot present a number it does
        // not have. A rejected sample is never fed to the smoother, so a
        // floating pin cannot drift the reported voltage toward full scale.
        ++bad_streak_;
        if (senseBroken()) {
            mv_ = FW_BATTERY_UNAVAILABLE_MV;
        }
        return;
    }
    bad_streak_ = 0;

    u16 sample = static_cast<u16>(total_mv);
    if (samples_ == 0 || unavailable()) {
        mv_ = sample;
    } else {
        float ema = static_cast<float>(mv_) * (1.0f - BATTERY_EMA_ALPHA) +
                    static_cast<float>(sample) * BATTERY_EMA_ALPHA;
        mv_ = static_cast<u16>(ema + 0.5f);
    }
    ++samples_;
}

}  // namespace pie
