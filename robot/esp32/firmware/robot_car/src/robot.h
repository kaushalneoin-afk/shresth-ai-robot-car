// RobotBrain: the ESP32's safety + protocol controller.
//
// Responsibilities (all of phase-2):
//   - frame decode/encode + CRC, command/transaction-id echo in replies
//   - L298N differential drive (clamped [-100,100], brake override)
//   - Pi heartbeat watchdog: motors refuse to run unless a heartbeat is live
//   - latched e-stop (frame or physical button) until RESET
//   - obstacle e-stop (level-based) from sequential sonar readings
//   - battery critical/low fault + telemetry
//   - fault flags (STATUS) + counters (DIAG) + uptime timestamp
// No LLM or host path can bypass these: motion only ever originates from a
// decoded MOTOR frame that already passed the Pi gate, and every safety hold
// above overrides it with a hard brake.
#pragma once

#include "frame.h"
#include "hal.h"
#include "motor.h"
#include "battery.h"
#include "sonar.h"
#include "status.h"
#include "watchdog.h"

#include "../config/runtime.h"
#include "../config/wiring.h"

namespace pie {

constexpr u8 FW_VERSION_MAJOR = 2;
constexpr u8 FW_VERSION_MINOR = 1;
constexpr u8 FW_VERSION_PATCH = 0;

class RobotBrain {
public:
    RobotBrain(Hal& hal);

    // Call once at power-on before the first loop().
    void setup();

    // Advance one scheduling step. Reads the UART, applies safety, emits
    // replies. Does NOT busy-wait; the caller paces it (Arduino loop()).
    void loop();

    // Test seams --------------------------------------------------------- //
    const Stats& stats() const { return stats_; }
    bool estopLatched() const { return estop_latched_; }
    bool watchdogExpired(u32 now) const { return watchdog_.expired(now); }
    bool obstacleStopActive() const { return obstacle_stop_; }
    bool sonarFaultActive() const { return sonar_fault_; }
    i8 lastLeft() const { return driver_.left(); }
    i8 lastRight() const { return driver_.right(); }
    bool lastBraking() const { return driver_.braking(); }
    u8 statusFlags(u32 now) const;
    const HeartbeatGuard& heartbeatGuard() const { return watchdog_; }

private:
    void drainUart();
    void handleFrame(const Frame& frame);
    void applySafety(u32 now);
    void emit(FrameType type, u8 seq, const u8* payload, u8 len);
    void emitDiag(u8 seq, u8 subcommand, const char* text);

    Hal& hal_;

    u32 boot_ms_ = 0;
    u32 uptime_ms_ = 0;      // frozen once per loop
    u32 last_led_flip_ms_ = 0;
    bool led_on_ = false;

    FrameDecoder decoder_;
    HeartbeatGuard watchdog_;
    MotorDriver driver_;
    SonarManager sonar_;
    BatteryMonitor battery_;

    Stats stats_{};
    bool estop_latched_ = false;
    bool obstacle_stop_ = false;
    bool sonar_fault_ = false;
    u8 tx_seq_ = 0;
};

}  // namespace pie