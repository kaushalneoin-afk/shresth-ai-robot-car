/*
 * BTS7960 LEFT Module Only Test
 * Tests LEFT module: forward → brake → reverse → brake → coast
 */

#include <Arduino.h>

struct ModulePins {
  uint8_t en;
  uint8_t rpwm;
  uint8_t lpwm;
};

const ModulePins LEFT = {12, 13, 14};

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

void writeModule(const ModulePins& m, bool enable, uint8_t rpwm_val, uint8_t lpwm_val) {
  digitalWrite(m.en, enable ? HIGH : LOW);
  analogWrite(m.rpwm, rpwm_val);
  analogWrite(m.lpwm, lpwm_val);
}

void runPhase(const char* label, uint8_t rpwm, uint8_t lpwm, uint16_t duration) {
  Serial.printf("\n[%s] RPWM=%d LPWM=%d for %dms\n", label, rpwm, lpwm, duration);
  writeModule(LEFT, true, rpwm, lpwm);
  delay(duration);
}

void setup() {
  Serial.begin(115200);
  delay(2000);

  Serial.println("\n##################################################");
  Serial.println("# BTS7960 LEFT MODULE ONLY TEST                  #");
  Serial.println("##################################################");
  Serial.println("Wheels MUST BE LIFTED. Motor supply MUST BE ON.");
  Serial.println("Testing: LEFT side only -> forward/brake/reverse/brake/coast\n");

  uint8_t motor_pins[3] = {LEFT.en, LEFT.rpwm, LEFT.lpwm};
  for (uint8_t pin : motor_pins) {
    analogWriteFrequency(pin, 1000);
    analogWriteResolution(pin, 8);
  }

  setupModule(LEFT);
  writeModule(LEFT, false, 0, 0);

  // Latch clear
  Serial.println("[LATCH CLEAR] EN LOW for 50ms...");
  writeModule(LEFT, false, 0, 0);
  delay(LATCH_CLEAR_MS);
  Serial.println("[LATCH CLEAR] Done.\n");

  uint8_t pwm_val = map(TEST_DUTY, 0, 100, 0, 255);

  runPhase("FORWARD", pwm_val, 0, TEST_DURATION_MS);
  runPhase("BRAKE", 255, 255, BRAKE_DURATION_MS);
  runPhase("REVERSE", 0, pwm_val, TEST_DURATION_MS);
  runPhase("BRAKE", 255, 255, BRAKE_DURATION_MS);
  runPhase("COAST", 0, 0, TEST_DURATION_MS);

  Serial.println("\n[DISABLE] EN LOW (high-Z)");
  writeModule(LEFT, false, 0, 0);

  Serial.println("\n##################################################");
  Serial.println("# LEFT MODULE TEST COMPLETE                      #");
  Serial.println("##################################################");
}

void loop() {}