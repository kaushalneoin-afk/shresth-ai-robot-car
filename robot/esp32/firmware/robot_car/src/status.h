// Fault/status flags, runtime counters, and uptime. Bit-identical to
// app.communication.protocol.StatusFlags.
#pragma once

#include "hal.h"

namespace pie {

enum StatusFlags : u8 {
    SF_NONE = 0x00,
    SF_ESTOP_LATCHED = 0x01,
    SF_WATCHDOG_STOP = 0x02,
    SF_OBSTACLE_STOP = 0x04,
    SF_SONAR_FAULT = 0x08,
    SF_BATTERY_LOW = 0x10,
    SF_BATTERY_CRITICAL = 0x20,
    SF_MOTOR_FAULT = 0x40,
    SF_POWERED_ON = 0x80,
};

struct Stats {
    u32 frames_rx = 0;
    u32 crc_errors = 0;
    u32 nacks = 0;
    u32 estops = 0;
    u32 motor_cmds = 0;
};

// printf-like builder that truncates to <= max_len chars (DIAG_RESP bound).
int build_ascii(char* out, int max_len, const char* fmt, ...);

}  // namespace pie