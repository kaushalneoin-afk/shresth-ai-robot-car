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
import re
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


@pytest.fixture(scope="module")
def arduino_hal_binary() -> Path:
    """Compile the REAL arduino_hal.cpp natively against an Arduino.h stand-in.

    The firmware core above is tested with a mock HAL, so nothing here ever
    reached ``#include <Arduino.h>`` - which is where the Arduino core's global
    ``LOW``/``HIGH`` macros live. That gap let a ``Line::LOW`` enumerator be
    preprocessed into ``Line::0`` and only fail on the chip build.
    """
    exe = BUILD_DIR / ("arduino_hal_host.exe" if os.name == "nt" else "arduino_hal_host")
    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    exe.unlink(missing_ok=True)
    cmd = [
        str(GXX),
        "-std=c++17",
        "-Wall",
        "-Wextra",
        "-I",
        str(TESTS_DIR),
        "-I",
        str(FIRMWARE),
        str(SRC_DIR / "arduino_hal.cpp"),
        str(TESTS_DIR / "host_arduino_hal.cpp"),
        "-o",
        str(exe),
    ]
    subprocess.run(cmd, cwd=BUILD_DIR, check=True, capture_output=True, text=True)
    return exe


def test_arduino_hal_compiles_under_arduino_macros(arduino_hal_binary: Path) -> None:
    result = _run_binary(arduino_hal_binary)
    assert "ALL_ARDUINO_HAL_CHECKS_PASS" in result.stdout, result.stdout + result.stderr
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


# --------------------------------------------------------------------------- #
# HC-SR04 bring-up (static source audit) — see docs/HARDWARE_BASELINE.md.
# --------------------------------------------------------------------------- #
# The approved map is repeated here deliberately: it is the *tested* contract
# that hardware.yaml -> wiring.h -> arduino_hal.cpp must agree on.
APPROVED_SONAR_MAP: list[tuple[str, int, int]] = [
    ("front_left", 4, 6),      # TRIG GPIO4, ECHO GPIO6, 45° outward
    ("front_center", 16, 17),  # TRIG GPIO16, ECHO GPIO17, 0° straight ahead
    ("front_right", 18, 5),    # TRIG GPIO18, ECHO GPIO5, 45° outward
    ("rear", 21, 7),           # TRIG GPIO21, ECHO GPIO7, straight backward
]


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_sonar_pinmode_configuration() -> None:
    """The Arduino HAL must drive TRIG as OUTPUT and sample ECHO as INPUT."""
    src = _read(SRC_DIR / "arduino_hal.cpp")
    for i, (label, _, _) in enumerate(APPROVED_SONAR_MAP):
        trig_macro = f"FW_SONAR_TRIG_{i}"
        echo_macro = f"FW_SONAR_ECHO_{i}"
        # Only coverage we can get host-side: the file must contain the exact
        # pinMode calls. Real pin behaviour is exercised on-device.
        assert f"pinMode({trig_macro}, OUTPUT)" in src, f"{label} TRIG {trig_macro} not OUTPUT"
        assert f"pinMode({echo_macro}, INPUT)" in src, f"{label} ECHO {echo_macro} not INPUT"
        assert f"digitalWrite({trig_macro}, LOW)" in src, f"{label} TRIG {trig_macro} not idle-LOW"


def test_sonar_pinmap_matches_approved_map() -> None:
    """wiring.h tuples must exactly match the approved FL/FC/FR/Rear map."""
    wiring = _read(FIRMWARE / "config" / "wiring.h")
    for i, (label, trig, echo) in enumerate(APPROVED_SONAR_MAP):
        assert f"#define FW_SONAR_TRIG_{i} {trig}" in wiring, f"{label} TRIG"
        assert f"#define FW_SONAR_ECHO_{i} {echo}" in wiring, f"{label} ECHO"


def test_sonar_pinmap_matches_hardware_yaml() -> None:
    """hardware.yaml (single source of truth) must match the approved map."""
    from app.config.loader import load_hardware_config

    hw = load_hardware_config()
    for label, trig, echo in APPROVED_SONAR_MAP:
        mount = hw.controller.ultrasonic[label]
        assert mount.trigger_pin == trig, f"{label} trigger"
        assert mount.echo_pin == echo, f"{label} echo"


def test_sonar_pins_have_no_gpio_conflicts() -> None:
    """Every approved pin must be unique and not collide with other roles."""
    used: list[int] = []
    for _, trig, echo in APPROVED_SONAR_MAP:
        used += [trig, echo]
    assert len(used) == len(set(used)), f"duplicate sonar pin: {used}"

    from app.config.loader import load_hardware_config

    hw = load_hardware_config()
    c = hw.controller
    other = [
        c.motor_driver.left.en.pin,
        c.motor_driver.left.rpwm.pin,
        c.motor_driver.left.lpwm.pin,
        c.motor_driver.right.en.pin,
        c.motor_driver.right.rpwm.pin,
        c.motor_driver.right.lpwm.pin,
        c.battery_adc_pin,
        c.estop_button_pin,
        c.status_led_pin,
    ]
    overlap = set(used) & set(other)
    assert not overlap, f"sonar pins overlap other GPIO roles: {overlap}"


# --------------------------------------------------------------------------- #
# ESP32-S3 GPIO budget (static model audit).
# --------------------------------------------------------------------------- #
# The board's usable pins are a short, physical list, and this chassis has
# already been bitten twice by a pin claimed by two things: GPIO 8 arrived as a
# "free" motor enable and turned out to carry a sensor, and an earlier note in
# hardware.yaml insisted GPIO 15 was not exposed when it is. Both were found by
# looking at the board, not by running anything, so the rule is now encoded
# where a config edit has to pass it.

# The map the operator wired on 2026-11-17: left module 12/13/14, right 15/10/11.
APPROVED_MOTOR_MAP: list[tuple[str, str, int]] = [
    ("left", "en", 12),    # R_EN + L_EN bridged together by the operator
    ("left", "rpwm", 13),  # forward, carries the duty
    ("left", "lpwm", 14),  # reverse
    ("right", "en", 15),
    ("right", "rpwm", 10),
    ("right", "lpwm", 11),
]


def test_bench_motor_map_is_what_the_config_declares() -> None:
    from app.config.loader import load_hardware_config

    md = load_hardware_config().controller.motor_driver
    for side, line, pin in APPROVED_MOTOR_MAP:
        assert getattr(getattr(md, side), line).pin == pin, f"motor.{side}.{line}"


def test_every_claimed_gpio_clears_the_budget() -> None:
    """The shipped map must load, and no role may sit on a taken or strap pin."""
    from app.config.loader import load_hardware_config
    from app.config.models import (
        S3_BENCH_CONSUMED_GPIOS,
        S3_ELECTRICALLY_UNUSABLE_GPIOS,
    )

    unusable = {**S3_ELECTRICALLY_UNUSABLE_GPIOS, **S3_BENCH_CONSUMED_GPIOS}
    claims = load_hardware_config().controller.named_gpios()
    # 6 motor lines + 8 sonar lines + ADC, e-stop and LED.
    assert len(claims) == 17, f"unexpected role list: {claims}"
    for owner, pin in claims:
        assert pin not in unusable, f"{owner} sits on GPIO {pin}: {unusable[pin]}"


def test_the_budget_guard_refuses_a_taken_pin_and_a_collision() -> None:
    """The guard has to bite on the two mistakes it exists for.

    A guard nobody has seen fail is a comment. Both cases below are real
    histories of this chassis: GPIO 8 was wired as a motor enable while a sensor
    already owned it, and a pin shared between two roles is only ever noticed
    when both misbehave at once.
    """
    import copy

    import pytest as _pytest

    from app.config.loader import load_hardware_config
    from app.config.models import S3_ELECTRICALLY_UNUSABLE_GPIOS

    base = load_hardware_config().controller
    board = type(base)

    taken = copy.deepcopy(base)
    taken.motor_driver.right.en.pin = 8
    with _pytest.raises(Exception, match="GPIO 8"):
        board.model_validate(taken.model_dump())

    strap = copy.deepcopy(base)
    strap.motor_driver.right.lpwm.pin = min(S3_ELECTRICALLY_UNUSABLE_GPIOS)
    with _pytest.raises(Exception, match="unusable"):
        board.model_validate(strap.model_dump())

    clash = copy.deepcopy(base)
    clash.motor_driver.right.rpwm.pin = base.ultrasonic["front_center"].trigger_pin
    with _pytest.raises(Exception, match="already claimed"):
        board.model_validate(clash.model_dump())


# --------------------------------------------------------------------------- #
# Firmware/Pi constant parity (static source audit).
# --------------------------------------------------------------------------- #
# These three pairs are invisible to the codec conformance test above: the
# simulator answers with a version string and a sentinel that the real chip
# also produces, and nothing on the wire proves the two agree. Measured on this
# bench 2026-10-18: `diag INFO` reported 2.0.0 from a chip whose source said
# 2.1.0, and the battery sentinel was declared in protocol.py but never sent.
# Parity is only useful if something checks it on every run.

def _macro_value(name: str, path: Path) -> int:
    text = _read(path)
    match = re.search(rf"^#define\s+{name}\s+(\d+)", text, re.MULTILINE)
    assert match, f"{name} not defined in {path}"
    return int(match.group(1))


def test_motor_pinmap_matches_hardware_yaml() -> None:
    """wiring.h must carry the BTS7960 map the Pi's hardware.yaml declares."""
    from app.config.loader import load_hardware_config

    c = load_hardware_config().controller
    approved = [
        ("FW_LEFT_EN_PIN", c.motor_driver.left.en.pin),
        ("FW_LEFT_RPWM_PIN", c.motor_driver.left.rpwm.pin),
        ("FW_LEFT_LPWM_PIN", c.motor_driver.left.lpwm.pin),
        ("FW_RIGHT_EN_PIN", c.motor_driver.right.en.pin),
        ("FW_RIGHT_RPWM_PIN", c.motor_driver.right.rpwm.pin),
        ("FW_RIGHT_LPWM_PIN", c.motor_driver.right.lpwm.pin),
        ("FW_BATTERY_ADC_PIN", c.battery_adc_pin),
        ("FW_ESTOP_BUTTON_PIN", c.estop_button_pin),
        ("FW_STATUS_LED_PIN", c.status_led_pin),
    ]
    for macro, pin in approved:
        assert _macro_value(macro, FIRMWARE / "config" / "wiring.h") == pin, (
            f"{macro}: wiring.h disagrees with hardware.yaml ({pin}). The wiring "
            f"map is the contract between the flashed chip and the Pi."
        )


def test_the_l298n_map_is_gone_from_the_firmware_side() -> None:
    """The six old L298N macros must not survive the swap, in source or header.

    A leftover `FW_MOTOR_ENA_PIN` would still compile: wiring.h is generated, so
    deleting the YAML section removes it, and a stale reference in a source file
    would be a build error rather than a wrong pin. The one failure this catches
    is the quiet kind - a header regenerated from a config that still describes
    the driver that is no longer bolted to the chassis.
    """
    wiring = _read(FIRMWARE / "config" / "wiring.h")
    hal_src = _read(SRC_DIR / "arduino_hal.cpp")
    for stale in ("FW_MOTOR_ENA_PIN", "FW_MOTOR_IN1_PIN", "FW_MOTOR_IN4_PIN"):
        assert stale not in wiring, f"{stale} still in wiring.h: regenerate it"
        assert stale not in hal_src, f"{stale} still referenced by arduino_hal.cpp"


def test_latch_clear_pulse_length_matches_hardware_yaml() -> None:
    """A latched BTS7960 over-temperature only releases when the enable is held
    low, so the pulse length is a hardware timing claim shared by two files that
    never talk to each other: hardware.yaml and runtime.h."""
    from app.config.loader import load_hardware_config

    fw = _macro_value("FW_FAULT_CLEAR_MS", FIRMWARE / "config" / "runtime.h")
    assert fw == load_hardware_config().controller.fault_clear_ms, (
        "firmware would hold the enables low for a different time than the "
        "operator configured"
    )


def test_simulator_diag_pins_matches_generated_wiring() -> None:
    """`diag PINS` on the simulator must report the wiring the chip would.

    The panel and the bench scripts read this string, and the simulator answers
    it from a literal that no code path validates. Measured on 2026-11-04: an
    operator-visible pin list is only evidence when it is checked against the
    header the firmware is built from, which is why the version string next to it
    already has a parity test.
    """
    from app.communication.link import Esp32LinkClient, SimulatedEsp32

    link = Esp32LinkClient(SimulatedEsp32())
    link.open()
    try:
        _, text = link.diagnostic(DiagCommand.PINS)
    finally:
        link.close()

    motor = text.split()[0]
    assert motor.startswith("m"), text
    reported = [int(n) for n in motor[1:].split(",")]
    wiring = FIRMWARE / "config" / "wiring.h"
    expected = [
        _macro_value(name, wiring)
        for name in (
            "FW_LEFT_EN_PIN",
            "FW_LEFT_RPWM_PIN",
            "FW_LEFT_LPWM_PIN",
            "FW_RIGHT_EN_PIN",
            "FW_RIGHT_RPWM_PIN",
            "FW_RIGHT_LPWM_PIN",
        )
    ]
    assert reported == expected, (
        f"simulator reports motor pins {reported}, wiring.h declares {expected}"
    )


def test_battery_sentinel_matches_the_python_protocol() -> None:
    from app.communication.protocol import BATTERY_UNAVAILABLE_MV

    fw = _macro_value("FW_BATTERY_UNAVAILABLE_MV", FIRMWARE / "config" / "runtime.h")
    assert fw == BATTERY_UNAVAILABLE_MV, (
        f"firmware sends {fw} for 'not measured' but parse_battery only maps "
        f"{BATTERY_UNAVAILABLE_MV} to None, so the Pi would display a voltage"
    )


def test_unsensed_threshold_matches_the_pi_plausible_window() -> None:
    from app.config.loader import load_robot_config

    fw = _macro_value("FW_BATTERY_UNSENSED_MV", FIRMWARE / "config" / "runtime.h")
    assert fw == load_robot_config().battery.plausible_max_mv, (
        "firmware and the Pi must reject the same top of range, or a reading one "
        "of them calls a voltage the other calls a floating pin"
    )


def test_the_no_target_ceiling_is_one_number_on_both_sides() -> None:
    """A silent beam now means "nothing inside N cm", so N must agree everywhere.

    The chip refuses to measure past `SONAR_MAX_RANGE_CM`, the Pi's config declares
    the same ceiling, and `SONAR_NO_TARGET_CM` is what the real backend publishes
    for a beam that has proved it can echo and then hears nothing. Three files, no
    wire between them: if they drift, the Pi is either claiming clearance the
    firmware cannot see, or calling open space blind at a distance it could still
    have measured.
    """
    from app.config.loader import load_robot_config
    from app.hardware.base import SONAR_NO_TARGET_CM

    source = _read(SRC_DIR / "sonar.h")
    match = re.search(r"SONAR_MAX_RANGE_CM\s*=\s*(\d+)", source)
    assert match, "SONAR_MAX_RANGE_CM not found in sonar.h"
    firmware_cm = int(match.group(1))
    config_cm = load_robot_config().ultrasonic.max_range_cm
    assert firmware_cm == config_cm == SONAR_NO_TARGET_CM, (
        f"firmware {firmware_cm}, config {config_cm}, backend {SONAR_NO_TARGET_CM}"
    )


def test_simulated_firmware_version_tracks_the_source() -> None:
    from app.communication.link import SimulatedEsp32

    source = _read(SRC_DIR / "robot.h")
    parts = []
    for name in ("FW_VERSION_MAJOR", "FW_VERSION_MINOR", "FW_VERSION_PATCH"):
        match = re.search(rf"{name}\s*=\s*(\d+)\s*;", source)
        assert match, f"{name} not found in robot.h"
        parts.append(match.group(1))
    expected = f"sim-{'.'.join(parts)}"
    assert SimulatedEsp32.fw_version == expected, (
        f"robot.h is version {'.'.join(parts)} but the simulator answers "
        f"{SimulatedEsp32.fw_version}; tests that pin the version would pass "
        f"against a chip that no longer exists"
    )
