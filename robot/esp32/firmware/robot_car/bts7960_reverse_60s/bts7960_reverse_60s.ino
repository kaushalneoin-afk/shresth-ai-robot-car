/*
 * BTS7960 Reverse 60s Continuous Test — Both Modules
 * Extended reverse drive to verify sustained operation.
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
const uint16_t REVERSE_DURATION_MS = 60000;  // 60 seconds
const uint16_t BRAKE_DURATION_MS = 3000;
const uint16_t LATCH_CLEAR_MS = 100;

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
  Serial.println("# BTS7960 REVERSE 60s CONTINUOUS — BOTH MODULES  #");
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

  // REVERSE 60s
  Serial.printf("[REVERSE] L:RPWM=0 LPWM=%d | R:RPWM=0 LPWM=%d for %dms\n", 
                pwm_val, pwm_val, REVERSE_DURATION_MS);
  writeBoth(true, 0, pwm_val, 0, pwm_val);
  
  // Print progress every 10 seconds
  for (int i = 0; i < 6; i++) {
    delay(10000);
    Serial.printf("[PROGRESS] %d/60 seconds elapsed\n", (i+1)*10);
  }

  // BRAKE
  Serial.printf("\n[BRAKE] Both EN=HIGH, RPWM=255, LPWM=255 for %dms\n", BRAKE_DURATION_MS);
  writeBoth(true, 255, 255, 255, 255);
  delay(BRAKE_DURATION_MS);

  // DISABLE
  Serial.println("\n[DISABLE] Both EN LOW (high-Z)");
  writeBoth(false, 0, 0, 0, 0);

  Serial.println("\n##################################################");
  Serial.println("# REVERSE 60s TEST COMPLETE                      #");
  Serial.println("##################################################");
}

void loop() {}