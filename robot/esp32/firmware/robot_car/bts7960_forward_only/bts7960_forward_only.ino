/*
 * BTS7960 Forward Only Test — Both Modules
 * Simple: Latch clear → Forward (both sides) → Brake → Disable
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
const uint16_t FORWARD_DURATION_MS = 5000;
const uint16_t BRAKE_DURATION_MS = 2000;
const uint16_t LATCH_CLEAR_MS = 100;  // Extended to 100ms

void setupModule(const ModulePins& m) {
  digitalWrite(m.en,   LOW);
  digitalWrite(m.rpwm, LOW);
  digitalWrite(m.lpwm, LOW);
  pinMode(m.en,   OUTPUT);
  pinMode(m.rpwm, OUTPUT);
  pinMode(m.lpwm, OUTPUT);
}

void writeBoth(bool enable, uint8_t l_rpwm, uint8_t l_lpwm, uint8_t r_rpwm, uint8_t r_lpwm) {
  digitalWrite(LEFT.en,   enable ? HIGH : LOW);
  digitalWrite(RIGHT.en,  enable ? HIGH : LOW);
  analogWrite(LEFT.rpwm,  l_rpwm);
  analogWrite(LEFT.lpwm,  l_lpwm);
  analogWrite(RIGHT.rpwm, r_rpwm);
  analogWrite(RIGHT.lpwm, r_lpwm);
}

void setup() {
  Serial.begin(115200);
  delay(2000);

  Serial.println("\n##################################################");
  Serial.println("# BTS7960 FORWARD ONLY — BOTH MODULES            #");
  Serial.println("##################################################");
  Serial.println("Wheels MUST BE LIFTED. Motor supply MUST BE ON.\n");

  uint8_t motor_pins[6] = {LEFT.en, LEFT.rpwm, LEFT.lpwm, RIGHT.en, RIGHT.rpwm, RIGHT.lpwm};
  for (uint8_t pin : motor_pins) {
    analogWriteFrequency(pin, 1000);
    analogWriteResolution(pin, 8);
  }

  setupModule(LEFT);
  setupModule(RIGHT);
  writeBoth(false, 0, 0, 0, 0);

  // Extended latch clear
  Serial.println("[LATCH CLEAR] Both EN LOW for 100ms...");
  writeBoth(false, 0, 0, 0, 0);
  delay(LATCH_CLEAR_MS);
  Serial.println("[LATCH CLEAR] Done.\n");

  uint8_t pwm_val = map(TEST_DUTY, 0, 100, 0, 255);

  // FORWARD
  Serial.printf("[FORWARD] L:RPWM=%d LPWM=0 | R:RPWM=%d LPWM=0 for %dms\n", 
                pwm_val, pwm_val, FORWARD_DURATION_MS);
  writeBoth(true, pwm_val, 0, pwm_val, 0);
  delay(FORWARD_DURATION_MS);

  // BRAKE
  Serial.printf("[BRAKE] Both EN=HIGH, RPWM=255, LPWM=255 for %dms\n", BRAKE_DURATION_MS);
  writeBoth(true, 255, 255, 255, 255);
  delay(BRAKE_DURATION_MS);

  // DISABLE
  Serial.println("\n[DISABLE] Both EN LOW (high-Z)");
  writeBoth(false, 0, 0, 0, 0);

  Serial.println("\n##################################################");
  Serial.println("# FORWARD TEST COMPLETE                          #");
  Serial.println("##################################################");
}

void loop() {}