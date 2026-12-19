// Native compile-and-run check of src/arduino_hal.cpp - the file that turns a
// MotorOut into the six GPIO levels the two BTS7960 modules actually receive.
//
// This TU is compiled with -I tests so `#include <Arduino.h>` inside
// arduino_hal.cpp picks up tests/Arduino.h, whose LOW/HIGH/OUTPUT #defines are
// the whole point: they reproduce the Arduino preprocessor, which is the only
// place the name-collision class of defect (a `Line::LOW` enumerator eaten by
// `#define LOW 0`) can appear. Everything is then asserted as raw pin levels,
// so what is checked is the electrical outcome, not a description of it.
#include "../src/arduino_hal.h"

// Same relative position as in arduino_hal.cpp: the macros are live below it.
#include "Arduino.h"

#include <cstdio>
#include <cstring>

#include "../config/runtime.h"
#include "../config/wiring.h"

// ---------------------------------------------------------------------------
// Arduino stub: records every pin write in order.
// ---------------------------------------------------------------------------

namespace {

constexpr int kPinCount = 64;

struct PinState {
    int digital = -1;
    int analog = -1;
    int mode = -1;
};

PinState g_pins[kPinCount];

enum OpKind : char { kDigital = 'D', kMode = 'M', kAnalog = 'A' };

struct Op {
    char kind;
    int pin;
    int value;
};

constexpr int kMaxOps = 192;
Op g_ops[kMaxOps];
int g_op_count = 0;

void record(char kind, int pin, int value) {
    if (g_op_count < kMaxOps) {
        g_ops[g_op_count++] = Op{kind, pin, value};
    }
    if (pin >= 0 && pin < kPinCount) {
        if (kind == kDigital) {
            g_pins[pin].digital = value;
        } else if (kind == kAnalog) {
            g_pins[pin].analog = value;
        } else {
            g_pins[pin].mode = value;
        }
    }
}

int failures = 0;

void check(bool ok, const char* what) {
    if (!ok) {
        ++failures;
        std::printf("FAIL  %s\n", what);
    }
}

void reset_recorder() {
    for (int i = 0; i < kPinCount; ++i) {
        g_pins[i] = PinState{};
    }
    g_op_count = 0;
    std::memset(g_ops, 0, sizeof(g_ops));
}

}  // namespace

unsigned long millis() { return 0; }
void delay(unsigned long ms) { (void)ms; }
void delayMicroseconds(unsigned int us) { (void)us; }
void pinMode(uint8_t pin, uint8_t mode) { record(kMode, pin, mode); }
void digitalWrite(uint8_t pin, uint8_t value) { record(kDigital, pin, value); }
int digitalRead(uint8_t pin) {
    return pin >= 0 && pin < kPinCount && g_pins[pin].digital == LOW ? LOW : HIGH;
}
void analogWrite(uint8_t pin, int duty) { record(kAnalog, pin, duty); }
int analogRead(uint8_t pin) { (void)pin; return 0; }
unsigned long pulseIn(uint8_t pin, uint8_t state, unsigned long timeout_us) {
    (void)pin;
    (void)state;
    (void)timeout_us;
    return 0;
}

ArduinoSerialStub Serial;

int ArduinoSerialStub::available() { return -1; }
int ArduinoSerialStub::read() { return -1; }
void ArduinoSerialStub::begin(unsigned long baud) { (void)baud; }
void ArduinoSerialStub::write(uint8_t byte) { (void)byte; }

// ---------------------------------------------------------------------------
// Checks
// ---------------------------------------------------------------------------

namespace {

// The same 8-bit range arduino_hal.cpp assumes for analogWrite(). Stated here
// independently: if the core's default ever moves, the duty assertions below
// stop matching and this file says so, instead of the bench discovering it.
constexpr int kPwmMax = 255;

int expected_level(int duty0_100) { return duty0_100 * kPwmMax / 100; }

constexpr int kMotorPinCount = 6;
const int kMotorPins[kMotorPinCount] = {FW_LEFT_EN_PIN,  FW_LEFT_RPWM_PIN,  FW_LEFT_LPWM_PIN,
                                        FW_RIGHT_EN_PIN, FW_RIGHT_RPWM_PIN, FW_RIGHT_LPWM_PIN};

bool is_motor_pin(int pin) {
    for (int motor_pin : kMotorPins) {
        if (pin == motor_pin) {
            return true;
        }
    }
    return false;
}

// How many of the six ops starting at `phase` target `pin`.
int pin_ops(int phase, int pin) {
    int count = 0;
    for (int i = phase; i < phase + kMotorPinCount; ++i) {
        if (g_ops[i].pin == pin) {
            ++count;
        }
    }
    return count;
}

// Boot contract: every motor line is held LOW before any of them becomes an
// output. A BTS7960 enable that floats is a module that can conduct before the
// firmware has decoded a command, so this is asserted as an ORDER, not just as
// an end state - the two halves of the loop in the constructor are the rule.
void check_boot_low_before_output() {
    check(g_op_count >= 2 * kMotorPinCount, "constructor records both pin phases");

    bool low_first = true;
    bool mode_second = true;
    for (int i = 0; i < kMotorPinCount; ++i) {
        low_first = low_first && g_ops[i].kind == kDigital && g_ops[i].value == LOW &&
                    is_motor_pin(g_ops[i].pin);
        mode_second = mode_second && g_ops[kMotorPinCount + i].kind == kMode &&
                      g_ops[kMotorPinCount + i].value == OUTPUT &&
                      is_motor_pin(g_ops[kMotorPinCount + i].pin);
    }
    check(low_first, "all six motor lines written LOW before any pinMode");
    check(mode_second, "all six motor lines then set OUTPUT");
    for (int pin : kMotorPins) {
        // Six writes that all landed on one pin would satisfy the two checks
        // above, so each line has to appear in each phase exactly once.
        check(pin_ops(0, pin) == 1, "each motor pin is pulled low exactly once");
        check(pin_ops(kMotorPinCount, pin) == 1, "each motor pin is set OUTPUT exactly once");
    }
}

void check_forward() {
    pie::ArduinoHal hal;
    hal.motorSet(pie::MotorOut{'L', 60, pie::MotorDir::FWD, false});
    check(g_pins[FW_LEFT_EN_PIN].digital == HIGH, "forward raises the left enable");
    check(g_pins[FW_LEFT_RPWM_PIN].analog == expected_level(60),
          "forward puts the duty on left RPWM");
    check(g_pins[FW_LEFT_LPWM_PIN].analog == 0, "forward holds left LPWM low");
    check(g_pins[FW_LEFT_EN_PIN].analog == -1, "the enable never carries a duty");
}

void check_reverse() {
    pie::ArduinoHal hal;
    hal.motorSet(pie::MotorOut{'R', 40, pie::MotorDir::REV, false});
    check(g_pins[FW_RIGHT_EN_PIN].digital == HIGH, "reverse raises the right enable");
    check(g_pins[FW_RIGHT_RPWM_PIN].analog == 0, "reverse holds right RPWM low");
    check(g_pins[FW_RIGHT_LPWM_PIN].analog == expected_level(40),
          "reverse puts the duty on right LPWM");
}

void check_full_duty_ceiling() {
    pie::ArduinoHal hal;
    hal.motorSet(pie::MotorOut{'L', 100, pie::MotorDir::FWD, false});
    check(g_pins[FW_LEFT_RPWM_PIN].analog == kPwmMax, "duty 100 saturates the line to full high");
}

void check_coast_vs_brake() {
    pie::ArduinoHal hal;
    hal.motorSet(pie::MotorOut{'L', 0, pie::MotorDir::STOP, false});
    check(g_pins[FW_LEFT_EN_PIN].digital == HIGH, "coast still holds the enable high");
    check(g_pins[FW_LEFT_RPWM_PIN].analog == 0 && g_pins[FW_LEFT_LPWM_PIN].analog == 0,
          "coast leaves both direction lines low - the wheels freewheel");

    hal.motorBrakeAll();
    check(g_pins[FW_LEFT_EN_PIN].digital == HIGH && g_pins[FW_RIGHT_EN_PIN].digital == HIGH,
          "brake keeps both enables high");
    check(g_pins[FW_LEFT_RPWM_PIN].analog == kPwmMax && g_pins[FW_LEFT_LPWM_PIN].analog == kPwmMax,
          "brake drives both left direction lines high (slow decay)");
    check(g_pins[FW_RIGHT_RPWM_PIN].analog == kPwmMax &&
              g_pins[FW_RIGHT_LPWM_PIN].analog == kPwmMax,
          "brake drives both right direction lines high (slow decay)");
}

void check_disable_all_is_unarmed() {
    pie::ArduinoHal hal;
    hal.motorBrakeAll();
    hal.motorDisableAll();
    check(g_pins[FW_LEFT_EN_PIN].digital == LOW && g_pins[FW_RIGHT_EN_PIN].digital == LOW,
          "disable drops both enables - the only state that releases a latched fault");
    check(g_pins[FW_LEFT_RPWM_PIN].analog == 0 && g_pins[FW_LEFT_LPWM_PIN].analog == 0 &&
              g_pins[FW_RIGHT_RPWM_PIN].analog == 0 && g_pins[FW_RIGHT_LPWM_PIN].analog == 0,
          "disable parks all four direction lines so a re-arm cannot inherit a duty");
}

}  // namespace

int main() {
    reset_recorder();
    {
        pie::ArduinoHal hal;
        check_boot_low_before_output();
        check_forward();
        check_reverse();
        check_full_duty_ceiling();
        check_coast_vs_brake();
    }
    reset_recorder();
    check_disable_all_is_unarmed();

    if (failures == 0) {
        std::printf("ALL_ARDUINO_HAL_CHECKS_PASS\n");
        return 0;
    }
    std::printf("ARDUINO_HAL_FAILURES=%d\n", failures);
    return 1;
}
