#include "sonar.h"

#include <algorithm>

namespace pie {

// Temperature-compensated speed of sound: v = 331.3 + 0.606 * T (m/s)
// Default 25°C = 346.45 m/s. Configurable via FW_SONAR_TEMP_C in runtime.h.
#ifndef FW_SONAR_TEMP_C
#define FW_SONAR_TEMP_C 25
#endif
constexpr float SONAR_SPEED_OF_SOUND_MS = 331.3f + 0.606f * FW_SONAR_TEMP_C;  // m/s
constexpr float SONAR_US_PER_CM = 10000.0f / (SONAR_SPEED_OF_SOUND_MS * 2.0f);  // us per cm (round trip)

// Per-sensor calibration offsets in mm (from FW_SONAR_CALIB_OFFSETS_MM in runtime.h)
#ifndef FW_SONAR_CALIB_OFFSETS_MM
#define FW_SONAR_CALIB_OFFSETS_MM {0, 0, 0, 0}
#endif
constexpr int16_t SONAR_CALIB_OFFSETS_MM[FW_SONAR_COUNT] = FW_SONAR_CALIB_OFFSETS_MM;

SonarManager::SonarManager(Hal& hal) : hal_(hal) {}

i16 SonarManager::measureMedian(u8 index, u32 max_wait_us) {
    i16 samples[SONAR_MEDIAN_SAMPLES];
    u8 valid_count = 0;

    for (u8 i = 0; i < SONAR_MEDIAN_SAMPLES; ++i) {
        i16 cm = hal_.measureSonarOnce(index, max_wait_us);
        if (cm >= 0) {
            samples[valid_count++] = cm;
        }
        // Small delay between rapid samples to avoid sensor ringing
        if (i < SONAR_MEDIAN_SAMPLES - 1) {
            hal_.delayMs(5);
        }
    }

    if (valid_count == 0) {
        return SONAR_TIMEOUT;
    }

    // Sort and return median
    std::sort(samples, samples + valid_count);
    i16 median_cm = samples[valid_count / 2];

    // Apply per-sensor calibration offset (mm -> cm with rounding)
    int16_t offset_cm = (SONAR_CALIB_OFFSETS_MM[index] + 5) / 10;  // mm -> cm, rounded
    int16_t calibrated = median_cm + offset_cm;

    // Clamp to valid range
    if (calibrated < 0) calibrated = 0;
    if (calibrated > SONAR_MAX_RANGE_CM) calibrated = SONAR_MAX_RANGE_CM;

    return calibrated;
}

void SonarManager::tick(u32 now) {
    if (measuring_) {
        return;  // a measurement is already in flight; the loop calls us again
    }
    if (now < next_slot_ms_) {
        return;  // settle window
    }

    // Fire one sensor at a time; advance only after this call completes.
    measuring_ = true;
    u8 index = next_sensor_;
    i16 cm = measureMedian(index, SONAR_MAX_WAIT_US);

    snapshot_.valid[index] = (cm >= 0);
    snapshot_.distance[index] = cm < 0 ? SONAR_TIMEOUT : cm;
    if (cm >= 0) {
        // Latch once and it stays latched for the rest of the boot: this channel
        // has demonstrably produced an echo, so later silences are open space.
        ever_valid_[index] = true;
        last_good_ms_[index] = now;  // track when this channel last reported valid
    } else {
        ++sonar_cycle_timeouts_;
    }
    last_completed_ms_ = now;
    next_slot_ms_ = now + SONAR_SETTLE_MS;
    next_sensor_ = static_cast<u8>((index + 1) % FW_SONAR_COUNT);
    measuring_ = false;
}

u8 SonarManager::validCount() const {
    u8 count = 0;
    for (u8 i = 0; i < FW_SONAR_COUNT; ++i) {
        if (snapshot_.valid[i]) {
            ++count;
        }
    }
    return count;
}

u8 SonarManager::unprovenCount() const {
    u8 count = 0;
    for (u8 i = 0; i < FW_SONAR_COUNT; ++i) {
        if (!ever_valid_[i]) {
            ++count;
        }
    }
    return count;
}

}  // namespace pie