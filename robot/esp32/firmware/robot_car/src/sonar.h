// Sequential HC-SR04 sampling with median filtering and calibration.
//
// Only ONE sensor is ever triggered at a time (next trigger happens after the
// previous echo completes or times out). This prevents ultrasonic cross-talk
// and keeps measurements deterministic. The Pi queries the LATEST snapshot via
// SONAR_ALL -> SONAR_RESP.
//
// A snapshot therefore has THREE meanings per channel, and they are not the
// same: a number (a measured clearance), no number but a proven wire (an empty
// channel - nothing inside 400 cm), and no number ever (a sensor nobody can
// vouch for). `valid()` reports the first, `everValid()` separates it from the
// other two. The wire never carries an invented distance: an empty channel is
// published as 0xFFFF exactly as a dead one is, and the difference lives in the
// liveness latch, which the Pi derives from the same SONAR_RESP stream.
//
// Accuracy improvements (2026-11-20):
// - Median-of-3 filtering per sensor per cycle
// - Per-sensor calibration offset (mm) from configs/hardware.yaml
// - Temperature-compensated speed of sound (configurable, default 25°C)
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

// Median filter: take 3 readings, return median (rejects outliers)
constexpr u8 SONAR_MEDIAN_SAMPLES = 3;

struct SonarSnapshot {
    i16 distance[FW_SONAR_COUNT];
    bool valid[FW_SONAR_COUNT];
};

class SonarManager {
public:
    explicit SonarManager(Hal& hal);

    // Advance the scheduler: when idle and the settle window has passed,
    // take ONE measurement on the next sensor (blocking up to ~30 ms * 3).
    //
    // Invariant: tick() performs EXACTLY ONE sensor's median-filtered read.
    // Never loop retries here -- SONAR_MAX_RETRIES * SONAR_MAX_WAIT_US in a
    // single call starves RobotBrain::drainUart() and the Pi then blocks
    // forever waiting for a reply. Range and no-echo rejection belong in the
    // HAL (see ArduinoHal::measureSonarOnce).
    void tick(u32 now);

    i16 latest(u8 index) const {
        return index < FW_SONAR_COUNT ? snapshot_.distance[index] : SONAR_TIMEOUT;
    }
    bool valid(u8 index) const {
        return index < FW_SONAR_COUNT && snapshot_.valid[index];
    }
    void snapshot(SonarSnapshot& out) const { out = snapshot_; }

    // Liveness: has THIS beam completed even one echo since boot?
    //
    // `valid()` cannot answer that. An HC-SR04 pointed down an empty corridor
    // returns exactly what a cut echo wire returns - no pulse before
    // SONAR_MAX_WAIT_US expires - so "nothing out there" and "sensor is dead"
    // are the same number on the wire. One completed echo proves the whole path
    // for that channel (TRIG pin, wire, level divider, transducer, ECHO pin),
    // and every silence after it is then an out-of-range target: farther than
    // the 400 cm the HAL measures to. A channel that has NEVER echoed is still
    // unknown, and stays a fault.
    bool everValid(u8 index) const {
        return index < FW_SONAR_COUNT && ever_valid_[index];
    }

    // Staleness: has THIS beam produced a valid echo within max_age_ms?
    // A sensor that worked once but has gone silent must not authorize movement.
    bool stale(u8 index, u32 now, u32 max_age_ms) const {
        if (index >= FW_SONAR_COUNT) return true;
        return !ever_valid_[index] || (now - last_good_ms_[index]) > max_age_ms;
    }

    u8 validCount() const;
    u8 unprovenCount() const;
    u32 latestMeasMs(u32 now) const { return now - last_completed_ms_; }

    // Maximum age (ms) before a sensor reading is considered stale.
    // Sensors are sampled round-robin at ~20ms intervals, so 4 sensors = ~80ms
    // per full cycle. Anything over 500ms without a valid echo is stale.
    static constexpr u32 SONAR_STALE_MAX_AGE_MS = 500;

private:
    // Take median of 3 readings for one sensor
    i16 measureMedian(u8 index, u32 max_wait_us);

    Hal& hal_;
    SonarSnapshot snapshot_{};
    bool ever_valid_[FW_SONAR_COUNT]{};
    u32 last_good_ms_[FW_SONAR_COUNT]{};  // when each sensor last had a valid echo
    bool measuring_ = false;
    u8 next_sensor_ = 0;
    u32 next_slot_ms_ = 0;
    u32 last_completed_ms_ = 0;
    u32 sonar_cycle_timeouts_ = 0;
};

}  // namespace pie