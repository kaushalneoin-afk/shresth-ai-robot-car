"""Bench harness for the voice pipeline: microphone -> STT -> TTS -> speaker.

Runs against the real devices configured in configs/robot.default.yaml and
prints one verdict per stage. It never sends a motor command, so it is safe to
run with the robot powered.

    python3 scripts/voice_bench.py --speak "hello" --listen 3
"""
from __future__ import annotations

import argparse
import array
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config.loader import load_robot_config  # noqa: E402
from app.voice.hardware import build_voice_orchestrator  # noqa: E402


def _rms(pcm: bytes) -> float:
    samples = array.array("h")
    samples.frombytes(pcm[: len(pcm) - len(pcm) % 2])
    return math.sqrt(sum(v * v for v in samples) / len(samples)) if samples else 0.0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--listen", type=float, default=3.0,
                        help="seconds to record (0 skips the microphone stage)")
    parser.add_argument("--speak", default="Hello, the microphone test is complete.",
                        help="phrase to synthesize and play")
    parser.add_argument("--speaker", default="", help="override the ALSA output spec")
    args = parser.parse_args()

    config = load_robot_config()
    config.voice.enabled = True
    if args.speaker:
        config.voice.speaker_device = args.speaker
    orchestrator, stages = build_voice_orchestrator(config)

    print("voice stages (from config + live device probe):")
    for name, verdict in stages.items():
        print(f"  {name:<8} {verdict}")

    failures: list[str] = []

    wav = b""
    if orchestrator.tts.simulated:
        failures.append("tts: engine unavailable")
        print("\nTTS  FAIL  no espeak-ng")
    else:
        wav = orchestrator.tts.synthesize(args.speak)
        ok = bool(wav) and wav[:4] == b"RIFF"
        print(f"\nTTS  {'PASS' if ok else 'FAIL'}  "
              f"{len(wav)} WAV bytes (error: {getattr(orchestrator.tts, 'last_error', '')})")
        if not ok:
            failures.append("tts: synthesis produced no audio")

    if wav and not orchestrator.speaker.simulated:
        orchestrator.speaker.play(wav)
        played = orchestrator.speaker.last_play
        print(f"PLAY {'PASS' if played.get('ok') else 'FAIL'}  "
              f"device={played.get('device')} bytes={played.get('bytes')} "
              f"elapsed={played.get('elapsed_s')}s "
              f"audible={played.get('audible')} "
              f"(error: {orchestrator.speaker.last_error})")
        if not played.get("ok"):
            failures.append("playback: aplay rejected the samples")
        print("     NOTE  aplay returning 0 proves the device accepted the"
              " samples, not that sound came out. Confirm by ear.")

    if args.listen > 0:
        if orchestrator.mic.simulated:
            failures.append("mic: no capture device")
            print("\nMIC  FAIL  no capture device")
        else:
            pcm = orchestrator.mic.record(duration=args.listen)
            bytes_expected = int(config.voice.sample_rate * args.listen) * 2
            filled = len(pcm) >= bytes_expected * 0.5
            print(f"\nMIC  {'PASS' if filled else 'FAIL'}  "
                  f"device={orchestrator.mic.device} {len(pcm)} of ~{bytes_expected}"
                  f" bytes rms={_rms(pcm):.1f} "
                  f"(error: {orchestrator.mic.last_error})")
            if not filled:
                failures.append("mic: buffer incomplete")
            elif orchestrator.stt.simulated:
                print("STT  n/a   no engine installed, so the clip was not transcribed")
            else:
                try:
                    text = orchestrator.stt.transcribe(pcm)
                    print(f"STT  PASS  transcribed {len(pcm)} bytes -> "
                          f"{text!r} (silence transcribes as empty text, which is"
                          f" a pass for the engine)")
                except Exception as exc:  # noqa: BLE001 - the bench must report it
                    failures.append(f"stt: {exc}")
                    print(f"STT  FAIL  {type(exc).__name__}: {exc}")

    print("\n" + ("VOICE BENCH: FAIL\n  " + "\n  ".join(failures) if failures
                  else "VOICE BENCH: every stage that was asked for produced real output"))
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
