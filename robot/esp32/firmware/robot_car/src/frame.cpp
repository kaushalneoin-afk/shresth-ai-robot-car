#include "frame.h"

namespace pie {

u8 crc8(const u8* data, int len) {
    // CRC-8/SAE-J1850: poly 0x1D, init 0xFF, no reflection, final XOR 0xFF.
    u8 crc = 0xFF;
    for (int i = 0; i < len; ++i) {
        crc ^= data[i];
        for (int bit = 0; bit < 8; ++bit) {
            crc = (crc & 0x80) ? static_cast<u8>((static_cast<u8>(crc << 1)) ^ 0x1D)
                               : static_cast<u8>(crc << 1);
        }
    }
    return static_cast<u8>(crc ^ 0xFF);
}

int encode_frame(FrameType type, u8 seq, const u8* payload, u8 payload_len,
                 u8* out) {
    if (payload_len > MAX_PAYLOAD) {
        return 0;  // caller error; frame would overflow the wire buffer
    }
    u8 body[MAX_PAYLOAD + 3];
    body[0] = static_cast<u8>(type);
    body[1] = seq;
    body[2] = payload_len;
    for (u8 i = 0; i < payload_len; ++i) {
        body[3 + i] = payload[i];
    }
    int body_len = 3 + payload_len;
    u8 crc = crc8(body, body_len);
    int n = 0;
    out[n++] = SYNC1;
    out[n++] = SYNC2;
    for (int i = 0; i < body_len; ++i) {
        out[n++] = body[i];
    }
    out[n++] = crc;
    return n;
}

void FrameDecoder::reset() {
    state_ = DecodeState::WAIT_SYNC1;
    frame_ = Frame{};
    payload_idx_ = 0;
}

void FrameDecoder::startResync() {
    state_ = DecodeState::WAIT_SYNC1;
    frame_ = Frame{};
    payload_idx_ = 0;
}

DecodeResult FrameDecoder::feed(u8 byte, Frame& out) {
    switch (state_) {
        case DecodeState::WAIT_SYNC1:
            if (byte == SYNC1) {
                state_ = DecodeState::WAIT_SYNC2;
            }
            // otherwise garbage: keep scanning for a fresh sync pair
            return DecodeResult::NEED_MORE;

        case DecodeState::WAIT_SYNC2:
            if (byte == SYNC2) {
                state_ = DecodeState::HAVE_TYPE;
                return DecodeResult::NEED_MORE;
            }
            if (byte == SYNC1) {
                return DecodeResult::NEED_MORE;  // re-consume potential start
            }
            startResync();
            return DecodeResult::RESYNC;

        case DecodeState::HAVE_TYPE:
            frame_.frame_type = byte;
            state_ = DecodeState::HAVE_SEQ;
            return DecodeResult::NEED_MORE;

        case DecodeState::HAVE_SEQ:
            frame_.seq = byte;
            state_ = DecodeState::HAVE_LEN;
            return DecodeResult::NEED_MORE;

        case DecodeState::HAVE_LEN:
            if (byte > MAX_PAYLOAD) {
                startResync();
                return DecodeResult::OVERLONG;
            }
            frame_.payload_len = byte;
            payload_idx_ = 0;
            state_ = (byte == 0) ? DecodeState::HAVE_CRC : DecodeState::PAYLOAD;
            return DecodeResult::NEED_MORE;

        case DecodeState::PAYLOAD:
            frame_.payload[payload_idx_++] = byte;
            if (payload_idx_ >= frame_.payload_len) {
                state_ = DecodeState::HAVE_CRC;
            }
            return DecodeResult::NEED_MORE;

        case DecodeState::HAVE_CRC: {
            // CRC is computed over body = type, seq, len, payload.
            u8 body[MAX_PAYLOAD + 3];
            body[0] = frame_.frame_type;
            body[1] = frame_.seq;
            body[2] = frame_.payload_len;
            for (u8 i = 0; i < frame_.payload_len; ++i) {
                body[3 + i] = frame_.payload[i];
            }
            u8 expected = crc8(body, 3 + frame_.payload_len);
            Frame decoded = frame_;
            startResync();
            if (expected != byte) {
                return DecodeResult::CRC_ERROR;
            }
            out = decoded;
            return DecodeResult::COMPLETE;
        }
    }
    return DecodeResult::NEED_MORE;  // unreachable; satisfies -Wreturn-type
}

}  // namespace pie