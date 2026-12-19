"""Install, validate and hear the Sarvam Bulbul Hindi voice, in that order.

The voice is already configured (`voice.tts_engine: sarvam`) and the service
already reads `SARVAM_API_KEY` from `secrets/sarvam.env`, but no credential has
ever been installed on this board, so Bulbul has never spoken a word on it. This
script is the missing step, in the order the facts have to be established:

    status   what the config selects and what the environment actually carries
    check    one real request to api.sarvam.ai, answered with its own words
    say      the same sentence through the RUNNING service and its real speaker
    restart  a shortcut for `sudo systemctl restart shresth-robot.service`

Nothing here reaches the motors. The credential is only ever read from a
terminal prompt or the environment file; it is never written to a log, printed,
or stored in the repository, and the value never appears in argv (an argv
argument is visible in another user's `ps`).

Usage on the Pi, from `~/piebot`:

    venv/bin/python scripts/sarvam_setup.py                 # status + check
    venv/bin/python scripts/sarvam_setup.py --set-key       # paste the key once
    venv/bin/python scripts/sarvam_setup.py --restart --say # after installing it
"""
from __future__ import annotations

import argparse
import io
import os
import subprocess
import sys
import time
import wave
from getpass import getpass
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from app.config.loader import load_robot_config  # noqa: E402
from app.ui.status import StatusClient, resolve_socket_path  # noqa: E402
from app.voice.hardware import SarvamTTS  # noqa: E402

SERVICE = "shresth-robot.service"
KEY_FILE = _ROOT / "secrets" / "sarvam.env"
# The sentence the operator asked for as the acceptance test, kept verbatim.
TEST_SENTENCE = ("नमस्ते! मेरा नाम श्रेष्ठ है। मैं आपका स्मार्ट रोबोट सहायक हूँ। "
                 "बताइए, आज मैं आपकी क्या मदद कर सकता हूँ?")


def _voice_tts() -> SarvamTTS:
    """The exact object the running service builds, minus every device.

    Deliberately not `build_voice_orchestrator`: that opens the microphone, and
    the service owns it. This holds the device lock only long enough to play.
    """
    voice = load_robot_config().voice
    return SarvamTTS(voice=voice.tts_voice,
                     words_per_minute=voice.tts_words_per_minute,
                     pitch=voice.tts_pitch, pitch_range=voice.tts_pitch_range,
                     timeout_s=voice.timeout_s, speaker=voice.sarvam_speaker,
                     language=voice.sarvam_language, model=voice.sarvam_model,
                     sample_rate=voice.sarvam_sample_rate, pace=voice.sarvam_pace,
                     request_timeout_s=voice.sarvam_timeout_s,
                     key_env=voice.sarvam_key_env)


def _installed_key(key_env: str) -> tuple[str, str]:
    """The credential and where it came from, preferring the live environment."""
    from_environ = os.environ.get(key_env, "").strip()
    if from_environ:
        return from_environ, "environment"
    if KEY_FILE.is_file():
        for line in KEY_FILE.read_text(encoding="utf-8").splitlines():
            name, _, value = line.partition("=")
            if name.strip() == key_env and value.strip():
                return value.strip(), str(KEY_FILE)
    return "", ""


def _write_key_file(key_env: str, key: str) -> None:
    """Store the credential the way the unit already looks for it, at mode 0600."""
    KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
    if KEY_FILE.is_file() and KEY_FILE.stat().st_size > len(key_env) + 2:
        backup = KEY_FILE.with_name(f"{KEY_FILE.name}.bak-{time.strftime('%Y%m%d-%H%M')}")
        backup.write_bytes(KEY_FILE.read_bytes())
        print(f"  kept the previous file at {backup.name}")
    KEY_FILE.write_text(f"{key_env}={key}\n", encoding="utf-8")
    KEY_FILE.chmod(0o600)
    print(f"  wrote {KEY_FILE} (0600, {len(key)} characters, value not shown)")


def _clip_facts(audio: bytes) -> str:
    """A one-line description of the bytes the cloud sent back."""
    if audio[:4] != b"RIFF":
        return f"{len(audio)} bytes, not a WAV"
    with wave.open(io.BytesIO(audio), "rb") as handle:
        return (f"{len(audio)} bytes {handle.getnchannels()}ch "
                f"{handle.getsampwidth() * 8}-bit {handle.getframerate()} Hz "
                f"{handle.getnframes() / max(handle.getframerate(), 1):.2f} s")


def status(tts: SarvamTTS) -> bool:
    key, source = _installed_key(tts.key_env)
    print(f"selected voice : {tts.voice_id()}")
    print(f"credential     : "
          f"{f'{len(key)} characters from {source}' if key else 'NOT SET'}")
    print(f"service verdict: {tts.status()}")
    return bool(key)


def check(tts: SarvamTTS) -> bool:
    """Ask api.sarvam.ai once, with the key this process can see."""
    key, _ = _installed_key(tts.key_env)
    if not key:
        print("check          : SKIPPED - no credential to ask with. Run "
              "--set-key, then restart the service.")
        return False
    os.environ[tts.key_env] = key
    print(f"check          : asking for {len(TEST_SENTENCE)} characters ...")
    audio = tts.synthesize(TEST_SENTENCE)
    if tts.last_source != "sarvam":
        print(f"check          : FAILED ({tts.last_error})")
        print("                 The clip above came from espeak-ng, not Bulbul.")
        return False
    print(f"check          : OK http={tts.last_http} {tts.last_request_ms} ms")
    print(f"                 {_clip_facts(audio)}")
    return True


def restart() -> bool:
    print(f"restart        : sudo systemctl restart {SERVICE}")
    return subprocess.call(["sudo", "systemctl", "restart", SERVICE]) == 0


def say(wait_s: float = 12.0) -> bool:
    """Speak through the running service, then show what its voice reported.

    The status socket is the only way to make the robot say a sentence without
    taking the microphone from the service, and the `tts=` line it writes is the
    evidence: it names the voice that made the clip and refuses to call a
    fallback clip Bulbul.
    """
    client = StatusClient(str(resolve_socket_path(None)), timeout_s=5.0)
    if not client.connect():
        print(f"say            : could not reach the status socket "
              f"({client.last_error})")
        return False
    client.send({"cmd": "say", "text": TEST_SENTENCE})
    client.close() if hasattr(client, "close") else None
    print(f"say            : sent, listening to the journal for {wait_s:.0f} s ...")
    time.sleep(wait_s)
    log = subprocess.run(
        ["journalctl", "-u", SERVICE, "--since", f"-{int(wait_s) + 5} sec",
         "--no-pager", "-o", "cat"],
        capture_output=True, text=True)
    lines = [line for line in log.stdout.splitlines() if "tts=" in line]
    for line in lines[-4:]:
        print(f"  {line[:200]}")
    if not lines:
        print("  no tts= line yet: the announcement may still be queued, or the "
              "service was restarted after it was sent.")
    return any("tts=sarvam" in line and "FAILED" not in line for line in lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--set-key", action="store_true",
                        help="prompt for the credential and store it at 0600")
    parser.add_argument("--restart", action="store_true",
                        help="restart the robot service (sudo asks for the password)")
    parser.add_argument("--say", action="store_true",
                        help="speak the test sentence through the running service")
    args = parser.parse_args()

    tts = _voice_tts()
    if args.set_key:
        key = getpass(f"{tts.key_env} (input hidden): ").strip()
        if not key:
            print("refused: an empty key is not a credential.")
            return 2
        _write_key_file(tts.key_env, key)
        os.environ[tts.key_env] = key
    have_key = status(tts)
    ok = check(tts) if have_key else False
    if args.restart:
        ok = restart() and ok
    if args.say:
        ok = say() and ok
    if not ok:
        print("\nBulbul is not speaking yet. The service must be restarted after a "
              "new credential, and the exact reason is in the lines above.")
        return 1
    print("\nBulbul answered. If the speaker stayed silent, the clip reached the "
          "board but not the jack - check `voice.speaker_device`.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
