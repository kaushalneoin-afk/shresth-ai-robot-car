/*
 * BTS7960 Both Modules Together Test
 * 
 * Tests LEFT + RIGHT simultaneously: forward → brake → reverse → brake
 * Confirms both sides work together for straight driving.
 * 
 * Pin map (from configs/hardware.yaml, firmware 2.4.0):
 *   LEFT  module: EN=12, RPWM=13, LPWM=14
 *   RIGHT module: EN=15, RPWM=10, LPWM=11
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
const uint16_t TEST_DURATION_MS = 4000;
const uint16_t BRAKE_DURATION_MS = 1000;
const uint16_t LATCH_CLEAR_MS = 50;

void setupModule(const ModulePins& m) {
  digitalWrite(m.en,   LOW);
  digitalWrite(m.rpwm, LOW);
  digitalWrite(m.lpwm, LOW);
  pinMode(m.en,   OUTPUT);
  pinMode(m.rpwm, OUTPUT);
  pinMode(m.lpwm, OUTPUT);
}

void writeBoth(bool enable, uint8_t left_rpwm, uint8_t left_lpwm, uint8_t right_rpwm, uint8_t right_lpwm) {
  digitalWrite(LEFT.en,   enable ? HIGH : LOW);
  digitalWrite(RIGHT.en,  enable ? HIGH : LOW);
  analogWrite(LEFT.rpwm,  left_rpwm);
  analogWrite(LEFT.lpwm,  left_lpwm);
  analogWrite(RIGHT.rpwm, right_rpwm);
  analogWrite(RIGHT.lpwm, right_lpwm);
}

void runPhase(const char* label, uint8_t l_rpwm, uint8_t l_lpwm, uint8_t r_rpwm, uint8_t r_lpwm, uint16_t duration) {
  Serial.printf("\n[%s] ", label);
  Serial.printf("L:RPWM=%d LPWM=%d | R:RPWM=%d LPWM=%d for %dms\n", l_rpwm, l_lpwm, r_rpwm, r_lpwm, duration);
  writeBoth(true, l_rpwm, l_lpwm, r_rpwm, r_lpwm);
  delay(duration);
}

void setup() {
  Serial.begin(115200);
  delay(2000);

  Serial.println("\n##################################################");
  Serial.println("# BTS7960 BOTH MODULES TOGETHER TEST             #");
  Serial.println("##################################################");
  Serial.println("Wheels MUST BE LIFTED. Motor supply MUST BE ON.");
  Serial.println("Testing: BOTH sides together -> forward/brake/reverse/brake\n");

  // Configure PWM on all motor pins
  uint8_t motor_pins[6] = {LEFT.en, LEFT.rpwm, LEFT.lpwm, RIGHT.en, RIGHT.rpwm, RIGHT.lpwm};
  for (uint8_t pin : motor_pins) {
    analogWriteFrequency(pin, 1000);
    analogWriteResolution(pin, 8);
  }

  setupModule(LEFT);
  setupModule(RIGHT);
  writeBoth(false, 0, 0, 0, 0);

  // Latch clear
  Serial.println("[LATCH CLEAR] Both EN LOW for 50ms...");
  writeBoth(false, 0, 0, 0, 0);
  delay(LATCH_CLEAR_MS);
  Serial.println("[LATCH CLEAR] Done.\n");

  // FORWARD (both sides)
  uint8_t pwm_val = map(TEST_DUTY, 0, 100, 0, 255);
  runPhase("FORWARD", pwm_val, 0, pwm_val, 0, TEST_DURATION_MS);

  // BRAKE
  runPhase("BRAKE", 255, 255, 255, 255, BRAKE_DURATION_MS);

  // REVERSE (both sides)
  runPhase("REVERSE", 0, pwm_val, 0, pwm_val, TEST_DURATION_MS);

  // BRAKE
  runPhase("BRAKE", 255, 255, 255, 255, BRAKE_DURATION_MS);

  // DISABLE
  Serial.println("\n[DISABLE] Both EN LOW (high-Z)");
  writeBoth(false, 0, 0, 0, 0);

  Serial.println("\n##################################################");
  Serial.println("# BOTH MODULES TEST COMPLETE                     #");
  Serial.println("# Report: did all 4 wheels turn together?        #");
  Serial.println("##################################################");
}

void loop() {}