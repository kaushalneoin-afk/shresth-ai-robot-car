#include "arduino_hal.h"

#include <Arduino.h>

#include "../config/runtime.h"
#include "motor_levels.h"

// ANALOG_WRITE_RANGE: analogWrite() on ESP32 takes 0..255.
constexpr int PWM_RANGE_BITS = 8;
constexpr int PWM_RANGE = (1 << PWM_RANGE_BITS) - 1;

namespace pie {

namespace {

struct ModulePins {
    unsigned char en;
    unsigned char rpwm;
    unsigned char lpwm;
};

// 'L' and 'R' are chassis sides, and after the 2026-11 swap each side is one
// BTS7960 module. Any channel other than 'L' is the right module: MotorOut is
// built in motor.cpp from a fixed pair, so there is no third case to handle.
ModulePins pinsFor(char channel) {
    if (channel == 'L') {
        return ModulePins{FW_LEFT_EN_PIN, FW_LEFT_RPWM_PIN, FW_LEFT_LPWM_PIN};
    }
    return ModulePins{FW_RIGHT_EN_PIN, FW_RIGHT_RPWM_PIN, FW_RIGHT_LPWM_PIN};
}

// All three lines are actuated the same way: as a duty on the LEDC channel the
// core attaches to the pin. 0 is a held low and PWM_RANGE a held high, so the
// brake state's "both direction lines HIGH" is written with the same call that
// carries the moving duty. Mixing digitalWrite() into a pin analogWrite() has
// already attached to a timer is not documented to win, and the brake needs
// exactly that transition after a run, so there is one write path and it is
// this one.
void writeLine(unsigned char pin, Line line, int duty0_100) {
    int level = 0;
    switch (line) {
        case Line::High:
            level = PWM_RANGE;
            break;
        case Line::Low:
            level = 0;
            break;
        case Line::Pwm:
            level = duty0_100 * PWM_RANGE / 100;
            break;
    }
    analogWrite(pin, level);
}

void writeModule(const ModulePins& pins, const ModuleLevels& levels) {
    digitalWrite(pins.en, levels.enable ? HIGH : LOW);
    if (!levels.enable) {
        // Unarmed: park both direction lines low so a re-arm can never inherit
        // a duty from before the fault. The bridge ignores them while EN is
        // down, but "ignores" is not a reason to leave a line high.
        analogWrite(pins.rpwm, 0);
        analogWrite(pins.lpwm, 0);
        return;
    }
    writeLine(pins.rpwm, levels.rpwm, levels.duty0_100);
    writeLine(pins.lpwm, levels.lpwm, levels.duty0_100);
}

}  // namespace

ArduinoHal::ArduinoHal() {
    // Drive every motor line LOW *before* it becomes an output, so the pin is
    // already low at the instant its output driver enables. The other order
    // leaves the enable floating for a moment at power-on, and a floating
    // BTS7960 R_EN/L_EN is a module that may conduct before firmware is ready
    // to say what it should drive - the same class as this bench's recorded
    // "motors run on connecting GPIO9" anomaly (docs/HARDWARE_BASELINE.md).
    const unsigned char motor_pins[6] = {
        FW_LEFT_EN_PIN,  FW_LEFT_RPWM_PIN,  FW_LEFT_LPWM_PIN,
        FW_RIGHT_EN_PIN, FW_RIGHT_RPWM_PIN, FW_RIGHT_LPWM_PIN};
    for (unsigned char pin : motor_pins) {
        digitalWrite(pin, LOW);
    }
    for (unsigned char pin : motor_pins) {
        pinMode(pin, OUTPUT);
    }

    // Deliberately NO analogWriteFrequency()/analogWriteResolution() calls.
    // They were added here once and the wheels stopped turning: the core
    // refuses a resolution change for a pin whose timer cannot hold it, and
    // errors with "analogWrite resolution cant be set due to selected
    // frequency". Measured on the bench after that change: motor frames
    // accepted, zero NACKs, and no rotation.
    // esp32:esp32 3.3.11 already defaults analogWrite() to 1000 Hz and 8 bit
    // (verified in cores/esp32/esp32-hal-ledc.c), which is exactly what
    // PWM_RANGE and `diag WATCHDOG_CFG` report -- so stating the default was
    // risk with no upside. The BTS7960 accepts up to 25 kHz, so the default is
    // comfortably inside what the module wants; raising it is a bench
    // experiment, not part of this swap.
    pinMode(FW_STATUS_LED_PIN, OUTPUT);
    pinMode(FW_ESTOP_BUTTON_PIN, INPUT_PULLUP);  // active low

    // HC-SR04 pairs: TRIG = OUTPUT (idle LOW), ECHO = INPUT. ECHO must stay
    // behind a 5V->3.3V divider; never connect raw 5V to these GPIOs.
    pinMode(FW_SONAR_TRIG_0, OUTPUT);
    pinMode(FW_SONAR_TRIG_1, OUTPUT);
    pinMode(FW_SONAR_TRIG_2, OUTPUT);
    pinMode(FW_SONAR_TRIG_3, OUTPUT);
    pinMode(FW_SONAR_ECHO_0, INPUT);
    pinMode(FW_SONAR_ECHO_1, INPUT);
    pinMode(FW_SONAR_ECHO_2, INPUT);
    pinMode(FW_SONAR_ECHO_3, INPUT);
    digitalWrite(FW_SONAR_TRIG_0, LOW);
    digitalWrite(FW_SONAR_TRIG_1, LOW);
    digitalWrite(FW_SONAR_TRIG_2, LOW);
    digitalWrite(FW_SONAR_TRIG_3, LOW);
}

u32 ArduinoHal::millis() { return ::millis(); }

int ArduinoHal::readUartByte() { return Serial.available() ? Serial.read() : -1; }

void ArduinoHal::writeUartByte(u8 byte) { Serial.write(byte); }

void ArduinoHal::motorSet(const MotorOut& out) {
    writeModule(pinsFor(out.channel), levelsFor(out));
}

void ArduinoHal::motorBrakeAll() {
    MotorOut out;
    out.channel = 'L';
    out.duty0_100 = 0;
    out.dir = MotorDir::STOP;
    out.brake = true;
    motorSet(out);
    out.channel = 'R';
    motorSet(out);
}

void ArduinoHal::motorDisableAll() {
    const ModuleLevels disabled = levelsDisabled();
    writeModule(pinsFor('L'), disabled);
    writeModule(pinsFor('R'), disabled);
}

void ArduinoHal::delayMs(u32 ms) { ::delay(ms); }

u16 ArduinoHal::readBatteryAdc() { return static_cast<u16>(analogRead(FW_BATTERY_ADC_PIN)); }

i16 ArduinoHal::measureSonarOnce(u8 index, u32 max_wait_us) {
    const unsigned char trig_pins[FW_SONAR_COUNT] = {
        FW_SONAR_TRIG_0, FW_SONAR_TRIG_1, FW_SONAR_TRIG_2, FW_SONAR_TRIG_3};
    const unsigned char echo_pins[FW_SONAR_COUNT] = {
        FW_SONAR_ECHO_0, FW_SONAR_ECHO_1, FW_SONAR_ECHO_2, FW_SONAR_ECHO_3};
    if (index >= FW_SONAR_COUNT) {
        return SONAR_TIMEOUT;
    }
    const unsigned char trig = trig_pins[index];
    const unsigned char echo = echo_pins[index];

    digitalWrite(trig, LOW);
    delayMicroseconds(2);
    digitalWrite(trig, HIGH);
    delayMicroseconds(10);
    digitalWrite(trig, LOW);
    digitalWrite(echo, LOW);  // ensure clean edge before pulseIn

    unsigned long us = pulseIn(echo, HIGH, max_wait_us);
    if (us == 0) {
        return SONAR_TIMEOUT;
    }
    // Speed of sound ~343 m/s: cm = us / 58.
    const i16 cm = static_cast<i16>((us + 29) / 58);
    // Enforce the module's usable range HERE, at the single measurement choke
    // point. SONAR_MAX_WAIT_US spans ~517 cm of flight time, so a stray late
    // echo is physically representable; without this check a 439 cm reading was
    // published as a valid distance and fed straight into navigation.
    //
    // Rejecting here (rather than retrying in the scheduler) is deliberate:
    // this adds NO extra blocking reads, so it cannot starve the main loop or
    // delay a UART reply. The trade-off is that a glitched channel stays
    // invalid for that one sample instead of being retried -- the existing
    // fail-closed rule already handles that safely, and a fresh reading
    // arrives on the next sensor slot.
    if (cm < 0 || cm > static_cast<i16>(SONAR_MAX_RANGE_CM)) {
        return SONAR_TIMEOUT;
    }
    return cm;
}

bool ArduinoHal::readEstopButtonPressed() {
    return digitalRead(FW_ESTOP_BUTTON_PIN) == LOW;  // active low, pull-up
}

void ArduinoHal::setLed(bool on) { digitalWrite(FW_STATUS_LED_PIN, on ? HIGH : LOW); }

void ArduinoHal::spinHold() { delay(1); }

}  // namespace pie
