// Sequential HC-SR04 sampling.
//
// Only ONE sensor is ever triggered at a time (next trigger happens after the
// previous echo completes or times out). This prevents ultrasonic cross-talk
// and keeps measurements deterministic. The Pi queries the LATEST snapshot via
// SONAR_ALL -> SONAR_RESP.
#pragma once

#include "hal.h"

#include "../config/runtime.h"
#include "../config/wiring.h"

namespace pie {

constexpr u16 SONAR_MAX_RANGE_CM = 400;
constexpr u32 SONAR_MAX_WAIT_US = 30000;  // ~400 cm round trip + margin
constexpr u32 SONAR_SETTLE_MS = 20;       // min gap between triggers
// Note SONAR_MAX_RANGE_CM is enforced in ArduinoHal::measureSonarOnce, not by
// the scheduler. SONAR_MAX_WAIT_US corresponds to ~517 cm of flight time, so
// an out-of-range echo is representable and must be rejected at the source or
// it will be reported to the Pi as a valid distance.

struct SonarSnapshot {
    i16 distance[FW_SONAR_COUNT];
    bool valid[FW_SONAR_COUNT];
};

class SonarManager {
public:
    explicit SonarManager(Hal& hal);

    // Advance the scheduler: when idle and the settle window has passed,
    // take ONE measurement on the next sensor (blocking up to ~30 ms).
    //
    // Invariant: tick() performs EXACTLY ONE blocking read. Never loop retries
    // here -- SONAR_MAX_RETRIES * SONAR_MAX_WAIT_US in a single call starves
    // RobotBrain::drainUart() and the Pi then blocks forever waiting for a
    // reply. Range and no-echo rejection belong in the HAL (see
    // ArduinoHal::measureSonarOnce).
    void tick(u32 now);

    i16 latest(u8 index) const {
        return index < FW_SONAR_COUNT ? snapshot_.distance[index] : SONAR_TIMEOUT;
    }
    bool valid(u8 index) const {
        return index < FW_SONAR_COUNT && snapshot_.valid[index];
    }
    void snapshot(SonarSnapshot& out) const { out = snapshot_; }

    u8 validCount() const;
    u32 latestMeasMs(u32 now) const { return now - last_completed_ms_; }

private:
    Hal& hal_;
    SonarSnapshot snapshot_{};
    bool measuring_ = false;
    u8 next_sensor_ = 0;
    u32 next_slot_ms_ = 0;
    u32 last_completed_ms_ = 0;
    u32 sonar_cycle_timeouts_ = 0;
};

}  // namespace pie