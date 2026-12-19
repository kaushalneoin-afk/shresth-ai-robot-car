// Native firmware unit tests. Built by tests/test_firmware_conformance.py with
// the host g++; no Arduino code is linked in here.
#include <cstdio>
#include <cstring>
#include <string>
#include <vector>

#include "../src/frame.h"
#include "../src/robot.h"
#include "../src/status.h"
#include "../src/watchdog.h"
#include "mock_hal.h"

using pie::u8;
using pie::Frame;
using pie::FrameType;
using pie::FrameDecoder;
using pie::DecodeResult;

static int g_failures = 0;

#define CHECK(cond)                                                          \
    do {                                                                     \
        if (!(cond)) {                                                       \
            std::printf("FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond);      \
            ++g_failures;                                                    \
        }                                                                    \
    } while (0)

// ---------------------------------------------------------------------------
// helpers
// ---------------------------------------------------------------------------
static std::string hexOf(const std::vector<u8>& bytes) {
    std::string out;
    char buf[4];
    for (u8 b : bytes) {
        std::snprintf(buf, sizeof(buf), "%02x", static_cast<int>(b));
        out += buf;
    }
    return out;
}

static std::vector<u8> encode(FrameType type, u8 seq, std::vector<int> p) {
    std::vector<u8> bytes;
    bytes.reserve(p.size());
    for (int v : p) {
        bytes.push_back(static_cast<u8>(static_cast<unsigned char>(v)));
    }
    std::vector<u8> out(pie::MAX_FRAME_WIRE);
    int n = pie::encode_frame(type, seq, bytes.data(), static_cast<u8>(bytes.size()),
                              out.data());
    out.resize(static_cast<size_t>(n));
    return out;
}

static std::vector<Frame> decodeAll(const std::vector<u8>& bytes) {
    FrameDecoder dec;
    std::vector<Frame> out;
    Frame frame;
    for (u8 b : bytes) {
        if (dec.feed(b, frame) == DecodeResult::COMPLETE) {
            out.push_back(frame);
        }
    }
    return out;
}

// ---------------------------------------------------------------------------
// CRC + codec
// ---------------------------------------------------------------------------
static void testCrc() {
    // CRC-8/SAE-J1850 check value for "123456789" is 0x4B.
    const char* s = "123456789";
    CHECK(pie::crc8(reinterpret_cast<const u8*>(s), 9) == 0x4B);
    static const u8 empty[1] = {0};
    CHECK(pie::crc8(empty, 0) == 0x00);
}

static void testEncodeGoldens() {
    auto ping = encode(pie::FT_PING, 0, {});
    const u8 expect[] = {0xAA, 0x55, 0x01, 0x00, 0x00, 0x7E};
    CHECK(ping.size() == sizeof(expect));
    CHECK(std::memcmp(ping.data(), expect, sizeof(expect)) == 0);

    auto pong = encode(pie::FT_PONG, 0, {});
    const u8 expect_pong[] = {0xAA, 0x55, 0x02, 0x00, 0x00, 0xF2};
    CHECK(pong.size() == sizeof(expect_pong));
    CHECK(std::memcmp(pong.data(), expect_pong, sizeof(expect_pong)) == 0);
}

// The wire is SYNC1 SYNC2 type seq len payload crc, so a full payload needs
// MAX_PAYLOAD + 6 bytes and every caller sizes its buffer from MAX_FRAME_WIRE.
// That constant was a literal 64 - two bytes short - which made encode_frame()
// write off the end of RobotBrain::emit()'s stack array for any reply of 59
// payload bytes or more. The host harness segfaulted the moment the SELF_TEST
// line passed that length. This pins the arithmetic so the constant cannot
// drift back to a round number.
static void testMaxFrameWireSizing() {
    CHECK(pie::MAX_FRAME_WIRE == pie::MAX_PAYLOAD + 6);

    std::vector<u8> full(pie::MAX_PAYLOAD, 0x5A);
    std::vector<u8> out(static_cast<size_t>(pie::MAX_FRAME_WIRE), 0x00);
    const int n = pie::encode_frame(pie::FT_DIAG_RESP, 3, full.data(),
                                   pie::MAX_PAYLOAD, out.data());
    CHECK(n == pie::MAX_PAYLOAD + 6);

    // Nothing may be written past the returned length.
    for (size_t i = static_cast<size_t>(n); i < out.size(); ++i) {
        CHECK(out[i] == 0x00);
    }

    // Round-trips through the decoder, which is what the Pi actually does.
    auto back = decodeAll(out);
    CHECK(back.size() == 1);
    if (back.size() == 1) {
        CHECK(back[0].frame_type == pie::FT_DIAG_RESP);
        CHECK(back[0].payload_len == pie::MAX_PAYLOAD);
        CHECK(back[0].payload[pie::MAX_PAYLOAD - 1] == 0x5A);
    }
}

static void testDecoder() {
    auto ping = encode(pie::FT_PING, 3, {});
    auto dec = decodeAll(ping);
    CHECK(dec.size() == 1);
    CHECK(dec[0].frame_type == pie::FT_PING);
    CHECK(dec[0].seq == 3);

    // Corrupt the CRC byte -> CRC_ERROR, decoder recovers on next frame.
    FrameDecoder dec2;
    Frame frame;
    std::vector<u8> bad = ping;
    bad.back() ^= 0xFF;
    bool bad_seen = false;
    bool good_seen = false;
    for (u8 b : bad) {
        if (dec2.feed(b, frame) == DecodeResult::CRC_ERROR) {
            bad_seen = true;
        }
    }
    auto good = encode(pie::FT_PONG, 9, {});
    for (u8 b : good) {
        if (dec2.feed(b, frame) == DecodeResult::COMPLETE) {
            good_seen = true;
            CHECK(frame.frame_type == pie::FT_PONG);
            CHECK(frame.seq == 9);
        }
    }
    CHECK(bad_seen && good_seen);

    // Garbage before the sync pair is absorbed silently.
    FrameDecoder dec3;
    CHECK(dec3.feed(0x12, frame) == DecodeResult::NEED_MORE);
    CHECK(dec3.feed(0x34, frame) == DecodeResult::NEED_MORE);
    auto pong = encode(pie::FT_PONG, 5, {});
    for (u8 b : pong) {
        dec3.feed(b, frame);
    }
    // Overlong declared length is rejected and the decoder keeps scanning.
    FrameDecoder dec4;
    std::vector<u8> bad_len = {0xAA, 0x55, 0x01, 0x00, 0x7F};
    bool overlong = false;
    for (u8 b : bad_len) {
        if (dec4.feed(b, frame) == DecodeResult::OVERLONG) {
            overlong = true;
        }
    }
    CHECK(overlong);
    auto ok_seq = encode(pie::FT_PING, 2, {});
    bool recovered = false;
    for (u8 b : ok_seq) {
        if (dec4.feed(b, frame) == DecodeResult::COMPLETE) {
            recovered = true;
            CHECK(frame.seq == 2);
        }
    }
    CHECK(recovered);
}

// ---------------------------------------------------------------------------
// watchdog
// ---------------------------------------------------------------------------
static void testWatchdog() {
    pie::HeartbeatGuard wd;
    wd.reset(0);
    CHECK(wd.expired(0));  // motors never run before the first heartbeat
    wd.feed(100);
    CHECK(!wd.expired(100 + 2000));  // exactly at timeout -> not expired
    CHECK(wd.expired(100 + 2100));   // past timeout -> expired
    wd.feed(5000);                   // heartbeat returns -> recovers
    CHECK(!wd.expired(5000));
}

static void testMotorClamp() {
    MockHal hal;
    pie::MotorDriver drv(hal);
    drv.setDuties(150, -50, false);
    CHECK(drv.left() == 100);
    CHECK(drv.right() == -50);
    CHECK(hal.duty_l == 100);
    CHECK(hal.dir_l == static_cast<int>(pie::MotorDir::FWD));
    CHECK(hal.duty_r == 50);
    CHECK(hal.dir_r == static_cast<int>(pie::MotorDir::REV));
    drv.brakeAll();
    CHECK(hal.brake_l && hal.brake_r);
}

// The BTS7960 state table, asserted as line levels rather than as intent. This
// covers the mapping; tests/host_arduino_hal.cpp additionally drives the real
// arduino_hal.cpp GPIO writes under Arduino-macro names, so the electrical
// contract is checked both as data and as the code that gets flashed.
static void testBts7960Levels() {
    MockHal hal;
    pie::MotorDriver drv(hal);

    drv.setDuties(60, 0, false);
    // Forward: the duty rides RPWM, LPWM stays low, the module is enabled.
    CHECK(hal.levels_l.enable);
    CHECK(hal.levels_l.rpwm == pie::Line::Pwm);
    CHECK(hal.levels_l.lpwm == pie::Line::Low);
    CHECK(hal.levels_l.duty0_100 == 60);
    // The idle side of a moving chassis coasts - enabled with both lines low.
    // It is deliberately NOT the same thing as a brake, which the L298N map
    // this replaced could not express: it dropped the enable and so freewheeled
    // on every safety stop while reporting a brake.
    CHECK(hal.levels_r.enable);
    CHECK(hal.levels_r.rpwm == pie::Line::Low);
    CHECK(hal.levels_r.lpwm == pie::Line::Low);

    drv.setDuties(0, -40, false);
    // Reverse: the duty moves to LPWM, and its magnitude is the duty, not a sign.
    CHECK(hal.levels_r.rpwm == pie::Line::Low);
    CHECK(hal.levels_r.lpwm == pie::Line::Pwm);
    CHECK(hal.levels_r.duty0_100 == 40);

    drv.brakeAll();
    // Brake: both lines HIGH with the enable raised, and no PWM left on either.
    CHECK(hal.levels_l.enable && hal.levels_r.enable);
    CHECK(hal.levels_l.rpwm == pie::Line::High);
    CHECK(hal.levels_l.lpwm == pie::Line::High);
    CHECK(hal.levels_l.duty0_100 == 0);
    CHECK(hal.levels_r.rpwm == pie::Line::High);
    CHECK(hal.levels_r.lpwm == pie::Line::High);
    CHECK(hal.levels_r.duty0_100 == 0);

    // Unarmed is the only state the enable can be in that a latched fault
    // recognises, and it parks both direction lines with it.
    hal.motorDisableAll();
    CHECK(!hal.levels_l.enable && !hal.levels_r.enable);
    CHECK(hal.levels_l.rpwm == pie::Line::Low && hal.levels_l.lpwm == pie::Line::Low);
}

// Over-temperature on a BTS7960 latches off and stays off until the enable is
// cycled low, so every start opens with that pulse. Without it a side that
// tripped mid-run drags on the other wheel forever while every frame is ACKed -
// the exact "accepted, no fault, one wheel turning" shape this chassis has
// already produced twice.
static void testLatchClearOnStart() {
    MockHal hal;
    pie::MotorDriver drv(hal);

    drv.setDuties(70, 70, false);
    CHECK(hal.disable_all_count == 1);
    CHECK(hal.delay_total_ms == FW_FAULT_CLEAR_MS);
    CHECK(hal.delay_calls == 1);

    // Once per start, not once per frame: a ramp sends many in a row and the
    // pulse would otherwise stall the loop between each one.
    drv.setDuties(80, 80, false);
    drv.setDuties(90, 90, false);
    CHECK(hal.disable_all_count == 1);
    CHECK(hal.delay_total_ms == FW_FAULT_CLEAR_MS);
    CHECK(hal.levels_l.duty0_100 == 90);

    // A stop re-arms it, because the run that follows is a new start.
    drv.brakeAll();
    drv.setDuties(50, 0, false);
    CHECK(hal.disable_all_count == 2);

    // A zero-duty frame asks for nothing, so it spends nothing.
    drv.brakeAll();
    drv.setDuties(0, 0, false);
    CHECK(hal.disable_all_count == 2);
    CHECK(hal.delay_total_ms == 2 * FW_FAULT_CLEAR_MS);
}

// ---------------------------------------------------------------------------
// RobotBrain end-to-end
// ---------------------------------------------------------------------------
static void sendFrame(MockHal& hal, const std::vector<u8>& bytes) {
    hal.rx.insert(hal.rx.end(), bytes.begin(), bytes.end());
}

static void runLoop(MockHal& hal, pie::RobotBrain& brain) {
    hal.tx.clear();
    brain.loop();
}

// Settle-spaced loops so every sensor receives its first measurement. A channel
// that has never echoed is a fault the motors will not move under (see
// testUnprovenChannelHoldsMotion), so tests that expect a motor ACK must prime
// the full sweep first.
static void primeSonars(MockHal& hal, pie::RobotBrain& brain) {
    for (int i = 0; i < FW_SONAR_COUNT; ++i) {
        hal.advance(50);
        runLoop(hal, brain);
    }
}

// Guards the invariant that SonarManager::tick() performs EXACTLY ONE blocking
// read. This is not theoretical: a previous revision retried inside tick(), so
// a dead sensor blocked the main loop for 3 x 30 ms per slot, RobotBrain's
// drainUart() stopped being serviced, and the Pi blocked forever in scan()
// waiting for a SONAR_RESP that never came. That firmware was flashed and had
// to be rolled back.
static void testSonarSchedulerNeverBlocksLoop() {
    MockHal hal;
    pie::RobotBrain brain(hal);
    brain.setup();

    // All sensors dead: the worst case for any blocking regression.
    hal.sonar_vals = {pie::SONAR_TIMEOUT, pie::SONAR_TIMEOUT, pie::SONAR_TIMEOUT,
                      pie::SONAR_TIMEOUT};

    for (int i = 0; i < 200; ++i) {
        hal.advance(25);
        hal.sonar_calls_per_read = 0;
        runLoop(hal, brain);
        if (hal.sonar_calls_per_read > 1) {
            break;
        }
    }
    CHECK(hal.sonar_calls_per_read <= 1);

    // The scheduler must keep advancing: one read per settle slot, so 200
    // settle-spaced turns means ~200 reads. A blocked scheduler reads far less.
    CHECK(hal.sonar_calls >= 180);

    // Fail-closed behaviour is unchanged: all-dead sensors keep the fault.
    CHECK(brain.sonarFaultActive());
}

// The HAL must reject an out-of-range echo rather than reporting it as a valid
// distance. SONAR_MAX_WAIT_US spans ~517 cm, so a 439 cm reading is physically
// representable and was previously published to the Pi as truth.
static void testSonarRangeRejection() {
    // Model the real HAL conversion: cm = us / 58, then reject out of range.
    auto convert = [](unsigned long us) -> i16 {
        if (us == 0) {
            return pie::SONAR_TIMEOUT;
        }
        const i16 cm = static_cast<i16>((us + 29) / 58);
        if (cm < 0 || cm > static_cast<i16>(pie::SONAR_MAX_RANGE_CM)) {
            return pie::SONAR_TIMEOUT;
        }
        return cm;
    };

    // A real 439 cm reading (25.5 ms echo) is inside the 30 ms wait window.
    CHECK(439 * 58 == 25462);
    CHECK(25462 < pie::SONAR_MAX_WAIT_US);
    CHECK(convert(25462) == pie::SONAR_TIMEOUT);  // rejected, not trusted

    // In-range readings still pass through unchanged.
    CHECK(convert(30 * 58) == 30);
    CHECK(convert(400 * 58) == pie::SONAR_MAX_RANGE_CM);
    // The boundary is inclusive at 400 cm, rejected just past it.
    CHECK(convert(401 * 58) == pie::SONAR_TIMEOUT);
    // No echo is still a timeout.
    CHECK(convert(0) == pie::SONAR_TIMEOUT);
}

static void testBrain() {
    MockHal hal;
    pie::RobotBrain brain(hal);
    brain.setup();

    // 1. Before any heartbeat, MOTOR is NACKed and no duty is applied.
    sendFrame(hal, encode(pie::FT_MOTOR, 1, {50, 50, 0}));
    runLoop(hal, brain);
    auto frames = decodeAll(hal.tx);
    CHECK(frames.size() == 1 && frames[0].frame_type == pie::FT_NACK);
    CHECK(hal.duty_l == 0 && hal.duty_r == 0);

    // 2. HEARTBEAT -> ACK and un-gates motion.
    sendFrame(hal, encode(pie::FT_HEARTBEAT, 2, {}));
    runLoop(hal, brain);
    frames = decodeAll(hal.tx);
    CHECK(frames.size() == 1 && frames[0].frame_type == pie::FT_ACK);

    // 2b. Prime every sonar (motion requires all four to have echoed once).
    primeSonars(hal, brain);

    // 3. Valid MOTOR -> ACK, duties applied.
    sendFrame(hal, encode(pie::FT_MOTOR, 3, {40, -25, 0}));
    runLoop(hal, brain);
    frames = decodeAll(hal.tx);
    CHECK(frames.size() == 1 && frames[0].frame_type == pie::FT_ACK);
    CHECK(hal.duty_l == 40 && hal.dir_l == static_cast<int>(pie::MotorDir::FWD));
    CHECK(hal.duty_r == 25 && hal.dir_r == static_cast<int>(pie::MotorDir::REV));

    // 4. Bad MOTOR payload (wrong length) -> NACK.
    sendFrame(hal, encode(pie::FT_MOTOR, 4, {40}));
    runLoop(hal, brain);
    frames = decodeAll(hal.tx);
    CHECK(frames.size() == 1 && frames[0].frame_type == pie::FT_NACK);

    // 5. Out-of-range duty -> NACK (protocol clamp).
    sendFrame(hal, encode(pie::FT_MOTOR, 5, {120, 0, 0}));
    runLoop(hal, brain);
    frames = decodeAll(hal.tx);
    CHECK(frames.size() == 1 && frames[0].frame_type == pie::FT_NACK);

    // 6. Heartbeat lapses -> next MOTOR NACKed + motors brake.
    hal.advance(2500);  // > FW_HEARTBEAT_TIMEOUT_MS(2000)
    sendFrame(hal, encode(pie::FT_MOTOR, 6, {30, 30, 0}));
    int brake_before = hal.brake_all_count;
    runLoop(hal, brain);
    frames = decodeAll(hal.tx);
    CHECK(frames.size() == 1 && frames[0].frame_type == pie::FT_NACK);
    CHECK(hal.brake_all_count >= brake_before);

    // 7. Heartbeat resumes -> motion allowed again.
    sendFrame(hal, encode(pie::FT_HEARTBEAT, 7, {}));
    runLoop(hal, brain);
    sendFrame(hal, encode(pie::FT_MOTOR, 8, {20, 20, 0}));
    runLoop(hal, brain);
    frames = decodeAll(hal.tx);
    CHECK(frames.size() == 1 && frames[0].frame_type == pie::FT_ACK);

    // 8. ESTOP latches; MOTOR NACKed; RESET clears it.
    sendFrame(hal, encode(pie::FT_ESTOP, 9, {}));
    runLoop(hal, brain);
    frames = decodeAll(hal.tx);
    CHECK(frames.size() == 1 && frames[0].frame_type == pie::FT_ACK);
    CHECK(hal.brake_l && hal.brake_r);
    sendFrame(hal, encode(pie::FT_MOTOR, 10, {30, 30, 0}));
    runLoop(hal, brain);
    frames = decodeAll(hal.tx);
    CHECK(frames.size() == 1 && frames[0].frame_type == pie::FT_NACK);
    CHECK(brain.estopLatched());
    sendFrame(hal, encode(pie::FT_RESET, 11, {}));
    runLoop(hal, brain);
    sendFrame(hal, encode(pie::FT_MOTOR, 12, {10, 10, 0}));
    runLoop(hal, brain);
    frames = decodeAll(hal.tx);
    CHECK(frames.size() == 1 && frames[0].frame_type == pie::FT_ACK);

    // 9. MOTOR with brake flag always ACKed, even under e-stop.
    sendFrame(hal, encode(pie::FT_ESTOP, 13, {}));
    runLoop(hal, brain);
    sendFrame(hal, encode(pie::FT_MOTOR, 14, {0, 0, 1}));  // brake flag
    runLoop(hal, brain);
    frames = decodeAll(hal.tx);
    CHECK(frames.size() == 1 && frames[0].frame_type == pie::FT_ACK);

    // 10. Obstacle e-stop (level-triggered): sonar <= 15 cm holds motors.
    sendFrame(hal, encode(pie::FT_RESET, 15, {}));
    runLoop(hal, brain);
    hal.sonar_vals = {10, 10, 10, 10};
    hal.advance(100);  // let sonar/battery tick
    sendFrame(hal, encode(pie::FT_MOTOR, 16, {30, 30, 0}));
    runLoop(hal, brain);
    frames = decodeAll(hal.tx);
    CHECK(frames.size() == 1 && frames[0].frame_type == pie::FT_NACK);
    CHECK(brain.obstacleStopActive());

    // 11. STATUS carries flags + uptime.
    hal.advance(1000);
    sendFrame(hal, encode(pie::FT_STATUS, 17, {}));
    runLoop(hal, brain);
    frames = decodeAll(hal.tx);
    CHECK(frames.size() == 1 && frames[0].frame_type == pie::FT_STATUS);
    CHECK(frames[0].payload_len == 5);
    CHECK((frames[0].payload[0] & pie::SF_OBSTACLE_STOP) != 0);
    CHECK((frames[0].payload[0] & pie::SF_POWERED_ON) != 0);

    // Normal sonar clears the obstacle hold without needing RESET.
    hal.sonar_vals = {100, 100, 100, 100};
    for (int i = 0; i < 4; ++i) {  // re-measure every sensor (settle-spaced)
        hal.advance(50);
        runLoop(hal, brain);
    }
    sendFrame(hal, encode(pie::FT_MOTOR, 18, {5, 5, 0}));
    runLoop(hal, brain);
    frames = decodeAll(hal.tx);
    CHECK(frames.size() == 1 && frames[0].frame_type == pie::FT_ACK);
    CHECK(!brain.obstacleStopActive());
}

static void testProvenBeamSilenceIsOpenSpace() {
    MockHal hal;
    pie::RobotBrain brain(hal);
    brain.setup();

    // 1. HEARTBEAT live, full sweep primed with all-valid clear readings:
    //    motion approved (> 15 cm threshold -> no obstacle hold).
    sendFrame(hal, encode(pie::FT_HEARTBEAT, 1, {}));
    runLoop(hal, brain);
    primeSonars(hal, brain);
    CHECK(hal.sonar_calls >= FW_SONAR_COUNT);
    sendFrame(hal, encode(pie::FT_MOTOR, 2, {20, 20, 0}));
    runLoop(hal, brain);
    auto frames = decodeAll(hal.tx);
    CHECK(frames.size() == 1 && frames[0].frame_type == pie::FT_ACK);
    CHECK(!brain.sonarFaultActive());
    CHECK(!brain.obstacleStopActive());

    // 2. One beam loses its target. The snapshot still says invalid, and the
    //    fault is NOT raised: this beam answered a moment ago, so its wire,
    //    divider and transducer are proven and the silence means "empty".
    hal.sonar_vals = {pie::SONAR_TIMEOUT, 100, 100, 100};
    primeSonars(hal, brain);
    CHECK(!brain.sonarFaultActive());

    // 3. SONAR_ALL still reports the truth about it: sensor 0 = 0xFFFF, bitmap
    //    bit 0 clear. "No echo" is never published to the Pi as a distance.
    sendFrame(hal, encode(pie::FT_SONAR_ALL, 3, {}));
    runLoop(hal, brain);
    frames = decodeAll(hal.tx);
    CHECK(frames.size() == 1 && frames[0].frame_type == pie::FT_SONAR_RESP);
    CHECK(frames[0].payload_len == 9);
    CHECK((frames[0].payload[0] == 0xFF) && (frames[0].payload[1] == 0xFF));
    CHECK((frames[0].payload[8] & 0x01) == 0);          // sensor 0 invalid
    CHECK((frames[0].payload[8] & 0x0E) == 0x0E);       // sensors 1..3 valid

    // 4. STATUS raises no sonar fault for a beam that is merely empty.
    sendFrame(hal, encode(pie::FT_STATUS, 4, {}));
    runLoop(hal, brain);
    frames = decodeAll(hal.tx);
    CHECK(frames.size() == 1 && frames[0].frame_type == pie::FT_STATUS);
    CHECK((frames[0].payload[0] & pie::SF_SONAR_FAULT) == 0);

    // 5. MOTOR is approved with that beam open. This is the bug the operator
    //    reported: a robot in an open room used to be unable to move at all.
    sendFrame(hal, encode(pie::FT_MOTOR, 5, {20, 20, 0}));
    runLoop(hal, brain);
    frames = decodeAll(hal.tx);
    CHECK(frames.size() == 1 && frames[0].frame_type == pie::FT_ACK);

    // 6. The echo coming back changes nothing about the allowance.
    hal.sonar_vals = {100, 100, 100, 100};
    primeSonars(hal, brain);
    sendFrame(hal, encode(pie::FT_MOTOR, 6, {15, 15, 0}));
    runLoop(hal, brain);
    frames = decodeAll(hal.tx);
    CHECK(frames.size() == 1 && frames[0].frame_type == pie::FT_ACK);
    CHECK(!brain.sonarFaultActive());

    // 7. A measured 10 cm on that very same channel halts the chassis. The
    //    relaxation is about liveness, never about clearance.
    hal.sonar_vals = {10, 100, 100, 100};
    primeSonars(hal, brain);
    CHECK(brain.obstacleStopActive());
    sendFrame(hal, encode(pie::FT_MOTOR, 7, {10, 10, 0}));
    runLoop(hal, brain);
    frames = decodeAll(hal.tx);
    CHECK(frames.size() == 1 && frames[0].frame_type == pie::FT_NACK);
    CHECK(hal.brake_l && hal.brake_r);
}

// A beam that has NEVER echoed is still refused, exactly as hard as before. The
// 2.3.0 relaxation buys open space, not a half-working sonar array: with no echo
// since boot the board cannot vouch for that trigger pin, wire, divider or
// transducer, and driving past it is driving blind.
static void testUnprovenChannelHoldsMotion() {
    MockHal hal;
    pie::RobotBrain brain(hal);
    brain.setup();

    sendFrame(hal, encode(pie::FT_HEARTBEAT, 1, {}));
    runLoop(hal, brain);

    // 1. Power-on with no echo anywhere: unproven on all four faces.
    hal.sonar_vals = {pie::SONAR_TIMEOUT, pie::SONAR_TIMEOUT, pie::SONAR_TIMEOUT,
                      pie::SONAR_TIMEOUT};
    primeSonars(hal, brain);
    CHECK(brain.sonarFaultActive());

    // 2. STATUS carries the fault the brake was applied under, not a second
    //    reading of the same condition.
    sendFrame(hal, encode(pie::FT_STATUS, 2, {}));
    runLoop(hal, brain);
    auto frames = decodeAll(hal.tx);
    CHECK(frames.size() == 1 && frames[0].frame_type == pie::FT_STATUS);
    CHECK((frames[0].payload[0] & pie::SF_SONAR_FAULT) != 0);

    // 3. MOTOR while a channel is unproven -> NACK + brake.
    sendFrame(hal, encode(pie::FT_MOTOR, 3, {20, 20, 0}));
    runLoop(hal, brain);
    frames = decodeAll(hal.tx);
    CHECK(frames.size() == 1 && frames[0].frame_type == pie::FT_NACK);
    CHECK(hal.brake_l && hal.brake_r);

    // 4. Three beams have still never answered while one clearly works: held.
    hal.sonar_vals = {100, pie::SONAR_TIMEOUT, pie::SONAR_TIMEOUT,
                      pie::SONAR_TIMEOUT};
    primeSonars(hal, brain);
    CHECK(brain.sonarFaultActive());
    sendFrame(hal, encode(pie::FT_MOTOR, 4, {20, 20, 0}));
    runLoop(hal, brain);
    frames = decodeAll(hal.tx);
    CHECK(frames.size() == 1 && frames[0].frame_type == pie::FT_NACK);

    // 5. Every face echoes once, then all four go silent together. The array is
    //    proven, so this is a robot in the middle of an empty room, and it may
    //    drive. The proof is per channel: nothing here trusts a beam on the
    //    strength of its neighbours.
    hal.sonar_vals = {100, 100, 100, 100};
    primeSonars(hal, brain);
    CHECK(!brain.sonarFaultActive());
    hal.sonar_vals = {pie::SONAR_TIMEOUT, pie::SONAR_TIMEOUT, pie::SONAR_TIMEOUT,
                      pie::SONAR_TIMEOUT};
    primeSonars(hal, brain);
    CHECK(!brain.sonarFaultActive());
    CHECK(!brain.obstacleStopActive());
    sendFrame(hal, encode(pie::FT_MOTOR, 5, {20, 20, 0}));
    runLoop(hal, brain);
    frames = decodeAll(hal.tx);
    CHECK(frames.size() == 1 && frames[0].frame_type == pie::FT_ACK);
}

static void testDiagAndTelemetry() {
    MockHal hal;
    pie::RobotBrain brain(hal);
    brain.setup();

    // DIAG subcommands 1..5; reply is DIAG_RESP with echoed subcommand and
    // text constrained to MAX_PAYLOAD-1 ASCII bytes.
    for (u8 sub = 1; sub <= 5; ++sub) {
        sendFrame(hal, encode(pie::FT_DIAG, sub, {sub}));
        runLoop(hal, brain);
        auto frames = decodeAll(hal.tx);
        CHECK(frames.size() == 1);
        CHECK(frames[0].frame_type == pie::FT_DIAG_RESP);
        CHECK(frames[0].seq == sub);
        CHECK(frames[0].payload[0] == sub);
        CHECK(frames[0].payload_len >= 2);
    }

    // The longest SELF_TEST line the firmware can produce is exactly 59
    // characters - the same as the DIAG buffer's truncation point. If the line
    // ever grows past it, what the operator loses is the tail of `halted=`,
    // which is the one word saying whether the chip is holding the wheels.
    sendFrame(hal, encode(pie::FT_DIAG, 90, {0x05}));
    runLoop(hal, brain);
    auto st = decodeAll(hal.tx);
    CHECK(st.size() == 1);
    if (st.size() == 1) {
        std::string self_test(st[0].payload + 1, st[0].payload + st[0].payload_len);
        CHECK(self_test.size() <= pie::MAX_PAYLOAD - 1);
        const bool ends_whole =
            self_test.size() >= 9 &&
            (self_test.compare(self_test.size() - 10, 10, "halted=yes") == 0 ||
             self_test.compare(self_test.size() - 9, 9, "halted=no") == 0);
        CHECK(ends_whole);
        // Nothing has advanced the mock clock yet, so no ADC sample exists and
        // the reply must carry the sentinel rather than an invented voltage -
        // and `sense=` has to say so, because the number alone does not.
        CHECK(self_test.find("battery_mv=65535") != std::string::npos);
        CHECK(self_test.find("sense=unavailable") != std::string::npos);
    }

    // Unknown DIAG subcommand -> NACK.
    sendFrame(hal, encode(pie::FT_DIAG, 6, {0x7F}));
    runLoop(hal, brain);
    auto frames = decodeAll(hal.tx);
    CHECK(frames.size() == 1 && frames[0].frame_type == pie::FT_NACK);

    // BATTERY_POLL -> BATTERY_RESP with u16 mV.
    hal.advance(150);  // let the battery sampler produce a reading
    runLoop(hal, brain);
    sendFrame(hal, encode(pie::FT_BATTERY_POLL, 7, {}));
    runLoop(hal, brain);
    frames = decodeAll(hal.tx);
    CHECK(frames.size() == 1 && frames[0].frame_type == pie::FT_BATTERY_RESP);
    CHECK(frames[0].payload_len == 2);

    // SONAR_ALL -> SONAR_RESP with 4x u16 + validity bitmap. Run enough
    // settle-spaced loops so all four sensors have a reading on record.
    for (int i = 0; i < 4; ++i) {
        hal.advance(50);
        runLoop(hal, brain);
    }
    sendFrame(hal, encode(pie::FT_SONAR_ALL, 8, {}));
    runLoop(hal, brain);
    frames = decodeAll(hal.tx);
    CHECK(frames.size() == 1 && frames[0].frame_type == pie::FT_SONAR_RESP);
    CHECK(frames[0].payload_len == 9);
    CHECK((frames[0].payload[8] & 0x0F) == 0x0F);  // all 4 valid

    #if FW_BATTERY_CRITICAL_MV > 0
    // Critical battery holds motors (level-based, like obstacle stop).
    // Skipped when FW_BATTERY_CRITICAL_MV == 0 (protect_motion=false: battery
    // is advisory-only, the operator owns pack monitoring).
    hal.adc_raw = 1000;  // ~0.8 V at pin -> ~3.2 V battery with the 403 divider
    for (int i = 0; i < 20; ++i) {  // let the battery EMA settle below critical
        hal.advance(200);
        runLoop(hal, brain);
    }
    sendFrame(hal, encode(pie::FT_HEARTBEAT, 9, {}));
    runLoop(hal, brain);
    sendFrame(hal, encode(pie::FT_MOTOR, 10, {20, 20, 0}));
    runLoop(hal, brain);
    frames = decodeAll(hal.tx);
    CHECK(frames.size() == 1 && frames[0].frame_type == pie::FT_NACK);
#endif
}

// ---------------------------------------------------------------------------
// battery sense path: "not measured" must never become a voltage
// ---------------------------------------------------------------------------
// The divider on this bench is disconnected and the pack is monitored with a
// multimeter, so the ADC pin floats to the rail. Before this rule the firmware
// reported ~13.3 V from a pin touching nothing, and the Pi classified that as
// a healthy pack. Full scale and zero are now the DISCONNECTED signature; a
// low-but-plausible number stays a real reading, because relabelling a flat
// pack "unmeasured" would hand back permission to run.
static void testBatterySensePath() {
    // Rail-saturated: after the bad-sample limit the monitor publishes the
    // sentinel and no hold flag.
    {
        MockHal hal;
        hal.adc_raw = 4095;
        pie::BatteryMonitor mon(hal);
        for (int i = 0; i < pie::BATTERY_BAD_LIMIT; ++i) {
            hal.advance(pie::BATTERY_SAMPLE_MS);
            mon.tick(hal.millis());
        }
        CHECK(mon.mV() == FW_BATTERY_UNAVAILABLE_MV);
        CHECK(mon.unavailable());
        CHECK(!mon.low());
        CHECK(!mon.critical());
    }

    // A rejected sample must not bleed into the smoother. One floating reading
    // after a good one leaves the last real voltage standing rather than
    // creeping toward full scale.
    {
        MockHal hal;
        hal.adc_raw = 2402;  // ~7798 mV through the 4.03x divider
        pie::BatteryMonitor mon(hal);
        for (int i = 0; i < 20; ++i) {
            hal.advance(pie::BATTERY_SAMPLE_MS);
            mon.tick(hal.millis());
        }
        CHECK(!mon.unavailable());
        CHECK(mon.mV() > 7000 && mon.mV() < 8500);
        const u16 settled = mon.mV();

        hal.adc_raw = 4095;
        hal.advance(pie::BATTERY_SAMPLE_MS);
        mon.tick(hal.millis());
        CHECK(mon.mV() == settled);
        CHECK(!mon.unavailable());

        // Two more rejections reach the limit and the reading is withdrawn.
        hal.advance(pie::BATTERY_SAMPLE_MS);
        mon.tick(hal.millis());
        hal.advance(pie::BATTERY_SAMPLE_MS);
        mon.tick(hal.millis());
        CHECK(mon.mV() == FW_BATTERY_UNAVAILABLE_MV);

        // A divider that comes back must be believed again, immediately and
        // without easing through the EMA from the sentinel.
        hal.adc_raw = 2402;
        hal.advance(pie::BATTERY_SAMPLE_MS);
        mon.tick(hal.millis());
        CHECK(!mon.unavailable());
        CHECK(mon.mV() > 7000 && mon.mV() < 8500);
    }

    // Zero is also "not reading": a genuinely connected pack cannot present
    // 0 mV to a correctly calculated divider, and 0 was previously reported as
    // a real (and critical) voltage.
    {
        MockHal hal;
        hal.adc_raw = 0;
        pie::BatteryMonitor mon(hal);
        for (int i = 0; i < pie::BATTERY_BAD_LIMIT; ++i) {
            hal.advance(pie::BATTERY_SAMPLE_MS);
            mon.tick(hal.millis());
        }
        CHECK(mon.unavailable());
    }

    // A low-but-plausible reading stays a measurement.
    {
        MockHal hal;
        hal.adc_raw = 1000;  // ~3248 mV - far below any 2S floor
        pie::BatteryMonitor mon(hal);
        for (int i = 0; i < 20; ++i) {
            hal.advance(pie::BATTERY_SAMPLE_MS);
            mon.tick(hal.millis());
        }
        CHECK(!mon.unavailable());
        CHECK(mon.mV() > 3000 && mon.mV() < 3500);
#if FW_BATTERY_CRITICAL_MV > 0
        // Only asserted while the interlock is live; protect_motion=false
        // regenerates the thresholds to 0, which makes every level hold inert.
        CHECK(mon.critical());
#endif
    }

    // The wire keeps the distinction. BATTERY_RESP for a floating pin carries
    // the sentinel, so app/communication/protocol.py's parse_battery yields
    // None rather than 65535 mV.
    {
        MockHal hal;
        pie::RobotBrain brain(hal);
        brain.setup();
        hal.adc_raw = 4095;
        for (int i = 0; i < pie::BATTERY_BAD_LIMIT + 2; ++i) {
            hal.advance(200);
            runLoop(hal, brain);
        }
        sendFrame(hal, encode(pie::FT_BATTERY_POLL, 40, {}));
        runLoop(hal, brain);
        auto frames = decodeAll(hal.tx);
        CHECK(frames.size() == 1);
        CHECK(frames[0].frame_type == pie::FT_BATTERY_RESP);
        CHECK(frames[0].payload_len == 2);
        const u16 wire = static_cast<u16>(frames[0].payload[0]) |
                         (static_cast<u16>(frames[0].payload[1]) << 8);
        CHECK(wire == FW_BATTERY_UNAVAILABLE_MV);
    }
}

int main() {
    testCrc();
    testEncodeGoldens();
    testMaxFrameWireSizing();
    testDecoder();
    testWatchdog();
    testMotorClamp();
    testBts7960Levels();
    testLatchClearOnStart();
    testBrain();
    testProvenBeamSilenceIsOpenSpace();
    testUnprovenChannelHoldsMotion();
    testSonarSchedulerNeverBlocksLoop();
    testSonarRangeRejection();
    testDiagAndTelemetry();
    testBatterySensePath();

    // Python cross-check stream: "ENC <type> <seq> <hex>". The pytest wrapper
    // re-encodes the same frames with app/communication/protocol.py and must
    // get identical bytes.
    std::printf("ENC %d %d %s\n", static_cast<int>(pie::FT_PING), 0,
                hexOf(encode(pie::FT_PING, 0, {})).c_str());
    std::printf("ENC %d %d %s\n", static_cast<int>(pie::FT_MOTOR), 7,
                hexOf(encode(pie::FT_MOTOR, 7, {50, -30, 0})).c_str());
    std::printf("ENC %d %d %s\n", static_cast<int>(pie::FT_DIAG), 2,
                hexOf(encode(pie::FT_DIAG, 2, {0x01})).c_str());
    std::printf("ENC %d %d %s\n", static_cast<int>(pie::FT_ESTOP), 1,
                hexOf(encode(pie::FT_ESTOP, 1, {})).c_str());
    std::printf("ENC %d %d %s\n", static_cast<int>(pie::FT_SONAR_ALL), 9,
                hexOf(encode(pie::FT_SONAR_ALL, 9, {0x60, 0xEA})).c_str());
    std::printf("ENC %d %d %s\n", static_cast<int>(pie::FT_STATUS), 11,
                hexOf(encode(pie::FT_STATUS, 11, {0x00, 0x00, 0x00, 0x00, 0x00}))
                    .c_str());
    std::printf("ENC %d %d %s\n", static_cast<int>(pie::FT_BATTERY_POLL), 3,
                hexOf(encode(pie::FT_BATTERY_POLL, 3, {})).c_str());
    std::printf("ENC %d %d %s\n", static_cast<int>(pie::FT_HEARTBEAT), 4,
                hexOf(encode(pie::FT_HEARTBEAT, 4, {})).c_str());

    std::printf("%s\n", g_failures == 0 ? "ALL_TESTS_PASS" : "TESTS_FAILED");
    return g_failures == 0 ? 0 : 1;
}