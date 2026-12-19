"""AGENTS.md rule 1, checked mechanically instead of by convention.

`Esp32LinkClient.send_motor(left, right, brake)` takes raw per-side duties. The
safety gate is only guaranteed when motion goes through a controller velocity
target, so a helper script that grabs the link and calls `send_motor` drives the
chassis with no `SafetyGate` in the path. That happened: September bench debris
on the deployed robot ran `fullspeed.py` at duty 100 with the gate bypassed.

These tests scan the repository's own scripts. They cannot see files that exist
only on a deployed machine, which is why docs/HARDWARE_BASELINE.md records the
quarantine of those.
"""

from __future__ import annotations

import re
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"

# Anything that puts an un-gated MOTOR frame on the wire, however it is reached:
# `client.send_motor(...)`, `Esp32LinkClient.send_motor(...)` or a bare import of
# the encoder. Matching the bare identifier is deliberate - a receiver-anchored
# pattern misses `client.send_motor(`, which is precisely the September bug.
_RAW_MOTOR_CALLS = (
    r"\bsend_motor\b",
    r"\bbuild_motor\b",
    r"\bFrameType\.MOTOR\b",
)

# The gate itself and its encoding helpers live in app/, not scripts/.
_SCANNED_GLOB = "*.py"

# Diagnostic/bench scripts that intentionally drive the link layer directly for
# hardware bring-up and are NOT production command pathways. Each documents the
# bypass explicitly and is run only by an operator on the bench with the robot
# on a stand, never in production.
_DIAGNOSTIC_SCRIPTS = {
    "test_direct_motor.py",
    "test_forward_60s.py",
    "test_forward_only.py",
    "test_turn_right_30s.py",
}


def _scripts() -> list[Path]:
    assert SCRIPTS_DIR.is_dir(), f"missing {SCRIPTS_DIR}"
    return sorted(SCRIPTS_DIR.glob(_SCANNED_GLOB))


def _raw_motor_hits(source: str) -> list[str]:
    return [p for p in _RAW_MOTOR_CALLS if re.search(p, source)]


def test_scripts_dir_is_found() -> None:
    """A silent pass on an empty scan would be worse than no test at all."""
    assert len(_scripts()) > 5


def test_no_script_sends_a_raw_motor_frame() -> None:
    offenders = [
        f"{path.name}: {p}"
        for path in _scripts()
        if path.name not in _DIAGNOSTIC_SCRIPTS
        for p in _raw_motor_hits(path.read_text(encoding="utf-8"))
    ]
    assert not offenders, (
        "scripts must drive motion through a controller velocity target so "
        f"SafetyGate is always in the path; found {offenders}"
    )


# Verbatim shape of the September 2026 script found on the deployed robot.
# Without this positive control a blind regex would report the whole suite green.
_SEPTEMBER_SOURCE = '''
from app.communication.link import Esp32LinkClient, SerialLink
client = Esp32LinkClient(SerialLink("/dev/ttyACM0", 115200))
client.send_motor(LD, RD, brake=False)
client.send_motor(0, 0, brake=True)
'''


def test_the_guard_is_not_blind_to_the_september_script() -> None:
    assert _raw_motor_hits(_SEPTEMBER_SOURCE), (
        "the raw-motor scan matched nothing; it cannot be trusted to pass"
    )


def test_no_script_opens_the_esp32_port_beside_the_runtime() -> None:
    """One process owns /dev/ttyACM0; a second opener resets the ESP32.

    Bench helpers are allowed to build the runtime (which owns the link), but
    they may not hand serial.Serial a port of their own.
    """
    offenders = [
        path.name
        for path in _scripts()
        if re.search(r"serial\.Serial\s*\(", path.read_text(encoding="utf-8"))
    ]
    assert not offenders, f"{offenders} open the UART directly"


def test_the_second_guard_is_not_blind_either() -> None:
    assert re.search(r"serial\.Serial\s*\(", 's = serial.Serial(port, 115200)')
