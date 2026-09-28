#include "motor.h"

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
    applyChannel('L', left_, brake);
    applyChannel('R', right_, brake);
}

void MotorDriver::brakeAll() {
    left_ = 0;
    right_ = 0;
    braking_ = true;
    applyChannel('L', 0, true);
    applyChannel('R', 0, true);
}

}  // namespace pie