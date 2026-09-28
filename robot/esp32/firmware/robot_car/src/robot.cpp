#include "robot.h"
#include "status.h"

#include <cstring>

namespace pie {

RobotBrain::RobotBrain(Hal& hal)
    : hal_(hal),
      driver_(hal),
      sonar_(hal),
      battery_(hal) {}

void RobotBrain::setup() {
    boot_ms_ = hal_.millis();
    watchdog_.reset(boot_ms_);
    decoder_.reset();
}

void RobotBrain::emit(FrameType type, u8 seq, const u8* payload, u8 len) {
    u8 wire[MAX_FRAME_WIRE];
    int n = encode_frame(type, seq, payload, len, wire);
    if (n > 0) {
        for (int i = 0; i < n; ++i) {
            hal_.writeUartByte(wire[i]);
        }
    }
}

void RobotBrain::emitDiag(u8 seq, u8 subcommand, const char* text) {
    u8 payload[MAX_PAYLOAD];
    payload[0] = subcommand;
    size_t tlen = std::strlen(text);
    if (tlen > MAX_PAYLOAD - 1) {
        tlen = MAX_PAYLOAD - 1;
    }
    for (size_t i = 0; i < tlen; ++i) {
        payload[1 + i] = static_cast<u8>(text[i]);
    }
    emit(FT_DIAG_RESP, seq, payload, static_cast<u8>(1 + tlen));
}

void RobotBrain::loop() {
    uptime_ms_ = hal_.millis();

    battery_.tick(uptime_ms_);

    // Sequential sonar sampling: one sensor per loop turn. Refreshed BEFORE
    // command dispatch so obstacle holds apply to the very next MOTOR frame.
    sonar_.tick(uptime_ms_);

    // Evaluate and enforce safety before and after command handling.
    applySafety(uptime_ms_);
    drainUart();
    applySafety(uptime_ms_);

    // Physical e-stop button (active low). Latched like the frame e-stop.
    if (hal_.readEstopButtonPressed() && !estop_latched_) {
        estop_latched_ = true;
        ++stats_.estops;
        driver_.brakeAll();
    }

    // Status LED: solid when e-stopped, slow blink otherwise.
    if (estop_latched_) {
        hal_.setLed(true);
    } else if (uptime_ms_ - last_led_flip_ms_ >= 500) {
        last_led_flip_ms_ = uptime_ms_;
        led_on_ = !led_on_;
        hal_.setLed(led_on_);
    }
}

void RobotBrain::drainUart() {
    int b;
    while ((b = hal_.readUartByte()) >= 0) {
        Frame frame;
        DecodeResult r = decoder_.feed(static_cast<u8>(b), frame);
        switch (r) {
            case DecodeResult::COMPLETE:
                ++stats_.frames_rx;
                handleFrame(frame);
                break;
            case DecodeResult::CRC_ERROR:
                ++stats_.crc_errors;
                break;
            case DecodeResult::OVERLONG:
                ++stats_.crc_errors;
                break;
            case DecodeResult::NEED_MORE:
            case DecodeResult::RESYNC:
                break;
        }
    }
}

void RobotBrain::applySafety(u32 now) {
    obstacle_stop_ = false;
    for (u8 i = 0; i < FW_SONAR_COUNT; ++i) {
        if (sonar_.valid(i) && sonar_.latest(i) <= FW_OBSTACLE_STOP_CM) {
            obstacle_stop_ = true;
            break;
        }
    }

    // Fail-closed: motion requires EVERY configured sonar to report a valid
    // reading. An invalid/timeout/missing sonar is treated as "unknown
    // hazard", never as "clear". SF_SONAR_FAULT therefore holds the motors.
    sonar_fault_ = sonar_.validCount() < FW_SONAR_COUNT;

    bool hold = estop_latched_ || watchdog_.expired(now) || obstacle_stop_ ||
                sonar_fault_ || battery_.critical();
    if (hold) {
        // The driver reflects whatever was ACKed last; safety overrides it.
        driver_.brakeAll();
    }
}

u8 RobotBrain::statusFlags(u32 now) const {
    u8 flags = SF_POWERED_ON;
    if (estop_latched_) {
        flags |= SF_ESTOP_LATCHED;
    }
    if (watchdog_.expired(now)) {
        flags |= SF_WATCHDOG_STOP;
    }
    if (obstacle_stop_) {
        flags |= SF_OBSTACLE_STOP;
    }
    if (sonar_.validCount() < FW_SONAR_COUNT) {
        flags |= SF_SONAR_FAULT;
    }
    if (battery_.low()) {
        flags |= SF_BATTERY_LOW;
    }
    if (battery_.critical()) {
        flags |= SF_BATTERY_CRITICAL;
    }
    return flags;
}

namespace {
bool parse_motor_payload(const Frame& frame, i8& left, i8& right, bool& brake) {
    if (frame.payload_len != 3) {
        return false;
    }
    left = static_cast<i8>(frame.payload[0]);
    right = static_cast<i8>(frame.payload[1]);
    brake = (frame.payload[2] & 0x01) != 0;
    return true;
}

void pack_u16_le(u8* out, u16 value) {
    out[0] = static_cast<u8>(value & 0xFF);
    out[1] = static_cast<u8>((value >> 8) & 0xFF);
}

void pack_u32_le(u8* out, u32 value) {
    for (int i = 0; i < 4; ++i) {
        out[i] = static_cast<u8>((value >> (8 * i)) & 0xFF);
    }
}

const char* clamp_stats(u32 value, char* buf, size_t n) {
    // Clamp counters so DIAG STATS always fits its 59-byte ASCII budget.
    u32 shown = value > 999999u ? 999999u : value;
    int written = 0;
    u32 divisor = 100000;
    bool started = false;
    for (; divisor >= 1; divisor /= 10) {
        u32 digit = shown / divisor;
        if (digit != 0 || started || divisor == 1) {
            if (written < static_cast<int>(n) - 1) {
                buf[written++] = static_cast<char>('0' + digit);
                started = true;
            }
        }
        shown %= divisor;
    }
    buf[written] = '\0';
    return buf;
}
}  // namespace

void RobotBrain::handleFrame(const Frame& frame) {
    switch (frame.frame_type) {
        case FT_PING:
            emit(FT_PONG, frame.seq, nullptr, 0);
            return;

        case FT_HEARTBEAT:
            watchdog_.feed(uptime_ms_);
            emit(FT_ACK, frame.seq, nullptr, 0);
            return;

        case FT_ESTOP:
            estop_latched_ = true;
            ++stats_.estops;
            driver_.brakeAll();
            emit(FT_ACK, frame.seq, nullptr, 0);
            return;

        case FT_RESET:
            estop_latched_ = false;
            emit(FT_ACK, frame.seq, nullptr, 0);
            return;

        case FT_MOTOR: {
            i8 left = 0, right = 0;
            bool brake = false;
            if (!parse_motor_payload(frame, left, right, brake)) {
                ++stats_.nacks;
                emit(FT_NACK, frame.seq, nullptr, 0);
                return;
            }
            bool in_range = left >= -100 && left <= 100 && right >= -100 && right <= 100;
            bool held = estop_latched_ || watchdog_.expired(uptime_ms_) ||
                        obstacle_stop_ || sonar_fault_ || battery_.critical();
            if (!in_range) {
                ++stats_.nacks;  // belt & braces: protocol says [-100,100]
                emit(FT_NACK, frame.seq, nullptr, 0);
                return;
            }
            if (held && !brake) {
                ++stats_.nacks;  // motion refused while a safety hold is active
                emit(FT_NACK, frame.seq, nullptr, 0);
                return;
            }
            if (brake) {
                driver_.brakeAll();
            } else {
                driver_.setDuties(left, right, false);
            }
            ++stats_.motor_cmds;
            emit(FT_ACK, frame.seq, nullptr, 0);
            return;
        }

        case FT_BATTERY_POLL: {
            u8 out[2];
            pack_u16_le(out, battery_.mV());
            emit(FT_BATTERY_RESP, frame.seq, out, 2);
            return;
        }

        case FT_SONAR_ALL: {
            u8 out[9];
            u8 bitmap = 0;
            for (u8 i = 0; i < FW_SONAR_COUNT; ++i) {
                bool ok = sonar_.valid(i);
                u16 value = ok
                                ? static_cast<u16>(sonar_.latest(i))
                                : 0xFFFF;
                pack_u16_le(out + 2 * i, value);
                if (ok) {
                    bitmap |= static_cast<u8>(1u << i);
                }
            }
            out[8] = bitmap;
            emit(FT_SONAR_RESP, frame.seq, out, 9);
            return;
        }

        case FT_STATUS: {
            u8 out[5];
            out[0] = statusFlags(uptime_ms_);
            pack_u32_le(out + 1, uptime_ms_);
            emit(FT_STATUS, frame.seq, out, 5);
            return;
        }

        case FT_DIAG: {
            if (frame.payload_len < 1) {
                ++stats_.nacks;
                emit(FT_NACK, frame.seq, nullptr, 0);
                return;
            }
            u8 sub = frame.payload[0];
            char buf[MAX_PAYLOAD];
            switch (sub) {
                case 0x01:  // INFO
                    build_ascii(buf, sizeof(buf),
                                "piebot-esp32 %d.%d.%d; uptime_ms=%lu; "
                                "crc=%u frm=%u",
                                FW_VERSION_MAJOR, FW_VERSION_MINOR, FW_VERSION_PATCH,
                                static_cast<unsigned long>(uptime_ms_),
                                stats_.crc_errors, stats_.frames_rx);
                    if (std::strlen(buf) > 59) {
                        buf[59] = '\0';
                    }
                    break;
                case 0x02:  // PINS
                    build_ascii(buf, sizeof(buf),
                                "m%d,%d,%d,%d,%d,%d s%d,%d,%d,%d,%d,%d,%d,%d "
                                "a%d e%d l%d",
                                FW_MOTOR_ENA_PIN, FW_MOTOR_IN1_PIN, FW_MOTOR_IN2_PIN,
                                FW_MOTOR_ENB_PIN, FW_MOTOR_IN3_PIN, FW_MOTOR_IN4_PIN,
                                FW_SONAR_TRIG_0, FW_SONAR_TRIG_1, FW_SONAR_TRIG_2,
                                FW_SONAR_TRIG_3, FW_SONAR_ECHO_0, FW_SONAR_ECHO_1,
                                FW_SONAR_ECHO_2, FW_SONAR_ECHO_3, FW_BATTERY_ADC_PIN,
                                FW_ESTOP_BUTTON_PIN, FW_STATUS_LED_PIN);
                    break;
                case 0x03: {  // STATS
                    char f[16], c[16], n[16], e[16], m[16];
                    clamp_stats(stats_.frames_rx, f, sizeof(f));
                    clamp_stats(stats_.crc_errors, c, sizeof(c));
                    clamp_stats(stats_.nacks, n, sizeof(n));
                    clamp_stats(stats_.estops, e, sizeof(e));
                    clamp_stats(stats_.motor_cmds, m, sizeof(m));
                    build_ascii(buf, sizeof(buf), "frx=%s ce=%s na=%s es=%s mo=%s",
                                f, c, n, e, m);
                    break;
                }
                case 0x04:  // WATCHDOG_CFG
                    build_ascii(buf, sizeof(buf),
                                "hb_to=%dms obs=%dcm bav=%d/%d pwm=%d",
                                FW_HEARTBEAT_TIMEOUT_MS, FW_OBSTACLE_STOP_CM,
                                FW_BATTERY_CRITICAL_MV, FW_BATTERY_LOW_MV,
                                FW_PWM_FREQUENCY_HZ);
                    break;
                case 0x05:  // SELF_TEST
                    build_ascii(buf, sizeof(buf),
                                "battery_mv=%u sonar_valid=%u halted=%s",
                                battery_.mV(), sonar_.validCount(),
                                (estop_latched_ || watchdog_.expired(uptime_ms_) ||
                                 obstacle_stop_ || battery_.critical())
                                    ? "yes"
                                    : "no");
                    break;
                default:
                    ++stats_.nacks;
                    emit(FT_NACK, frame.seq, nullptr, 0);
                    return;
            }
            emitDiag(frame.seq, sub, buf);
            return;
        }

        default:
            ++stats_.nacks;
            emit(FT_NACK, frame.seq, nullptr, 0);
            return;
    }
}

}  // namespace pie