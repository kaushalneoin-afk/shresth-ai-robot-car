"""Cross-check the ESP32 C++ firmware codec against the Python reference.

Compiles `esp32/firmware/robot_car` (core + native host tests) with the host
g++, runs the binary, and asserts:

1. every internal native assertion passes ("ALL_TESTS_PASS", exit code 0), and
2. the wire bytes the firmware *encodes* for a fixed vector set are byte-for-byte
   identical to `app/communication/protocol.py` for the same frames.

This is the CI-side conformance gate for firmware/Pi protocol parity; the only
hardware-free way to guarantee the two ends agree on CRC, framing, and payload
layout. Skipped when no host C++ compiler is available.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from app.communication.protocol import (
    DiagCommand,
    FrameType,
    build_battery_poll,
    build_diag,
    build_motor,
    build_sonar_all,
    build_status,
    encode_message,
)

FIRMWARE = Path(__file__).resolve().parents[1] / "esp32" / "firmware" / "robot_car"
SRC_DIR = FIRMWARE / "src"
TESTS_DIR = FIRMWARE / "tests"
BUILD_DIR = FIRMWARE.parent / "build"


def _find_gxx() -> Path | None:
    env = os.environ.get("PIE_GXX")
    if env:
        return Path(env)
    on_path = shutil.which("g++")
    if on_path:
        return Path(on_path)
    for candidate in (Path("C:/MinGW/bin/g++.exe"), Path("/usr/bin/g++")):
        if candidate.exists():
            return candidate
    return None


GXX = _find_gxx()

pytestmark = [
    pytest.mark.skipif(GXX is None, reason="no host g++ compiler available"),
    pytest.mark.simulated,
]


@pytest.fixture(scope="module")
def firmware_binary() -> Path:
    """Compile the firmware core + native tests once per module."""
    sources = [
        SRC_DIR / name
        for name in (
            "frame.cpp",
            "status.cpp",
            "motor.cpp",
            "sonar.cpp",
            "battery.cpp",
            "robot.cpp",
        )
    ]
    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    exe = BUILD_DIR / ("host_tests.exe" if os.name == "nt" else "host_tests")
    exe.unlink(missing_ok=True)

    cmd = [
        str(GXX),
        "-std=c++17",
        "-Wall",
        "-Wextra",
        "-I",
        str(FIRMWARE),
        *(str(s) for s in sources),
        str(TESTS_DIR / "host_main.cpp"),
        "-o",
        str(exe),
    ]
    subprocess.run(cmd, cwd=BUILD_DIR, check=True, capture_output=True, text=True)
    return exe


def _run_binary(exe: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(exe)], cwd=BUILD_DIR, capture_output=True, text=True, timeout=60
    )


def _encoded_vectors() -> list[tuple[int, int, bytes]]:
    """(frame_type int, seq, bytes) using the SAME frames the C++ harness logs."""
    enc = lambda ft, payload=b"", seq=0: encode_message(ft, payload, seq=seq)  # noqa: E731
    return [
        (FrameType.PING.value, 0, enc(FrameType.PING, seq=0)),
        (FrameType.MOTOR.value, 7, enc(FrameType.MOTOR, build_motor(50, -30), seq=7)),
        (FrameType.DIAG.value, 2, enc(FrameType.DIAG, build_diag(DiagCommand.INFO), seq=2)),
        (FrameType.ESTOP.value, 1, enc(FrameType.ESTOP, seq=1)),
        (FrameType.SONAR_ALL.value, 9, enc(FrameType.SONAR_ALL, build_sonar_all(), seq=9)),
        (FrameType.STATUS.value, 11, enc(FrameType.STATUS, build_status(0, 0), seq=11)),
        (FrameType.BATTERY_POLL.value, 3, enc(FrameType.BATTERY_POLL, build_battery_poll(), seq=3)),
        (FrameType.HEARTBEAT.value, 4, enc(FrameType.HEARTBEAT, seq=4)),
    ]


def test_firmware_native_assertions_pass(firmware_binary: Path) -> None:
    result = _run_binary(firmware_binary)
    assert "ALL_TESTS_PASS" in result.stdout, result.stdout + result.stderr
    assert result.returncode == 0, result.stdout + result.stderr


def test_firmware_encode_matches_python_reference(firmware_binary: Path) -> None:
    result = _run_binary(firmware_binary)
    assert result.returncode == 0, result.stdout + result.stderr

    logged: dict[tuple[int, int], str] = {}
    for line in result.stdout.splitlines():
        if line.startswith("ENC "):
            _, raw_type, raw_seq, hex_bytes = line.split()
            logged[(int(raw_type), int(raw_seq))] = hex_bytes.lower()

    for frame_type, seq, expected in _encoded_vectors():
        key = (frame_type, seq)
        assert key in logged, f"firmware did not log ENC {key}"
        assert logged[key] == expected.hex(), (
            f"firmware encode mismatch for type={frame_type:#x} seq={seq}: "
            f"firmware {logged[key]} != python {expected.hex()}"
        )
    # Make sure every logged vector was asserted.
    assert set(logged) == {(t, s) for t, s, _ in _encoded_vectors()}
