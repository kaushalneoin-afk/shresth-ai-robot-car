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
    // Both modules start unarmed even though the HAL constructor already drove
    // the enable lines low: this is the firmware's own statement that nothing
    // may conduct before a heartbeat has been seen, and the host tests can only
    // observe it as a call.
    hal_.motorDisableAll();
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

    // Direction-aware obstacle stop (fixes bug #177):
    // - FORWARD: check front 3 sonars (indices 0,1,2: front_left, front_center, front_right)
    // - REVERSE: check rear sonar only (index 3)
    // - TURN_LEFT: check front_left only (index 0) - turning left means left wheels go back
    // - TURN_RIGHT: check front_right only (index 2) - turning right means right wheels go back
    // - NONE/brake: no obstacle veto (brake always allowed)
    u8 start_idx = 0;
    u8 end_idx = FW_SONAR_COUNT;  // exclusive

    switch (last_cmd_dir_) {
        case CmdDir::FORWARD:
            start_idx = 0;
            end_idx = 3;  // front_left, front_center, front_right
            break;
        case CmdDir::REVERSE:
            start_idx = 3;
            end_idx = 4;  // rear only
            break;
        case CmdDir::TURN_LEFT:
            start_idx = 2;
            end_idx = 3;  // front_right only - right wheels move forward toward this
            break;
        case CmdDir::TURN_RIGHT:
            start_idx = 0;
            end_idx = 1;  // front_left only - left wheels move forward toward this
            break;
        case CmdDir::NONE:
        default:
            // No commanded direction (brake or idle): no obstacle veto
            start_idx = 0;
            end_idx = 0;
            break;
    }

    for (u8 i = start_idx; i < end_idx; ++i) {
        if (!sonar_.everValid(i)) {
            obstacle_stop_ = true;  // unproven sensor in the direction's arc
            break;
        }
        if (sonar_.stale(i, uptime_ms_, SonarManager::SONAR_STALE_MAX_AGE_MS)) {
            obstacle_stop_ = true;  // stale sensor: once-valid now silent
            break;
        }
        if (sonar_.valid(i) && sonar_.latest(i) <= FW_OBSTACLE_STOP_CM) {
            obstacle_stop_ = true;
            break;
        }
    }

    // If the current direction has an obstacle (or unproven/stale sensor),
    // actively brake the motors immediately. This is the ESP32's independent
    // safety stop - it does not wait for the Pi to stop sending commands.
    // Braking here is idempotent: calling brakeAll() repeatedly while held
    // is harmless.
    if (obstacle_stop_) {
        driver_.brakeAll();
    }

    // Direction-aware sonar fault: report per-sensor liveness, but do NOT
    // blanket-block all motion because one channel is unproven. A channel that
    // has NEVER echoed since boot is a fault for THAT channel's direction:
    //   - rear unknown -> blocks REVERSE (never reverse on unknown rear)
    //   - front unknown -> blocks FORWARD and TURN toward that flank
    // Other directions remain permissible. The Pi-side SafetyGate enforces
    // the same rule: UNKNOWN is never promoted to CLEAR.
    bool any_unproven = false;
    for (u8 i = 0; i < FW_SONAR_COUNT; ++i) {
        if (!sonar_.everValid(i)) {
            any_unproven = true;
            break;
        }
    }
    sonar_fault_ = any_unproven;  // real liveness, not unconditional suppression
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
    // The same value that decided the brake on this pass. Reporting a different
    // predicate here than applySafety() enforced would make the flag a comment
    // on the hardware instead of a record of it.
    if (sonar_fault_) {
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
            last_cmd_dir_ = CmdDir::NONE;  // Clear direction so obstacle stop recomputes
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

            // Decide the NEW command direction BEFORE checking holds, so we can
            // check if the NEW direction would be blocked (not the previous one).
            // This allows a turn away from an obstacle even when the previous
            // direction (e.g., forward into an obstacle) triggered obstacle_stop_.
            CmdDir new_dir = last_cmd_dir_;
            if (!brake) {
                if (left > 0 && right > 0) {
                    new_dir = CmdDir::FORWARD;
                } else if (left < 0 && right < 0) {
                    new_dir = CmdDir::REVERSE;
                } else if (left > 0 && right < 0) {
                    // LEFT forward, RIGHT backward = RIGHT turn
                    new_dir = CmdDir::TURN_RIGHT;
                } else if (left < 0 && right > 0) {
                    // LEFT backward, RIGHT forward = LEFT turn
                    new_dir = CmdDir::TURN_LEFT;
                } else if (left != 0 || right != 0) {
                    new_dir = (left > 0 || right > 0) ? CmdDir::FORWARD : CmdDir::REVERSE;
                }
            }

            // Compute whether the NEW command direction would be blocked.
            // A direction is blocked when:
            //   (a) any sensor it depends on is UNPROVEN (never echoed since boot), or
            //   (b) any sensor it depends on is STALE (once-valid, now silent > 500ms), or
            //   (c) any sensor it depends on is VALID and reads <= 15 cm.
            // Rule (a) and (b) preserve ESP32 hardware-level safety: never move based
            // on an unverified or unverified-recently sensor. A failed rear sensor
            // blocks REVERSE but does NOT block FORWARD (different sensors).
            bool new_dir_blocked = false;
            if (!brake) {
                if (new_dir == CmdDir::FORWARD) {
                    // Depends on front_left(0), front_center(1), front_right(2)
                    for (u8 i = 0; i < 3; ++i) {
                        if (!sonar_.everValid(i)) {
                            new_dir_blocked = true;  // unproven sensor -> block
                            break;
                        }
                        if (sonar_.stale(i, uptime_ms_, SonarManager::SONAR_STALE_MAX_AGE_MS)) {
                            new_dir_blocked = true;  // once-valid now silent
                            break;
                        }
                        if (sonar_.valid(i) && sonar_.latest(i) <= FW_OBSTACLE_STOP_CM) {
                            new_dir_blocked = true;  // valid but too close
                            break;
                        }
                    }
                } else if (new_dir == CmdDir::REVERSE) {
                    // Depends on rear(3) only
                    if (!sonar_.everValid(3)) {
                        new_dir_blocked = true;  // never reverse on unknown rear
                    } else if (sonar_.stale(3, uptime_ms_, SonarManager::SONAR_STALE_MAX_AGE_MS)) {
                        new_dir_blocked = true;  // once-valid now silent
                    } else if (sonar_.valid(3) && sonar_.latest(3) <= FW_OBSTACLE_STOP_CM) {
                        new_dir_blocked = true;
                    }
                } else if (new_dir == CmdDir::TURN_LEFT) {
                    // Depends on front_right(2) - right wheels move toward front_right
                    if (!sonar_.everValid(2)) {
                        new_dir_blocked = true;
                    } else if (sonar_.stale(2, uptime_ms_, SonarManager::SONAR_STALE_MAX_AGE_MS)) {
                        new_dir_blocked = true;  // once-valid now silent
                    } else if (sonar_.valid(2) && sonar_.latest(2) <= FW_OBSTACLE_STOP_CM) {
                        new_dir_blocked = true;
                    }
                } else if (new_dir == CmdDir::TURN_RIGHT) {
                    // Depends on front_left(0) - left wheels move toward front_left
                    if (!sonar_.everValid(0)) {
                        new_dir_blocked = true;
                    } else if (sonar_.stale(0, uptime_ms_, SonarManager::SONAR_STALE_MAX_AGE_MS)) {
                        new_dir_blocked = true;  // once-valid now silent
                    } else if (sonar_.valid(0) && sonar_.latest(0) <= FW_OBSTACLE_STOP_CM) {
                        new_dir_blocked = true;
                    }
                }
            }

            bool held = estop_latched_ || watchdog_.expired(uptime_ms_) ||
                        new_dir_blocked || battery_.critical();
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

            // Record commanded direction for direction-aware obstacle stop (bug #177).
            // Only update on accepted non-brake commands.
            last_cmd_dir_ = new_dir;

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
                    // Six numbers, and the order is the wiring contract the Pi
                    // reports back on: left module first, then right, each as
                    // enable, RPWM (forward), LPWM (reverse). Same shape as the
                    // old L298N reply so `diag PINS` stays comparable with the
                    // records from before the swap.
                    build_ascii(buf, sizeof(buf),
                                "m%d,%d,%d,%d,%d,%d s%d,%d,%d,%d,%d,%d,%d,%d "
                                "a%d e%d l%d",
                                FW_LEFT_EN_PIN, FW_LEFT_RPWM_PIN, FW_LEFT_LPWM_PIN,
                                FW_RIGHT_EN_PIN, FW_RIGHT_RPWM_PIN, FW_RIGHT_LPWM_PIN,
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
                    // `sense=` states what battery_mv cannot: the sentinel is a
                    // number, and an operator must not have to know its value to
                    // avoid reading it as a voltage.
                    build_ascii(buf, sizeof(buf),
                                "battery_mv=%u sense=%s sonar_valid=%u halted=%s",
                                battery_.mV(),
                                battery_.unavailable() ? "unavailable" : "ok",
                                sonar_.validCount(),
                                (estop_latched_ || watchdog_.expired(uptime_ms_) ||
                                 obstacle_stop_ || battery_.critical())
                                    ? "yes"
                                    : "no");
                    break;
                case 0x06: {  // SONAR_DIAG - per-sensor diagnostic
                    // Payload byte 1 (optional): sensor index 0-3, default 1 (front_center)
                    u8 idx = 1;  // default to front_center
                    if (frame.payload_len >= 2) {
                        idx = frame.payload[1];
                        if (idx >= FW_SONAR_COUNT) idx = 1;
                    }
                    bool ok = sonar_.valid(idx);
                    bool ever = sonar_.everValid(idx);
                    i16 dist = sonar_.latest(idx);
                    u32 ms_since = sonar_.latestMeasMs(uptime_ms_);
                    build_ascii(buf, sizeof(buf),
                                "sonar_idx=%u label=%s valid=%u ever_valid=%u "
                                "distance_cm=%d cm_since=%lu timeout=%u",
                                idx,
                                idx == 0 ? "front_left" : idx == 1 ? "front_center" :
                                idx == 2 ? "front_right" : "rear",
                                ok ? 1 : 0, ever ? 1 : 0,
                                ok ? dist : -1,
                                (unsigned long)ms_since,
                                (ok || ever) ? 0 : 1);
                    break;
                }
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