// piebot ESP32 firmware - hardware abstraction layer.
//
// The robot logic in src/ never touches Arduino or ESP-IDF APIs directly;
// everything goes through this narrow HAL so the exact same code runs on the
// dev host (unit tests) and on the ESP32 (robot_car.ino + arduino/arduino_hal).
#pragma once

#include <cstdint>

namespace pie {

using u8 = std::uint8_t;
using u16 = std::uint16_t;
using u32 = std::uint32_t;
using i8 = std::int8_t;
using i16 = std::int16_t;

enum class MotorDir : u8 { STOP = 0, FWD = 1, REV = 2 };

// Sonar measurement outcome.
constexpr i16 SONAR_TIMEOUT = -1;  // no echo received within the window
constexpr i16 SONAR_NOT_SCHEDULED = -2;  // no measurement in flight

// One safe %duty 0..100 command for a single BTS7960 module ("L" or "R").
// Intent only: motor_levels.h maps it onto enable/RPWM/LPWM line states.
struct MotorOut {
    char channel;
    int duty0_100;
    MotorDir dir;
    bool brake;
};

class Hal {
public:
    virtual ~Hal() = default;

    // Time base (ms since boot). Monotonic, never wraps during a run.
    virtual u32 millis() = 0;

    // UART: return -1 when no byte buffered, else 0..255.
    virtual int readUartByte() = 0;
    virtual void writeUartByte(u8 byte) = 0;

    // BTS7960 module command. duty0_100 is ALWAYS in 0..100 already.
    virtual void motorSet(const MotorOut& out) = 0;
    virtual void motorBrakeAll() = 0;

    // Take both modules' enables low. This is the only action that releases a
    // latched over-temperature shutdown, and the boot state before any command
    // has been decoded.
    virtual void motorDisableAll() = 0;

    // Blocking wait in milliseconds. Present so the latch-clear pulse is
    // testable; the host harness counts it without spending the time.
    virtual void delayMs(u32 ms) = 0;

    // Battery ADC, raw units (ESP32: 12-bit 0..4095).
    virtual u16 readBatteryAdc() = 0;

    // Single HC-SR04 measurement on one sensor index (0..FW_SONAR_COUNT-1).
    // Blocking up to max_wait_us; returns distance cm or SONAR_TIMEOUT.
    virtual i16 measureSonarOnce(u8 index, u32 max_wait_us) = 0;

    // Physical e-stop button. true = pressed (active low, pull-up).
    virtual bool readEstopButtonPressed() = 0;

    // Status LED.
    virtual void setLed(bool on) = 0;

    // Steady loop pacing helper for the Arduino build; no-op in host tests.
    virtual void spinHold() = 0;
};

}  // namespace pie