// Arduino/ESP32 implementation of pie::Hal.
//
// This is the ONLY file in the firmware that touches Arduino APIs. It is not
// compiled by the host test harness.
#pragma once

#include "hal.h"
#include "sonar.h"  // SONAR_TIMEOUT, SONAR_MAX_RANGE_CM

#include "../config/wiring.h"

namespace pie {

class ArduinoHal : public Hal {
public:
    ArduinoHal();

    u32 millis() override;
    int readUartByte() override;
    void writeUartByte(u8 byte) override;

    void motorSet(const MotorOut& out) override;
    void motorBrakeAll() override;
    void motorDisableAll() override;
    void delayMs(u32 ms) override;

    u16 readBatteryAdc() override;
    i16 measureSonarOnce(u8 index, u32 max_wait_us) override;

    bool readEstopButtonPressed() override;
    void setLed(bool on) override;
    void spinHold() override;
};

}  // namespace pie