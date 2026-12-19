// BTS7960 drive: 2x 43 A modules, one per chassis side, from [-100..100] duties.
//
// This class holds INTENT only - the clamped per-side duty, and which side is
// currently being asked for torque. What a command means on the enable / RPWM /
// LPWM lines is motor_levels.h, and writing it to GPIOs is the HAL's job.
//
// A module is commanded by three lines, not two: the duty rides RPWM (forward)
// or LPWM (reverse), never the enable, and the enable carries a state the L298N
// map had no word for - unarmed, which is both the boot state and the only
// recovery from a latched over-temperature shutdown.
//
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

    // Hard brake both modules (used by every safety stop).
    void brakeAll();

    i8 left() const { return left_; }
    i8 right() const { return right_; }
    bool braking() const { return braking_; }

private:
    void applyChannel(char ch, int duty, bool brake);

    // Take both enables low for FW_FAULT_CLEAR_MS. Over-temperature on this chip
    // latches off and stays off until the enable is cycled, so a side that trips
    // mid-run would otherwise drag on the other wheel forever with every command
    // still ACKed - the "accepted, no fault, one wheel turning" ghost this
    // chassis has produced before. The pulse belongs at the START of a move,
    // where the chassis is standing still and the only cost is part of the ramp.
    void clearLatch();

    // True while a side is actually being driven, so the pulse fires on the
    // coast/brake -> torque transition and not on every frame of a hold.
    bool driving_ = false;

    Hal& hal_;
    i8 left_ = 0;
    i8 right_ = 0;
    bool braking_ = false;
};

}  // namespace pie