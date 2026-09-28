// piebot ESP32 firmware entry point.
//
// The robot logic lives in src/ and is fully host-testable; this sketch only
// wires the Arduino HAL + Serial to the RobotBrain.
//
// Bench/flash lifecycle (see docs/ESP32_FIRMWARE.md):
//   1. bench test on a stand (motors lifted) is MANDATORY before any wheeled run.
//   2. Never move the robot until the Pi heartbeats, e-stop, and watchdog
//      checks in docs/ESP32_FIRMWARE.md have passed on the bench.
#include <Arduino.h>

#include "src/arduino_hal.h"
#include "src/robot.h"

#include "config/runtime.h"

pie::ArduinoHal hal;
pie::RobotBrain brain(hal);

void setup() {
    Serial.begin(FW_UART_BAUD);
    brain.setup();
}

void loop() {
    brain.loop();
    hal.spinHold();
}