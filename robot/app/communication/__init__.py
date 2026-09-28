"""ESP32 communication: framing protocol, links, and the high-level client."""

from app.communication.link import (
    Esp32LinkClient,
    LinkBase,
    LinkError,
    LoopbackLink,
    SerialLink,
    SimulatedEsp32,
)
from app.communication.protocol import (
    Frame,
    FrameType,
    ProtocolError,
    build_motor,
    decode_frame,
    encode_message,
    parse_battery,
    parse_motor,
    parse_sonar,
)

__all__ = [
    "Esp32LinkClient",
    "Frame",
    "FrameType",
    "LinkBase",
    "LinkError",
    "LoopbackLink",
    "ProtocolError",
    "SerialLink",
    "SimulatedEsp32",
    "build_motor",
    "decode_frame",
    "encode_message",
    "parse_battery",
    "parse_motor",
    "parse_sonar",
]
