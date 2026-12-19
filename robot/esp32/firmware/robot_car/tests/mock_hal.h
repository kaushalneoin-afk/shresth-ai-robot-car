// Mock Hal for host tests + the Python conformance wrapper.
#pragma once

#include <cstddef>
#include <vector>

#include "../src/hal.h"
#include "../src/motor_levels.h"
#include "../src/status.h"

using pie::u8;
using pie::u16;
using pie::i16;
using pie::u32;

class MockHal : public pie::Hal {
public:
    // --- time ----------------------------------------------------------- //
    u32 now_ms = 0;
    u32 millis() override { return now_ms; }
    void advance(u32 ms) { now_ms += ms; }

    // --- uart ----------------------------------------------------------- //
    std::vector<u8> rx;
    std::vector<u8> tx;
    size_t rx_pos = 0;

    int readUartByte() override {
        return rx_pos < rx.size() ? rx[rx_pos++] : -1;
    }
    void writeUartByte(u8 byte) override { tx.push_back(byte); }

    // --- motors --------------------------------------------------------- //
    int duty_l = 0;
    int duty_r = 0;
    int dir_l = 0;
    int dir_r = 0;
    bool brake_l = false;
    bool brake_r = false;
    int brake_all_count = 0;

    // The same command mapped through the header the Arduino HAL actually uses.
    // Writing the GPIOs lives in arduino_hal.cpp, which needs Arduino.h and so
    // is never compiled here: these levels are the only electrical claim that
    // can be tested at all, and they are exactly the claims the BTS7960 swap
    // changes (which line carries the duty, and that a brake holds the bridge
    // powered instead of dropping it).
    pie::ModuleLevels levels_l;
    pie::ModuleLevels levels_r;
    int disable_all_count = 0;
    int delay_calls = 0;
    u32 delay_total_ms = 0;

    void motorSet(const pie::MotorOut& out) override {
        int& duty = out.channel == 'L' ? duty_l : duty_r;
        int& dir = out.channel == 'L' ? dir_l : dir_r;
        bool& brake = out.channel == 'L' ? brake_l : brake_r;
        pie::ModuleLevels& levels = out.channel == 'L' ? levels_l : levels_r;
        duty = out.duty0_100;
        dir = static_cast<int>(out.dir);
        brake = out.brake;
        levels = pie::levelsFor(out);
    }
    void motorBrakeAll() override {
        ++brake_all_count;
        pie::MotorOut out;
        out.duty0_100 = 0;
        out.dir = pie::MotorDir::STOP;
        out.brake = true;
        out.channel = 'L';
        motorSet(out);
        out.channel = 'R';
        motorSet(out);
    }
    void motorDisableAll() override {
        ++disable_all_count;
        levels_l = pie::levelsDisabled();
        levels_r = pie::levelsDisabled();
        duty_l = duty_r = 0;
        dir_l = dir_r = static_cast<int>(pie::MotorDir::STOP);
        brake_l = brake_r = false;
    }
    void delayMs(u32 ms) override {
        ++delay_calls;
        delay_total_ms += ms;
        // Time really does pass across a blocking wait, and the watchdog is
        // compared against millis(), so the mock spends it too.
        now_ms += ms;
    }

    // --- battery -------------------------------------------------------- //
    // A plausible 2S reading (2402 -> ~1935 mV at the pin -> ~7798 mV through
    // the 4.03x divider), so the healthy default both avoids the critical hold
    // AND is accepted as a real measurement. Full scale (4095) used to be the
    // healthy default; it is now the disconnected-divider signature and the
    // monitor answers it with the unavailable sentinel instead of a voltage.
    u16 adc_raw = 2402;
    u16 readBatteryAdc() override { return adc_raw; }

    // --- sonar ---------------------------------------------------------- //
    std::vector<i16> sonar_vals = {100, 100, 100, 100};
    int sonar_calls = 0;
    // Blocking reads issued by the most recent loop() turn. Guards the
    // invariant that tick() takes exactly ONE read: a retry loop inside the
    // scheduler starves drainUart() and hangs the Pi waiting for a reply.
    int sonar_calls_per_read = 0;
    i16 measureSonarOnce(u8 index, u32) override {
        ++sonar_calls;
        ++sonar_calls_per_read;
        if (index >= sonar_vals.size()) {
            return pie::SONAR_TIMEOUT;
        }
        return sonar_vals[index];
    }

    // --- estop / led ---------------------------------------------------- //
    bool estop_pressed = false;
    bool readEstopButtonPressed() override { return estop_pressed; }

    bool led = false;
    void setLed(bool on) override { led = on; }

    void spinHold() override {}
};