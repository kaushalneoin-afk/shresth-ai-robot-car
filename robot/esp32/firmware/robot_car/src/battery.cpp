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
    u16 total_mv =
        static_cast<u16>(pin_mv * static_cast<u32>(FW_BATTERY_DIVIDER_X100) / 100u);

    if (samples_ == 0) {
        mv_ = total_mv;
    } else {
        float ema = static_cast<float>(mv_) * (1.0f - BATTERY_EMA_ALPHA) +
                    static_cast<float>(total_mv) * BATTERY_EMA_ALPHA;
        mv_ = static_cast<u16>(ema + 0.5f);
    }
    ++samples_;
}

}  // namespace pie