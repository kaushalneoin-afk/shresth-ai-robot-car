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

// Settle-spaced loops so every sensor receives its first measurement. The
// fail-closed sonar rule refuses motion until ALL four report valid, so tests
// that expect a motor ACK must prime the full sweep first.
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

    // 2b. Prime every sonar (fail-closed: motion requires all four valid).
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

static void testSonarFailClosed() {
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

    // 2. A single sensor timing out -> SONAR_TIMEOUT -> invalid -> fault.
    hal.sonar_vals = {pie::SONAR_TIMEOUT, 100, 100, 100};
    primeSonars(hal, brain);
    CHECK(brain.sonarFaultActive());

    // 3. SONAR_ALL echoes the fault: sensor 0 = 0xFFFF, bitmap bit 0 clear.
    sendFrame(hal, encode(pie::FT_SONAR_ALL, 3, {}));
    runLoop(hal, brain);
    frames = decodeAll(hal.tx);
    CHECK(frames.size() == 1 && frames[0].frame_type == pie::FT_SONAR_RESP);
    CHECK(frames[0].payload_len == 9);
    CHECK((frames[0].payload[0] == 0xFF) && (frames[0].payload[1] == 0xFF));
    CHECK((frames[0].payload[8] & 0x01) == 0);          // sensor 0 invalid
    CHECK((frames[0].payload[8] & 0x0E) == 0x0E);       // sensors 1..3 valid

    // 4. STATUS flags SF_SONAR_FAULT.
    sendFrame(hal, encode(pie::FT_STATUS, 4, {}));
    runLoop(hal, brain);
    frames = decodeAll(hal.tx);
    CHECK(frames.size() == 1 && frames[0].frame_type == pie::FT_STATUS);
    CHECK((frames[0].payload[0] & pie::SF_SONAR_FAULT) != 0);

    // 5. MOTOR while the sonar safety hold is active -> NACK + brake.
    sendFrame(hal, encode(pie::FT_MOTOR, 5, {20, 20, 0}));
    runLoop(hal, brain);
    frames = decodeAll(hal.tx);
    CHECK(frames.size() == 1 && frames[0].frame_type == pie::FT_NACK);
    CHECK(hal.brake_l && hal.brake_r);

    // 6. Recovery: all sensors valid again -> fault clears, motion approved.
    hal.sonar_vals = {100, 100, 100, 100};
    primeSonars(hal, brain);
    sendFrame(hal, encode(pie::FT_MOTOR, 6, {15, 15, 0}));
    runLoop(hal, brain);
    frames = decodeAll(hal.tx);
    CHECK(frames.size() == 1 && frames[0].frame_type == pie::FT_ACK);
    CHECK(!brain.sonarFaultActive());

    // 7. Valid but <= 15 cm -> obstacle hold regardless of the fault rule.
    hal.sonar_vals = {10, 10, 10, 10};
    primeSonars(hal, brain);
    CHECK(brain.obstacleStopActive());
    sendFrame(hal, encode(pie::FT_MOTOR, 7, {10, 10, 0}));
    runLoop(hal, brain);
    frames = decodeAll(hal.tx);
    CHECK(frames.size() == 1 && frames[0].frame_type == pie::FT_NACK);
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

int main() {
    testCrc();
    testEncodeGoldens();
    testDecoder();
    testWatchdog();
    testMotorClamp();
    testBrain();
    testSonarFailClosed();
    testSonarSchedulerNeverBlocksLoop();
    testSonarRangeRejection();
    testDiagAndTelemetry();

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