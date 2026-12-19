// RobotBrain: the ESP32's safety + protocol controller.
//
// Responsibilities (all of phase-2):
//   - frame decode/encode + CRC, command/transaction-id echo in replies
//   - BTS7960 drive, one module per side (clamped [-100,100], brake override)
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

// 2.2.0: BATTERY_RESP gained the FW_BATTERY_UNAVAILABLE_MV sentinel, and
// MAX_FRAME_WIRE is derived from MAX_PAYLOAD - it was 64, two bytes short of the
// 66 a full payload needs, so any DIAG reply of 59 payload bytes or more wrote
// past emit()'s stack buffer. This note used to also claim the motor PWM
// frequency and resolution were now set explicitly: that change was reverted on
// the bench the same week, because analogWriteResolution() on a timer that
// cannot hold the requested frequency left the wheels still while every frame
// was ACKed. analogWrite() runs on the Arduino core's 1000 Hz / 8-bit defaults,
// and arduino_hal.cpp explains why nothing touches them. Measured on the board
// 2026-10-18: the chip answering `diag INFO` was 2.0.0 while this file said
// 2.1.0, so the version here is only evidence once it has actually been flashed.
// 2.3.0: SF_SONAR_FAULT changed from "a beam is not echoing right now" to "a
// beam has NEVER echoed since boot". An HC-SR04 with nothing in front of it
// times out exactly like one with a cut echo wire, so the old rule held every
// motor frame - and the Pi NACKed every drive - whenever a beam pointed past its
// 400 cm ceiling, which is the normal state of a robot in an open room. The
// obstacle hold, the 0xFFFF on the wire and the per-channel validity bitmap are
// all unchanged: the board still never publishes an invented distance, and a
// channel that has not proven itself is still refused.
// 2.4.0: the L298N went off this chassis and two BTS7960 modules went on, one
// per side. The motor lines are now left/right enable, RPWM and LPWM (see
// `diag PINS`, and motor_levels.h for the table), the duty rides the direction
// input instead of the enable, STOP+brake finally means a held bridge rather
// than the EN=0 coast it used to be, both enables are driven low before they are
// outputs and again in setup(), and every start is preceded by an enable-low
// pulse because over-temperature on this chip latches until the enable is
// cycled. Nothing about the wire protocol, the watchdog, the obstacle hold or
// the sonar rules changed.
constexpr u8 FW_VERSION_MAJOR = 2;
constexpr u8 FW_VERSION_MINOR = 4;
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

    // Last commanded motion direction for direction-aware obstacle stop.
    // Set on every accepted MOTOR frame (non-brake).
    enum class CmdDir : u8 { NONE = 0, FORWARD = 1, REVERSE = 2, TURN_LEFT = 3, TURN_RIGHT = 4 };
    CmdDir last_cmd_dir_ = CmdDir::NONE;
};

}  // namespace pie