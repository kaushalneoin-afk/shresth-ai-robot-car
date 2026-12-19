"""Tests for the ESP32 framing protocol (encode/decode/CRC + payload codecs)."""

from __future__ import annotations

import pytest

from app.communication.protocol import (
    BATTERY_UNAVAILABLE_MV,
    MAX_PAYLOAD,
    SONAR_LABELS,
    DiagCommand,
    FrameType,
    ProtocolError,
    StatusFlags,
    build_battery_poll,
    build_diag,
    build_diag_resp,
    build_motor,
    build_sonar_all,
    build_status,
    crc8_byte,
    decode_frame,
    encode_message,
    parse_battery,
    parse_diag,
    parse_diag_resp,
    parse_motor,
    parse_sonar,
    parse_status,
    sonar_validity,
)


class TestCrc8:
    @pytest.mark.parametrize(
        ("data", "expected"),
        [
            (b"", 0x00),  # init 0xFF xor 0xFF xorout
            (b"123456789", 0x4B),  # CRC-8/SAE-J1850 published check value
        ],
    )
    def test_crc8_check_values(self, data: bytes, expected: int) -> None:
        assert crc8_byte(data) == expected


class TestEncodeDecode:
    def test_roundtrip(self) -> None:
        for frame_type in (FrameType.PING, FrameType.MOTOR, FrameType.STATUS):
            frame_bytes = encode_message(frame_type, b"\x01\x02", seq=7)
            frame = decode_frame(frame_bytes)
            assert frame.frame_type is frame_type
            assert frame.seq == 7
            assert frame.payload == b"\x01\x02"

    def test_sync_bytes_in_frame(self) -> None:
        frame = encode_message(FrameType.PING)
        assert frame[0] == 0xAA
        assert frame[1] == 0x55

    def test_bad_sync_raises(self) -> None:
        frame = bytearray(encode_message(FrameType.PING))
        frame[0] = 0x00
        with pytest.raises(ProtocolError, match="sync"):
            decode_frame(bytes(frame))

    def test_bad_crc_raises(self) -> None:
        frame = bytearray(encode_message(FrameType.MOTOR, build_motor(20, -20)))
        frame[-1] ^= 0xFF
        with pytest.raises(ProtocolError, match="crc"):
            decode_frame(bytes(frame))

    def test_payload_length_mismatch_raises(self) -> None:
        frame = bytearray(encode_message(FrameType.MOTOR, build_motor(10, 10), seq=1))
        frame[4] = 0x02  # claim a length != actual payload
        frame[-1] = crc8_byte(bytes(frame[2:-1]))  # keep the CRC consistent
        with pytest.raises(ProtocolError, match="length"):
            decode_frame(bytes(frame))

    def test_unknown_type_raises(self) -> None:
        frame = bytearray(encode_message(FrameType.PING))
        frame[2] = 0xEE
        frame[-1] = crc8_byte(bytes(frame[2:-1]))
        with pytest.raises(ProtocolError, match="unknown"):
            decode_frame(bytes(frame))

    def test_frame_too_short_raises(self) -> None:
        with pytest.raises(ProtocolError, match="short"):
            decode_frame(b"\xaa\x55\x01")

    def test_oversize_payload_rejected(self) -> None:
        with pytest.raises(ValueError, match="payload"):
            encode_message(FrameType.STATUS, b"\x00" * (MAX_PAYLOAD + 1))

    def test_seq_out_of_range_rejected(self) -> None:
        with pytest.raises(ValueError, match="seq"):
            encode_message(FrameType.PING, seq=256)


class TestMotorCodec:
    def test_build_parse_roundtrip(self) -> None:
        for left, right, brake in [(30, -40, False), (-100, 100, True), (0, 0, True)]:
            payload = build_motor(left, right, brake)
            assert parse_motor(payload) == (left, right, brake)

    def test_duty_range_enforced(self) -> None:
        with pytest.raises(ValueError, match="duty"):
            build_motor(101, 0)
        with pytest.raises(ValueError, match="duty"):
            build_motor(0, -101)

    def test_wrong_payload_length(self) -> None:
        with pytest.raises(ProtocolError):
            parse_motor(b"\x00\x00")


class TestBatterySonarCodec:
    def test_battery_roundtrip(self) -> None:
        import struct

        for mv in (6200, 7800, 8400):
            assert parse_battery(struct.pack("<H", mv)) == mv

    def test_the_unavailable_sentinel_is_not_a_voltage(self) -> None:
        # 65535 mV would classify as a fully charged pack and pass every gate.
        # The firmware sends it when the ADC has no plausible sample; the Pi must
        # read that as "not measured".
        import struct

        assert parse_battery(struct.pack("<H", BATTERY_UNAVAILABLE_MV)) is None
        assert BATTERY_UNAVAILABLE_MV == 0xFFFF

    def test_battery_poll_empty(self) -> None:
        assert build_battery_poll() == b""

    def test_sonar_all_roundtrip(self) -> None:
        payload = build_sonar_all(interval_us=60_000)
        assert len(payload) == 2

    def test_parse_sonar_labels_and_out_of_range(self) -> None:
        import struct

        raw = struct.pack("<HHHHB", 12, 0xFFFF, 240, 5000, 0b0111)
        result = parse_sonar(raw)
        assert result["front_left"] == 12.0
        assert result["front_center"] is None  # out of range
        assert result["front_right"] == 240.0
        # Rear carries a number but its validity bit is CLEAR. The firmware
        # publishes the last distance it ever saw and marks the channel invalid,
        # and it is the invalid mark - not the number - that decides whether the
        # Pi may treat that side as clear. Trusting the 5000 here is how a dead
        # sensor becomes permission to reverse.
        assert result["rear"] is None
        assert sonar_validity(raw) == {
            "front_left": True, "front_center": False,
            "front_right": True, "rear": False,
        }

    def test_a_frame_with_every_bit_set_reports_every_distance(self) -> None:
        import struct

        raw = struct.pack("<HHHHB", 30, 45, 60, 120, 0b1111)
        assert parse_sonar(raw) == {"front_left": 30.0, "front_center": 45.0,
                                    "front_right": 60.0, "rear": 120.0}
        assert all(sonar_validity(raw).values())

    def test_no_bit_set_means_no_clearance(self) -> None:
        """A frame of four numbers and no validity is four faults, not a clear room."""
        import struct

        raw = struct.pack("<HHHHB", 30, 45, 60, 120, 0b0000)
        assert parse_sonar(raw) == dict.fromkeys(SONAR_LABELS)
        assert not any(sonar_validity(raw).values())

    def test_parse_sonar_bad_length(self) -> None:
        with pytest.raises(ProtocolError):
            parse_sonar(b"\x00" * 4)


class TestStatusTelemetry:
    def test_build_parse_roundtrip(self) -> None:
        flags = StatusFlags.ESTOP_LATCHED | StatusFlags.BATTERY_LOW
        payload = build_status(flags.value, 123_456)
        parsed_flags, uptime = parse_status(payload)
        assert parsed_flags == flags.value
        assert uptime == 123_456

    def test_uptime_wraps_u32(self) -> None:
        assert build_status(0, 0xFFFFFFFF)[1:5] == b"\xff\xff\xff\xff"

    def test_bad_length_rejected(self) -> None:
        with pytest.raises(ProtocolError, match="STATUS"):
            parse_status(b"\x01")

    def test_flags_out_of_range_rejected(self) -> None:
        with pytest.raises(ValueError, match="flags"):
            build_status(0x100, 0)


class TestDiag:
    def test_build_parse_args_roundtrip(self) -> None:
        payload = build_diag(DiagCommand.STATS, args=b"\x2a")
        sub, args = parse_diag(payload)
        assert sub == DiagCommand.STATS
        assert args == b"\x2a"

    def test_diag_resp_text_roundtrip(self) -> None:
        resp = build_diag_resp(DiagCommand.PINS, "ena=12 in1=13 in2=14")
        sub, text = parse_diag_resp(resp)
        assert sub == DiagCommand.PINS
        assert text == "ena=12 in1=13 in2=14"

    def test_diag_requires_subcommand(self) -> None:
        with pytest.raises(ProtocolError, match="subcommand"):
            parse_diag(b"")

    def test_diag_resp_rejects_binary(self) -> None:
        with pytest.raises(ProtocolError, match="ASCII"):
            parse_diag_resp(b"\x01\xff\xfe")

    def test_diag_resp_too_long_rejected(self) -> None:
        with pytest.raises(ValueError, match="too long"):
            build_diag_resp(DiagCommand.INFO, "x" * 61)
