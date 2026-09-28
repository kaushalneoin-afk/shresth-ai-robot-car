// Heartbeat wall-clock: motors must never run without a live Pi heartbeat.
//
// Semantics: the watchdog is "expired" from boot until the FIRST HEARTBEAT
// arrives (i.e. motion is refused until the Pi has announced itself), and
// again whenever no HEARTBEAT has been seen within FW_HEARTBEAT_TIMEOUT_MS.
// It auto-recovers on the next HEARTBEAT.
#pragma once

#include "hal.h"

#include "../config/runtime.h"

namespace pie {

class HeartbeatGuard {
public:
    void reset(u32 now) {
        last_beat_ms_ = now;
        ever_received_ = false;
    }

    // Called on every HEARTBEAT / ACK-worthy command from the Pi.
    void feed(u32 now) {
        last_beat_ms_ = now;
        ever_received_ = true;
    }

    bool everReceived() const { return ever_received_; }

    bool expired(u32 now) const {
        if (!ever_received_) {
            return true;  // motors refuse to run before any heartbeat
        }
        return (now - last_beat_ms_) > FW_HEARTBEAT_TIMEOUT_MS;
    }

    u32 lastBeatMs() const { return last_beat_ms_; }

private:
    u32 last_beat_ms_ = 0;
    bool ever_received_ = false;
};

}  // namespace pie