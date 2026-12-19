// ESP32 <-> Pi frame codec. Mirrors app/communication/protocol.py exactly.
//
// Frame (little-endian, no escaping):
//   byte 0        0xAA        sync
//   byte 1        0x55        sync
//   byte 2        type        FrameType (command id)
//   byte 3        seq         rolling u8 transaction id
//   byte 4        n           payload length 0..60
//   bytes 5..     payload     n bytes
//   last          crc8        CRC-8/SAE-J1850 over bytes 2..(5+n-1)
#pragma once

#include "hal.h"

namespace pie {

enum FrameType : u8 {
    FT_PING = 0x01,
    FT_PONG = 0x02,
    FT_MOTOR = 0x10,
    FT_ESTOP = 0x11,
    FT_RESET = 0x12,
    FT_ACK = 0x20,
    FT_NACK = 0x21,
    FT_HEARTBEAT = 0x31,
    FT_STATUS = 0x32,
    FT_BATTERY_POLL = 0x40,
    FT_BATTERY_RESP = 0x41,
    FT_SONAR_ALL = 0x50,
    FT_SONAR_RESP = 0x51,
    FT_DIAG = 0x52,
    FT_DIAG_RESP = 0x53,
};

constexpr u8 SYNC1 = 0xAA;
constexpr u8 SYNC2 = 0x55;
constexpr u8 MAX_PAYLOAD = 60;

struct Frame {
    u8 frame_type = 0;
    u8 seq = 0;
    u8 payload[MAX_PAYLOAD] = {0};
    u8 payload_len = 0;
};

// CRC-8/SAE-J1850: poly 0x1D, init 0xFF, no reflection, xorout 0xFF.
u8 crc8(const u8* data, int len);
inline u8 crc8_byte(u8 value) {
    return crc8(&value, 1);
}

// Encode one frame into out. MAX_FRAME_WIRE is the exact worst-case wire size
// and MUST be derived from MAX_PAYLOAD, not written as a round number: the
// frame is SYNC1 SYNC2 type seq len payload crc, so the overhead is 6 bytes.
// It used to read `= 64`, which is 60+4 and therefore 2 bytes short of 60+6.
// Every caller sizes its buffer from this constant (`u8 wire[MAX_FRAME_WIRE]`
// in RobotBrain::emit), so any reply with a payload of 59 or more bytes - a
// SELF_TEST line, a long PINS line - wrote past the end of a stack array, on
// the Pi's host harness AND on the chip. Found by the host tests going down
// with an access violation the moment the SELF_TEST line grew past that limit.
constexpr int MAX_FRAME_WIRE = MAX_PAYLOAD + 6;
int encode_frame(FrameType type, u8 seq, const u8* payload, u8 payload_len,
                 u8* out);

// Streaming decoder: feed bytes one at a time from the UART.
enum class DecodeState : u8 {
    WAIT_SYNC1,
    WAIT_SYNC2,
    HAVE_TYPE,
    HAVE_SEQ,
    HAVE_LEN,
    PAYLOAD,
    HAVE_CRC,
};

enum class DecodeResult : u8 {
    NEED_MORE,   // keep feeding
    COMPLETE,    // a valid frame was decoded; inspect getFrame()
    RESYNC,      // bad sync/resync consumed bytes; discarding
    CRC_ERROR,   // full frame arrived with a bad CRC (already resynced)
    OVERLONG,    // length byte > MAX_PAYLOAD
};

class FrameDecoder {
public:
    void reset();
    DecodeResult feed(u8 byte, Frame& out);

private:
    void startResync();
    DecodeState state_ = DecodeState::WAIT_SYNC1;
    u8 payload_idx_ = 0;
    Frame frame_;
};

inline const char* frame_type_name(u8 type) {
    switch (type) {
        case FT_PING: return "PING";
        case FT_PONG: return "PONG";
        case FT_MOTOR: return "MOTOR";
        case FT_ESTOP: return "ESTOP";
        case FT_RESET: return "RESET";
        case FT_ACK: return "ACK";
        case FT_NACK: return "NACK";
        case FT_HEARTBEAT: return "HEARTBEAT";
        case FT_STATUS: return "STATUS";
        case FT_BATTERY_POLL: return "BATTERY_POLL";
        case FT_BATTERY_RESP: return "BATTERY_RESP";
        case FT_SONAR_ALL: return "SONAR_ALL";
        case FT_SONAR_RESP: return "SONAR_RESP";
        case FT_DIAG: return "DIAG";
        case FT_DIAG_RESP: return "DIAG_RESP";
        default: return "?";
    }
}

}  // namespace pie