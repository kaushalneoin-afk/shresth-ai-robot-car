"""Boot units must not depend on a file mode that deployment keeps resetting.

`shresth-kiosk.service` used to `ExecStart=/home/krptech/piebot/scripts/shresth-kiosk.sh`
directly. That requires the script's own exec bit, and every shell script in this
repository is committed mode `100644`, so any `scp`-style deploy clears it. The
robot was power-cycled on 2026-10-12 and came back with the appliance screen
`failed: status=203/EXEC ... Permission denied` - the UI silently stopped
appearing on boot, two boots in a row, while the robot service looked healthy.

These tests read the unit files that `deploy/systemd/` ships. They cannot see a
hand-edited copy installed under /etc, which is why the baseline records the
installed unit's contents too.
"""

from __future__ import annotations

import re
from pathlib import Path

UNIT_DIR = Path(__file__).resolve().parents[1] / "deploy" / "systemd"
UDEV_DIR = UNIT_DIR.parent / "udev"
JOURNALD_DIR = UNIT_DIR.parent / "journald"
LEGACY_UNIT_DIR = Path(__file__).resolve().parents[1] / "systemd"
DROPIN_DIR = UNIT_DIR / "shresth-robot.service.d"
RUNBOOK = Path(__file__).resolve().parents[1] / "APPLY_PI.md"
DEPLOY_ROOT = "/home/krptech/piebot/"

# systemd's own spec prefixes (@, -, +, !) are not part of the path.
_EXEC_KEYS = ("ExecStart", "ExecStartPre", "ExecStartPost", "ExecStop", "ExecReload")
_INTERPRETERS = ("/bin/bash", "/usr/bin/env", "/bin/sh", "/usr/bin/python3")


def _units() -> list[Path]:
    assert UNIT_DIR.is_dir(), f"missing {UNIT_DIR}"
    return sorted(UNIT_DIR.glob("*.service"))


def _exec_lines(text: str) -> list[list[str]]:
    """Argument vectors for every Exec* directive in a unit."""
    out: list[list[str]] = []
    for key in _EXEC_KEYS:
        for match in re.finditer(rf"^{key}=(.+)$", text, re.MULTILINE):
            argv = match.group(1).split()
            if argv:
                out.append(argv)
    return out


def test_units_dir_is_found() -> None:
    assert len(_units()) >= 3


def test_no_unit_relies_on_a_scripts_exec_bit() -> None:
    offenders: list[str] = []
    for unit in _units():
        for argv in _exec_lines(unit.read_text(encoding="utf-8")):
            exe = argv[0].lstrip("@-+!")
            if exe.startswith(DEPLOY_ROOT) and not exe.startswith(_INTERPRETERS):
                offenders.append(f"{unit.name}: ExecStart={exe}")
    assert not offenders, (
        "unit(s) execute a deployed script directly, so boot breaks whenever the "
        f"file lands without +x (scp/rsync do this): {offenders}"
    )


def test_every_deployed_path_a_unit_names_exists_in_the_repo() -> None:
    """A renamed script must fail here, not silently at boot on the robot."""
    missing: list[str] = []
    repo_root = UNIT_DIR.parents[1]
    for unit in _units():
        for argv in _exec_lines(unit.read_text(encoding="utf-8")):
            for token in argv:
                if token.startswith(DEPLOY_ROOT):
                    local = repo_root / token[len(DEPLOY_ROOT):]
                    if not local.is_file():
                        missing.append(f"{unit.name}: {token} -> {local}")
    assert not missing, f"unit references deployed files the repo does not have: {missing}"


# Without this, a checker that always returns "clean" would pass both tests above.
_BROKEN_UNIT = """
[Service]
ExecStart=/home/krptech/piebot/scripts/shresth-kiosk.sh
"""

_FIXED_UNIT = """
[Service]
ExecStart=/bin/bash /home/krptech/piebot/scripts/shresth-kiosk.sh
"""


def test_the_checker_is_not_blind_to_the_unit_that_broke_boot() -> None:
    broken = _exec_lines(_BROKEN_UNIT)
    assert broken and broken[0][0].startswith(DEPLOY_ROOT), "fixture lost its point"
    assert broken[0][0].startswith(DEPLOY_ROOT) and not broken[0][0].startswith(
        _INTERPRETERS
    ), "the 203/EXEC shape must be detected"

    fixed = _exec_lines(_FIXED_UNIT)
    assert fixed[0][0] in _INTERPRETERS, "the fixed shape must be accepted"


# 2026-10-14: a USB reconnect moved the ESP32 from /dev/ttyACM0 to /dev/ttyACM1.
# The unit named the index, `check_device` failed, and shresth-robot.service
# crash-looped 20 times while the robot sat silent. The pinned name is the fix,
# and the rule that creates it has to ship with the unit that uses it.
def test_the_bench_link_is_pinned_to_a_name_that_cannot_move() -> None:
    text = (UNIT_DIR / "shresth-robot.service").read_text(encoding="utf-8")
    match = re.search(r"^Environment=PIEBOT_UART_PORT=(.+)$", text, re.MULTILINE)
    assert match, "the unit must override /dev/ttyS0, which the serial console owns"
    port = match.group(1).strip()
    assert not re.fullmatch(r"/dev/ttyACM\d+", port), (
        f"{port} is a USB enumeration index: it changes when the cable is reseated "
        "and the unit crash-loops. Use the udev symlink instead."
    )

    rules = sorted(UDEV_DIR.glob("*.rules"))
    assert rules, f"no udev rule ships in {UDEV_DIR}, so nothing creates /dev/esp32"
    body = "\n".join(rule.read_text(encoding="utf-8") for rule in rules)
    assert '"303a"' in body and '"1001"' in body, (
        "the rule must match the Espressif USB JTAG/serial debug unit (303a:1001), "
        "confirmed for this bench by lsusb"
    )
    link = re.search(r'SYMLINK\+="([^"]+)"', body)
    assert link, "the rule creates no symlink"
    assert f"/dev/{link.group(1)}" == port, (
        f"the unit opens {port} but the rule only creates /dev/{link.group(1)}"
    )


# robot/systemd/ is what APPLY_PI.md and PI_FIX.txt tell an operator to copy. It
# carried the pre-203/EXEC kiosk unit for two days beside the fixed one, so the
# documented repair path could reinstall the bug the fix removed.
def test_the_two_shipped_copies_of_the_units_have_not_drifted() -> None:
    assert LEGACY_UNIT_DIR.is_dir(), "docs reference robot/systemd/, so it must exist"
    drift: list[str] = []
    for unit in _units():
        twin = LEGACY_UNIT_DIR / unit.name
        if not twin.is_file():
            drift.append(f"{unit.name}: missing from robot/systemd/")
        elif twin.read_bytes() != unit.read_bytes():
            drift.append(f"{unit.name}: contents differ")
    assert not drift, f"operators copying robot/systemd/ would install: {drift}"


# The board's live /etc copy of shresth-robot.service still names /dev/ttyACM0 and
# gets the pinned name from 60-uart-symlink.conf instead. Both install paths have
# to land on the symlink, so neither file can be the one that quietly regresses.
def _env_map(text: str) -> dict[str, str]:
    """Environment= values, last definition winning, as systemd applies them."""
    found: dict[str, str] = {}
    for match in re.finditer(r"^Environment=(.+)$", text, re.MULTILINE):
        blob = match.group(1).strip()
        if "=" in blob:
            key, value = blob.split("=", 1)
            found[key.strip()] = value.strip().strip('"')
    return found


def _env_map_value(text: str, key: str) -> str:
    match = re.search(rf"^{key}=(.+)$", text, re.MULTILINE)
    assert match
    return match.group(1).strip()


def _robot_unit_and_dropins() -> dict[str, str]:
    files = {
        "shresth-robot.service": (UNIT_DIR / "shresth-robot.service").read_text(
            encoding="utf-8")
    }
    assert DROPIN_DIR.is_dir(), (
        f"{DROPIN_DIR} is missing, so the OOM guard and the port pin ship with "
        "nothing that installs them"
    )
    for dropin in sorted(DROPIN_DIR.glob("*.conf")):
        files[dropin.name] = dropin.read_text(encoding="utf-8")
    return files


def test_every_artifact_that_sets_the_uart_port_agrees_on_the_pinned_name() -> None:
    ports = {
        name: _env_map(text).get("PIEBOT_UART_PORT")
        for name, text in _robot_unit_and_dropins().items()
        if "PIEBOT_UART_PORT" in _env_map(text)
    }
    assert ports, "no shipped artifact pins the ESP32 port"
    distinct = set(ports.values())
    assert len(distinct) == 1, f"artifacts disagree on the port: {ports}"
    port = distinct.pop()
    assert not re.fullmatch(r"/dev/ttyACM\d+", port), (
        f"{port} is an enumeration index; {sorted(ports)} must use the symlink"
    )


def test_the_ai_worker_is_never_the_oom_victim() -> None:
    """The robot service owns the heartbeat the ESP32 watchdog reads.

    Measured 2026-10-13: a 3B model turn drove MemAvailable to 109 MB on this
    4 GB board. Under that pressure the kernel picks a victim, and the victim it
    must never pick is the process holding /dev/ttyACM0.
    """
    texts = _robot_unit_and_dropins()
    adjust = [
        int(_env_map_value(text, "OOMScoreAdjust"))
        for text in texts.values()
        if "OOMScoreAdjust" in text
    ]
    assert adjust, "no shipped artifact sets OOMScoreAdjust for the robot service"
    assert all(value < 0 for value in adjust), (
        f"OOMScoreAdjust must make the robot LESS liable to be killed, got {adjust}"
    )


# An artifact nobody tells the operator to install is an artifact that goes missing
# on the next SD card. These three were hand-installed under /etc on 2026-10-14 and
# existed nowhere in the repo, so a rebuild would have silently lost them.
def test_the_operator_runbook_installs_every_boot_artifact() -> None:
    assert RUNBOOK.is_file(), f"{RUNBOOK} is gone, so the apply steps are undocumented"
    raw = RUNBOOK.read_bytes()
    encoding = "utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8"
    text = RUNBOOK.read_text(encoding=encoding)
    required = ["99-shresth-esp32.rules", "shresth-robot.service.d",
                "udevadm control --reload-rules", "systemctl daemon-reload",
                "60-piebot-persistent-journal.conf", "Storage=persistent"]
    missing = [item for item in required if item not in text]
    assert not missing, f"APPLY_PI.md never installs: {missing}"


def test_the_journal_outlives_the_reboot_it_has_to_explain() -> None:
    """A board that resets itself has to be able to say why it did.

    The Pi hardware watchdog is enabled distro-wide at
    `RuntimeWatchdogSec=1m`, so a stall reboots the board with no message. On
    2026-10-16 that happened at 00:40 and journald was still on its `Storage=auto`
    default with no /var/log/journal: the whole previous boot lived in
    /run/log/journal and was gone with it, and rsyslog is not installed either, so
    the reset left nothing to read. `SystemMaxUse` is the counterweight - this is a
    microSD card, and an unbounded journal trades a diagnosable reboot for an
    unbootable robot.
    """
    assert JOURNALD_DIR.is_dir(), f"missing {JOURNALD_DIR}"
    dropins = sorted(JOURNALD_DIR.glob("*.conf"))
    assert dropins, f"{JOURNALD_DIR} ships nothing, so persistence is not deployable"
    for dropin in dropins:
        text = dropin.read_text(encoding="utf-8")
        assert re.search(r"^Storage=persistent$", text, re.MULTILINE), (
            f"{dropin.name} does not set Storage=persistent"
        )
        limit = re.search(r"^SystemMaxUse=(\d+)([KMGT]?)$", text, re.MULTILINE)
        assert limit, f"{dropin.name} leaves the journal size unbounded"
        megabytes = int(limit.group(1)) * {"": 1 / (1024 * 1024), "K": 1 / 1024,
                                          "M": 1, "G": 1024}[limit.group(2)]
        assert 0 < megabytes <= 512, (
            f"{dropin.name} caps the journal at {megabytes:.0f}M, which is too much "
            "for the boot card"
        )

