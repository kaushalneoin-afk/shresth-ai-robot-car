#include "sonar.h"

namespace pie {

SonarManager::SonarManager(Hal& hal) : hal_(hal) {}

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
    i16 cm = hal_.measureSonarOnce(index, SONAR_MAX_WAIT_US);

    snapshot_.valid[index] = (cm >= 0);
    snapshot_.distance[index] = cm < 0 ? SONAR_TIMEOUT : cm;
    if (cm < 0) {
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

}  // namespace pie