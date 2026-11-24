/*
 * BTS7960 RIGHT Module Only Test
 * Pins: EN=15, RPWM=10, LPWM=11
 * Left side (12, 13, 14) is forced OFF (OUTPUT LOW).
 * Sequence: Latch clear 100ms -> FORWARD 4s @60% -> BRAKE 1s -> REVERSE 3s @60% -> BRAKE 1s -> DISABLE
 */

#include <Arduino.h>

struct ModulePins {
  uint8_t en;
  uint8_t rpwm;
  uint8_t lpwm;
};

const ModulePins LEFT  = {12, 13, 14};
const ModulePins RIGHT = {15, 10, 11};

const uint8_t TEST_DUTY = 60;
const uint16_t FWD_DURATION_MS = 4000;
const uint16_t REV_DURATION_MS = 3000;
const uint16_t BRAKE_DURATION_MS = 1000;
const uint16_t LATCH_CLEAR_MS = 100;

void setupModule(const ModulePins& m) {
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

void runPhase(const char* label, uint8_t rpwm, uint8_t lpwm, uint16_t duration) {
  Serial.printf("\n[%s] RPWM=%d LPWM=%d for %dms\n", label, rpwm, lpwm, duration);
  writeModule(RIGHT, true, rpwm, lpwm);
  delay(duration);
}

void setup() {
  Serial.begin(115200);
  delay(2000);

  Serial.println("\n##################################################");
  Serial.println("# BTS7960 RIGHT MODULE ONLY TEST                 #");
  Serial.println("# Pins: EN=15, RPWM=10, LPWM=11                  #");
  Serial.println("# Left Module (12, 13, 14): FORCED OFF           #");
  Serial.println("##################################################");
  Serial.println("Wheels MUST BE LIFTED. Motor supply MUST BE ON.\n");

  uint8_t all_pins[6] = {LEFT.en, LEFT.rpwm, LEFT.lpwm, RIGHT.en, RIGHT.rpwm, RIGHT.lpwm};
  for (uint8_t pin : all_pins) {
    analogWriteFrequency(pin, 1000);
    analogWriteResolution(pin, 8);
  }

  // Force LEFT module completely OFF
  setupModule(LEFT);
  writeModule(LEFT, false, 0, 0);

  // Setup RIGHT module
  setupModule(RIGHT);
  writeModule(RIGHT, false, 0, 0);

  // Extended latch clear (EN LOW)
  Serial.println("[LATCH CLEAR] RIGHT EN LOW for 100ms...");
  writeModule(RIGHT, false, 0, 0);
  delay(LATCH_CLEAR_MS);
  Serial.println("[LATCH CLEAR] Done.\n");

  uint8_t pwm_val = map(TEST_DUTY, 0, 100, 0, 255);  // 153 for 60%

  runPhase("RIGHT FORWARD", pwm_val, 0, FWD_DURATION_MS);
  runPhase("RIGHT BRAKE", 255, 255, BRAKE_DURATION_MS);
  runPhase("RIGHT REVERSE", 0, pwm_val, REV_DURATION_MS);
  runPhase("RIGHT BRAKE", 255, 255, BRAKE_DURATION_MS);

  Serial.println("\n[DISABLE] RIGHT EN LOW (high-Z)");
  writeModule(RIGHT, false, 0, 0);

  Serial.println("\n##################################################");
  Serial.println("# RIGHT MODULE TEST COMPLETE - ALL STOPPED       #");
  Serial.println("##################################################");
}

void loop() {
  // Safe idle: all pins forced OFF
  writeModule(LEFT, false, 0, 0);
  writeModule(RIGHT, false, 0, 0);
  delay(1000);
}
