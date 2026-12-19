// Host stand-in for the Arduino core. Used ONLY by the compile-check that
// builds src/arduino_hal.cpp natively (see tests/host_arduino_hal.cpp and
// test_arduino_hal_compiles_under_arduino_macros).
//
// Why this file exists: the native firmware harness compiles the firmware CORE
// with a mock HAL, so arduino_hal.cpp - the one file that actually decides what
// voltage the BTS7960 sees - was compiled for the first time on the chip. The
// first 2.4.0 build failed there on a name collision that only exists inside
// the Arduino preprocessor: LOW and HIGH are #defines, so `enum class Line`
// with a LOW/HIGH enumerator arrives at the compiler as `{0, 1, PWM}`. This
// header reproduces that environment so the defect class, not just the defect,
// is gated.
//
// Only the APIs arduino_hal.cpp calls are declared. If it starts calling
// something else, the compile tells us and the stub grows.
#pragma once

#include <cstdint>

#define LOW 0
#define HIGH 1
#define INPUT 0x0
#define OUTPUT 0x1
#define INPUT_PULLUP 0x2

unsigned long millis();
void delay(unsigned long ms);
void delayMicroseconds(unsigned int us);
void pinMode(uint8_t pin, uint8_t mode);
void digitalWrite(uint8_t pin, uint8_t value);
int digitalRead(uint8_t pin);
void analogWrite(uint8_t pin, int duty);
int analogRead(uint8_t pin);
unsigned long pulseIn(uint8_t pin, uint8_t state, unsigned long timeout_us);

struct ArduinoSerialStub {
    int available();
    int read();
    void begin(unsigned long baud);
    void write(uint8_t byte);
};

extern ArduinoSerialStub Serial;
