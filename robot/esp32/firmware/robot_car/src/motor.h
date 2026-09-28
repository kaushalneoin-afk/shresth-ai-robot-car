// L298N differential driver: maps [-100..100] duties to two PWM channels.
//
// Channel wiring (per side): ENA/ENB = PWM, IN1/IN2 (or IN3/IN4) = direction.
//   forward: INx high, INy low, PWM = duty%
//   reverse: INx low,  INy high
//   brake:   both IN high (fast stop), PWM any
//   coast:   both IN low
// The ESP32 ALSO clamps duties to [-100, 100]. Out-of-range is refused at the
// protocol layer with a NACK; this driver never sees an out-of-range value.
#pragma once

#include "hal.h"

namespace pie {

class MotorDriver {
public:
    MotorDriver(Hal& hal);

    // Clamp to [-100, 100] and apply. brake=true overrides direction.
    void setDuties(int left, int right, bool brake);

    // Hard brake both channels (used by every safety stop).
    void brakeAll();

    i8 left() const { return left_; }
    i8 right() const { return right_; }
    bool braking() const { return braking_; }

private:
    void applyChannel(char ch, int duty, bool brake);

    Hal& hal_;
    i8 left_ = 0;
    i8 right_ = 0;
    bool braking_ = false;
};

}  // namespace pie