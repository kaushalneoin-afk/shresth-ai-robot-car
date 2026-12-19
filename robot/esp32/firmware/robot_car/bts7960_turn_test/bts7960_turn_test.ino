/*
 * BTS7960 Turn Test — Left & Right Pivots
 * Tests in-place rotation: left pivot (L rev, R fwd) → right pivot (L fwd, R rev)
 * Differential drive: each side is one BTS7960 module
 */

#include <Arduino.h>

struct ModulePins {
  uint8_t en;
  uint8_t rpwm;
  uint8_t lpwm;
};

const ModulePins LEFT  = {12, 13, 14};   // Left Front + Left Rear
const ModulePins RIGHT = {15, 10, 11};   // Right Front + Right Rear

const uint8_t TURN_DUTY = 60;
const uint16_t TURN_DURATION_MS = 4000;   // 4 seconds per turn
const uint16_t BRAKE_DURATION_MS = 1500;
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

void runTurn(const char* label, uint8_t l_rpwm, uint8_t l_lpwm, uint8_t r_rpwm, uint8_t r_lpwm) {
  Serial.printf("\n[%s] L:RPWM=%d LPWM=%d | R:RPWM=%d LPWM=%d for %dms\n",
                label, l_rpwm, l_lpwm, r_rpwm, r_lpwm, TURN_DURATION_MS);
  writeBoth(true, l_rpwm, l_lpwm, r_rpwm, r_lpwm);
  delay(TURN_DURATION_MS);

  // Brake
  Serial.printf("[BRAKE] Both EN=HIGH, RPWM=255, LPWM=255 for %dms\n", BRAKE_DURATION_MS);
  writeBoth(true, 255, 255, 255, 255);
  delay(BRAKE_DURATION_MS);
}

void setup() {
  Serial.begin(115200);
  delay(2000);

  Serial.println("\n##################################################");
  Serial.println("# BTS7960 TURN TEST — LEFT & RIGHT PIVOTS        #");
  Serial.println("##################################################");
  Serial.println("Wheels MUST BE LIFTED. Motor supply MUST BE ON.");
  Serial.println("Left pivot:  LEFT reverse + RIGHT forward");
  Serial.println("Right pivot: LEFT forward + RIGHT reverse\n");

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

  uint8_t pwm_val = map(TURN_DUTY, 0, 100, 0, 255);

  // LEFT PIVOT (counter-clockwise): Left reverse, Right forward
  runTurn("LEFT PIVOT", 0, pwm_val, pwm_val, 0);

  // RIGHT PIVOT (clockwise): Left forward, Right reverse
  runTurn("RIGHT PIVOT", pwm_val, 0, 0, pwm_val);

  // LEFT PIVOT again
  runTurn("LEFT PIVOT", 0, pwm_val, pwm_val, 0);

  // RIGHT PIVOT again
  runTurn("RIGHT PIVOT", pwm_val, 0, 0, pwm_val);

  // DISABLE
  Serial.println("\n[DISABLE] Both EN LOW (high-Z)");
  writeBoth(false, 0, 0, 0, 0);

  Serial.println("\n##################################################");
  Serial.println("# TURN TEST COMPLETE                             #");
  Serial.println("# Report: did robot pivot left/right correctly?  #");
  Serial.println("##################################################");
}

void loop() {}