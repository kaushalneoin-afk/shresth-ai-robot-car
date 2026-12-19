#include "motor.h"

#include "../config/runtime.h"

namespace pie {

namespace {
int clamp_duty(int value) {
    if (value < -100) {
        return -100;
    }
    if (value > 100) {
        return 100;
    }
    return value;
}
}  // namespace

MotorDriver::MotorDriver(Hal& hal) : hal_(hal) {}

void MotorDriver::clearLatch() {
    hal_.motorDisableAll();
    hal_.delayMs(FW_FAULT_CLEAR_MS);
}

void MotorDriver::applyChannel(char ch, int duty, bool brake) {
    MotorOut out;
    out.channel = ch;
    if (brake || duty == 0) {
        out.duty0_100 = 0;
        out.dir = MotorDir::STOP;
        out.brake = brake;
    } else {
        out.duty0_100 = duty > 0 ? duty : -duty;
        out.dir = duty > 0 ? MotorDir::FWD : MotorDir::REV;
        out.brake = false;
    }
    hal_.motorSet(out);
}

void MotorDriver::setDuties(int left, int right, bool brake) {
    left_ = static_cast<i8>(clamp_duty(left));
    right_ = static_cast<i8>(clamp_duty(right));
    braking_ = brake;
    // Decided before any write, because it is one pulse for both modules rather
    // than one per side: a start that skipped it can be holding a module that
    // latched off mid-run, armed on the wire and producing nothing.
    const bool wants_torque = !brake && (left_ != 0 || right_ != 0);
    if (wants_torque && !driving_) {
        clearLatch();
    }
    driving_ = wants_torque;
    applyChannel('L', left_, brake);
    applyChannel('R', right_, brake);
}

void MotorDriver::brakeAll() {
    left_ = 0;
    right_ = 0;
    braking_ = true;
    // Braking is not torque, so the next commanded move still owes its pulse.
    driving_ = false;
    applyChannel('L', 0, true);
    applyChannel('R', 0, true);
}

}  // namespace pie
