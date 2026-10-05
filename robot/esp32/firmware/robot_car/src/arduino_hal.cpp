#include "arduino_hal.h"

#include <Arduino.h>

// ANALOG_WRITE_RANGE: analogWrite() on ESP32 takes 0..255.
constexpr int PWM_RANGE = 255;

namespace pie {

ArduinoHal::ArduinoHal() {
    pinMode(FW_MOTOR_ENA_PIN, OUTPUT);   // L PWM
    pinMode(FW_MOTOR_IN1_PIN, OUTPUT);   // L dir
    pinMode(FW_MOTOR_IN2_PIN, OUTPUT);   // L dir
    pinMode(FW_MOTOR_ENB_PIN, OUTPUT);   // R PWM
    pinMode(FW_MOTOR_IN3_PIN, OUTPUT);   // R dir
    pinMode(FW_MOTOR_IN4_PIN, OUTPUT);   // R dir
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
    unsigned char en = (out.channel == 'L') ? FW_MOTOR_ENA_PIN : FW_MOTOR_ENB_PIN;
    const unsigned char in1 = (out.channel == 'L') ? FW_MOTOR_IN1_PIN : FW_MOTOR_IN3_PIN;
    const unsigned char in2 = (out.channel == 'L') ? FW_MOTOR_IN2_PIN : FW_MOTOR_IN4_PIN;

    int duty = out.duty0_100 * PWM_RANGE / 100;
    switch (out.dir) {
        case MotorDir::FWD:
            digitalWrite(in1, HIGH);
            digitalWrite(in2, LOW);
            analogWrite(en, duty);
            break;
        case MotorDir::REV:
            digitalWrite(in1, LOW);
            digitalWrite(in2, HIGH);
            analogWrite(en, duty);
            break;
        case MotorDir::STOP:
        default:
            if (out.brake) {
                // Fast stop: both direction pins high, no PWM.
                digitalWrite(in1, HIGH);
                digitalWrite(in2, HIGH);
                analogWrite(en, 0);
            } else {
                // Coast: both direction pins low, no PWM.
                digitalWrite(in1, LOW);
                digitalWrite(in2, LOW);
                analogWrite(en, 0);
            }
            break;
    }
}

void ArduinoHal::motorBrakeAll() {
    MotorOut l;
    l.channel = 'L';
    l.duty0_100 = 0;
    l.dir = MotorDir::STOP;
    l.brake = true;
    MotorOut r = l;
    r.channel = 'R';
    motorSet(l);
    motorSet(r);
}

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