/*
 * BTS7960 Bench Test — Standalone Motor Driver Verification
 * 
 * Tests each BTS7960 module independently: LEFT then RIGHT
 * Each channel: forward → brake → reverse → brake → coast
 * Includes latch-clear pulse (50ms both EN LOW) at start.
 * 
 * Pin map (from configs/hardware.yaml, firmware 2.4.0):
 *   LEFT  module: EN=12, RPWM=13, LPWM=14  (Left Front + Left Rear in parallel)
 *   RIGHT module: EN=15, RPWM=10, LPWM=11  (Right Front + Right Rear in parallel)
 * 
 * BTS7960 Truth Table (motor_levels.h):
 *   EN=0                    → disabled (high-Z, clears latched OTP)
 *   EN=1, RPWM=PWM, LPWM=0  → forward at duty
 *   EN=1, RPWM=0, LPWM=PWM  → reverse at duty
 *   EN=1, RPWM=1, LPWM=1    → brake (both low-side FETs on)
 *   EN=1, RPWM=0, LPWM=0    → coast (freewheel)
 * 
 * Upload: arduino-cli compile --fqbn "esp32:esp32:esp32s3:CDCOnBoot=cdc" <this_sketch>
 * Flash:  esptool --chip esp32s3 --port /dev/ttyACM0 --baud 460800 write_flash 0x10000 <sketch>.ino.bin
 * 
 * REQUIREMENTS:
 * - Wheels LIFTED (no load)
 * - Motor supply connected
 * - 10k pull-down on each EN line (GPIO 12, 15) — already on boards per operator
 * - Operator watches wheels and reports which turn
 */

#include <Arduino.h>

// ===== PIN MAP (must match hardware.yaml motor_driver section) =====
struct ModulePins {
  uint8_t en;
  uint8_t rpwm;
  uint8_t lpwm;
};

const ModulePins LEFT  = {12, 13, 14};
const ModulePins RIGHT = {15, 10, 11};

// ===== TEST PARAMETERS =====
const uint8_t TEST_DUTY = 60;      // 0-100, start conservative (stiction floor ~60)
const uint16_t TEST_DURATION_MS = 3000;  // 3 seconds per phase
const uint16_t BRAKE_DURATION_MS = 1000; // 1 second brake
const uint16_t LATCH_CLEAR_MS = 50;      // 50ms both EN LOW (FW_FAULT_CLEAR_MS)

enum class Phase { FORWARD, BRAKE_FWD, REVERSE, BRAKE_REV, COAST, DONE };

void setupModule(const ModulePins& m) {
  // Drive all lines LOW *before* pinMode — same as arduino_hal.cpp boot order
  digitalWrite(m.en,   LOW);
  digitalWrite(m.rpwm, LOW);
  digitalWrite(m.lpwm, LOW);
  pinMode(m.en,   OUTPUT);
  pinMode(m.rpwm, OUTPUT);
  pinMode(m.lpwm, OUTPUT);
}

void writeModule(const ModulePins& m, bool enable, uint8_t rpwm_val, uint8_t lpwm_val) {
  digitalWrite(m.en, enable ? HIGH : LOW);
  analogWrite(m.rpwm, rpwm_val);
  analogWrite(m.lpwm, lpwm_val);
}

void runSequence(const char* label, const ModulePins& m) {
  Serial.printf("\n=== %s MODULE TEST ===\n", label);
  Serial.printf("Pins: EN=%d RPWM=%d LPWM=%d\n", m.en, m.rpwm, m.lpwm);
  Serial.printf("Test duty: %d%%, duration: %dms per phase\n\n", TEST_DUTY, TEST_DURATION_MS);

  // ---- LATCH CLEAR PULSE (clears any latched over-temperature) ----
  Serial.println("[LATCH CLEAR] Both EN LOW for 50ms...");
  digitalWrite(m.en, LOW);
  analogWrite(m.rpwm, 0);
  analogWrite(m.lpwm, 0);
  delay(LATCH_CLEAR_MS);
  Serial.println("[LATCH CLEAR] Done. Starting sequence.\n");

  // ---- FORWARD ----
  Serial.println("[FORWARD] EN=HIGH, RPWM=PWM, LPWM=LOW");
  writeModule(m, true, map(TEST_DUTY, 0, 100, 0, 255), 0);
  delay(TEST_DURATION_MS);

  // ---- BRAKE (after forward) ----
  Serial.println("[BRAKE] EN=HIGH, RPWM=HIGH, LPWM=HIGH");
  writeModule(m, true, 255, 255);
  delay(BRAKE_DURATION_MS);

  // ---- REVERSE ----
  Serial.println("[REVERSE] EN=HIGH, RPWM=LOW, LPWM=PWM");
  writeModule(m, true, 0, map(TEST_DUTY, 0, 100, 0, 255));
  delay(TEST_DURATION_MS);

  // ---- BRAKE (after reverse) ----
  Serial.println("[BRAKE] EN=HIGH, RPWM=HIGH, LPWM=HIGH");
  writeModule(m, true, 255, 255);
  delay(BRAKE_DURATION_MS);

  // ---- COAST ----
  Serial.println("[COAST] EN=HIGH, RPWM=LOW, LPWM=LOW (freewheel)");
  writeModule(m, true, 0, 0);
  delay(TEST_DURATION_MS);

  // ---- DISABLE ----
  Serial.println("[DISABLE] EN=LOW (high-Z, clears any latch)");
  writeModule(m, false, 0, 0);
  delay(1000);

  Serial.printf("\n=== %s MODULE TEST COMPLETE ===\n\n", label);
}

void setup() {
  Serial.begin(115200);
  delay(2000);  // Wait for serial monitor

  Serial.println("\n##################################################");
  Serial.println("# BTS7960 BENCH TEST — PieBot Motor Verification #");
  Serial.println("##################################################");
  Serial.println("Wheels MUST BE LIFTED. Motor supply MUST BE ON.");
  Serial.println("Operator: watch wheels and report which turn.\n");

  // Configure PWM on all motor pins (ESP32 analogWrite defaults to 1kHz, 8-bit — matches firmware)
  // Per-pin configuration required by ESP32 Arduino core
  uint8_t motor_pins[6] = {LEFT.en, LEFT.rpwm, LEFT.lpwm, RIGHT.en, RIGHT.rpwm, RIGHT.lpwm};
  for (uint8_t pin : motor_pins) {
    analogWriteFrequency(pin, 1000);  // 1 kHz per firmware default
    analogWriteResolution(pin, 8);    // 8-bit (0-255)
  }

  setupModule(LEFT);
  setupModule(RIGHT);

  // Ensure both disabled at start
  writeModule(LEFT,  false, 0, 0);
  writeModule(RIGHT, false, 0, 0);

  Serial.println("Setup complete. Starting LEFT module test in 3s...");
  delay(3000);

  runSequence("LEFT",  LEFT);
  runSequence("RIGHT", RIGHT);

  Serial.println("##################################################");
  Serial.println("# ALL TESTS COMPLETE                             #");
  Serial.println("# Report: which wheels turned in each phase?     #");
  Serial.println("##################################################");
}

void loop() {
  // Nothing — test runs once in setup()
}