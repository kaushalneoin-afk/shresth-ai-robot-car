// The BTS7960 electrical truth table, as pure data.
//
// Everything above this header speaks intent (MotorOut: channel, duty,
// direction, brake). This is the single place that turns intent into the three
// lines one module actually has: the bridged R_EN+L_EN enable, RPWM and LPWM.
// It is header-only and Arduino-free on purpose, because the host test harness
// compiles it: the table asserted in tests/host_main.cpp is the table that gets
// flashed, not a comment describing it. arduino_hal.cpp had the old L298N
// version of this logic and was never compiled by any test.
//
// Vendor contract - docs/BTS7960_DRIVE_SWAP_PLAN.md section 3:
//   enable=0            both half-bridges off, terminals high-Z. This is also
//                       the ONLY state that releases a latched over-temperature
//                       shutdown, which is why the enable stays on a GPIO.
//   enable=1, 0,   0    coast: the wheels freewheel.
//   enable=1, PWM, 0    forward at that duty.
//   enable=1, 0,   PWM  reverse at that duty.
//   enable=1, 1,   1    brake: both low-side FETs on, slow decay, holds still.
//
// Two things the L298N map we replaced got wrong in practice, and that this
// table makes impossible by construction:
//   * a brake written with the enable low. Holding torque needs the bridge
//     powered, so brake raises EN; the old code wrote EN=0 with both inputs
//     high, which on any driver is a coast.
//   * a PWM riding the enable line. This module is current-limited and
//     generates its own dead time; the duty belongs on the direction input.
#pragma once

#include "hal.h"

namespace pie {

// The three states one module line can be in. The enumerators are spelled
// Low/High/Pwm and NOT Low-as-LOW on purpose: the Arduino core #defines LOW and
// HIGH as global macros, so an enumerator named LOW is rewritten to the digit 0
// before the compiler ever sees it, and the enum silently stops declaring a
// member. The first 2.4.0 build failed exactly that way (`case Line::LOW:`
// compiled as `case Line::0:`), and the native host harness could not see it
// because it links no Arduino headers. tests/host_arduino_hal.cpp now compiles
// arduino_hal.cpp against Arduino-macro names so the collision fails a test.
enum class Line : u8 { Low = 0, High = 1, Pwm = 2 };

// The three lines of one module, plus the duty to write wherever Pwm appears.
struct ModuleLevels {
    bool enable = false;
    Line rpwm = Line::Low;
    Line lpwm = Line::Low;
    int duty0_100 = 0;
};

// Module unarmed: no torque, no brake, and a latched fault will release.
// Used at boot before the first command, and as the first half of the
// latch-clear pulse that precedes every start.
inline ModuleLevels levelsDisabled() { return ModuleLevels{}; }

inline ModuleLevels levelsFor(const MotorOut& out) {
    ModuleLevels levels;
    levels.enable = true;
    levels.duty0_100 = out.duty0_100;
    switch (out.dir) {
        case MotorDir::FWD:
            levels.rpwm = Line::Pwm;
            levels.lpwm = Line::Low;
            break;
        case MotorDir::REV:
            levels.rpwm = Line::Low;
            levels.lpwm = Line::Pwm;
            break;
        case MotorDir::STOP:
        default:
            levels.duty0_100 = 0;
            if (out.brake) {
                levels.rpwm = Line::High;
                levels.lpwm = Line::High;
            } else {
                levels.rpwm = Line::Low;
                levels.lpwm = Line::Low;
            }
            break;
    }
    return levels;
}

}  // namespace pie
