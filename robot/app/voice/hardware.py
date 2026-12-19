"""Real ALSA voice backends: arecord, aplay, espeak-ng, vosk and Sarvam Bulbul.

Every stage reports what it actually did. A missing tool or model degrades that
one stage to a mock and says which, so the screen can show "microphone real,
TTS missing" instead of one green row hiding four lies.

Nothing here touches a motor. Voice produces text and speaks text; the safety
path is the deterministic command chain in app.main.
"""
from __future__ import annotations

import array
import base64
import io
import json
import logging
import math
import os
import re
import select
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
import wave
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from app.audio.devices import capture_devices, playback_devices
from app.voice import (
    Microphone,
    MockMicrophone,
    MockSpeaker,
    MockSpeechToText,
    MockTextToSpeech,
    Speaker,
    SpeechToText,
    TextToSpeech,
    VoiceOrchestrator,
    VoiceRecognitionError,
)

logger = logging.getLogger("robot.voice.hardware")


def _tool(*names: str) -> str | None:
    for name in names:
        found = shutil.which(name)
        if found:
            return found
    return None


def _rms16(pcm: bytes) -> float:
    """Root-mean-square of s16le PCM. `audioop` is gone in Python 3.13."""
    samples = array.array("h")
    samples.frombytes(pcm[: len(pcm) - len(pcm) % 2])
    if not samples:
        return 0.0
    return math.sqrt(sum(v * v for v in samples) / len(samples))


def _percentile(values: list[float], q: float) -> float:
    """Nearest-rank percentile. No numpy on a Pi that is already out of RAM."""
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, math.ceil(q * len(ordered)) - 1))
    return float(ordered[index])


# Names that mean "this microphone belongs to a camera". Capturing the webcam's
# array while libcamera streams the same USB device wedged the board (2026-10-12),
# so it is never the automatic choice when another capture node exists.
_CAMERA_MARKERS = ("camera", "webcam")


def resolve_mic_device(spec: str = "", preferred_name: str = "") -> str:
    """Pick the capture device to record from. Never picks all of them.

    A card number is not a stable identity: the 2026-11-01 USB re-wiring moved the
    webcam to card 3 and the microphone to card 4, and `plughw:3,0` quietly became
    the wrong device. So the configured name wins, and an empty name refuses to
    trust ALSA's ordering - it takes the first node that is not a camera's.
    """
    if spec:
        return spec
    devices = capture_devices()
    if not devices:
        return ""
    needle = " ".join((preferred_name or "").lower().split()).strip()
    if needle:
        for device in devices:
            name = " ".join(device.name.lower().split())
            if name and (needle in name or name in needle):
                return device.spec
        logger.warning("capture device named %r is not present; %s",
                       preferred_name, [d.name for d in devices])
    for device in devices:
        name = " ".join(device.name.lower().split())
        if not any(marker in name for marker in _CAMERA_MARKERS):
            return device.spec
    return devices[0].spec


def resolve_speaker_device(spec: str = "") -> str:
    if spec:
        return spec
    devices = playback_devices()
    return devices[0].spec if devices else ""


def optimize_mic_mixer(device: str) -> None:
    """Best-effort capture volume and AGC initialization for the USB microphone."""
    if not _tool("amixer") or not device:
        return
    match = re.search(r"(?:plug)?hw:(\d+)", device)
    if not match:
        return
    card = match.group(1)
    try:
        # numid=3 is Mic Capture Volume (147 = max / -0.94 dB on iBall 360Meet X / UACDemoV1.0)
        subprocess.run(["amixer", "-c", card, "cset", "numid=3", "147"],
                       capture_output=True, timeout=1.0)
        # numid=4 is Auto Gain Control (AGC)
        subprocess.run(["amixer", "-c", card, "cset", "numid=4", "on"],
                       capture_output=True, timeout=1.0)
        # numid=2 is Mic Capture Switch
        subprocess.run(["amixer", "-c", card, "cset", "numid=2", "on"],
                       capture_output=True, timeout=1.0)
    except Exception:
        pass


class AlsaMicrophone(Microphone):
    """Capture through arecord. Returns raw s16le PCM at the configured rate."""

    simulated = False

    def __init__(self, sample_rate: int = 16_000, channels: int = 1,
                 device: str = "", duration_s: float = 3.0,
                 timeout_s: float = 10.0, preferred_name: str = "") -> None:
        self.sample_rate = int(sample_rate)
        self.channels = max(1, int(channels))
        self.device = resolve_mic_device(device, preferred_name)
        self.duration_s = max(1, int(round(duration_s)))
        self.timeout_s = float(timeout_s)
        self.last_error = ""
        # Bytes the most recent call handed to the recogniser. The status screen
        # uses this as the microphone evidence while the listener owns the
        # device, because a second probe cannot open it at the same time.
        self.last_bytes = 0
        # Whether the device itself delivered samples, whatever the room did.
        # An energy-gated capture in a quiet room returns no audio (last_bytes
        # 0) while the microphone is very much alive, and the screen must not
        # call that a dead microphone.
        self.last_capture_ok: bool | None = None
        # Why the most recent gated capture did or did not produce audio:
        # {"reason": "", "voiced_s": 1.75, "seconds": 2.5, "threshold": 1200}.
        # A turn that produced nothing has to say whether the room was quiet, the
        # voice was too brief, or the device never opened - those are different
        # faults and only one of them is the robot's.
        self.last_gate: dict[str, Any] = {}
        # Chunk-RMS percentiles from the most recent `noise_floor()` call.
        self.last_noise_floor: dict[str, float] = {}
        self.expected_bytes = int(self.sample_rate * self.duration_s) * 2 * self.channels

    def is_available(self) -> bool:
        return bool(_tool("arecord") and self.device)

    def record(self, duration: float | None = None, timeout: float = 5.0) -> bytes:
        if not self.is_available():
            self.last_error = "no capture device"
            self.last_bytes = 0
            self.last_capture_ok = False
            return b""
        seconds = self.duration_s if duration is None else max(1, int(round(duration)))
        command = ["arecord", "-q", "-D", self.device, "-t", "raw", "-f", "S16_LE",
                   "-r", str(self.sample_rate), "-c", str(self.channels),
                   "-d", str(seconds)]
        try:
            proc = subprocess.run(command, capture_output=True,
                                  timeout=max(timeout, self.timeout_s, seconds + 5.0))
        except (OSError, subprocess.TimeoutExpired) as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"
            self.last_bytes = 0
            self.last_capture_ok = False
            return b""
        if proc.returncode != 0:
            self.last_error = proc.stderr.decode("utf-8", "replace").strip()[:200]
            self.last_bytes = 0
            self.last_capture_ok = False
            return b""
        self.last_error = ""
        self.last_bytes = len(proc.stdout or b"")
        self.last_capture_ok = self.last_bytes > 0
        return proc.stdout or b""

    def record_gated(self, *, max_s: float = 6.0, silence_s: float = 0.7,
                     threshold: float = 400.0, timeout: float = 5.0,
                     min_voiced_s: float = 0.0,
                     on_chunk: Any = None) -> bytes:
        """Capture one whole utterance instead of a blind slice of the room.

        arecord streams into this thread; chunks are read until one is loud
        enough to be speech, then collection continues until the voice stops
        (`silence_s` of quiet chunks) or `max_s` runs out. The chunks just
        before the onset are kept, so the first syllable is not lost.

        `min_voiced_s` is the shortest stretch of loud audio that can be a
        sentence. A door, a fan blade or the robot's own speaker crossing the
        floor for 0.25 s is an event, not an instruction, and handing it to Vosk
        is how noise became an answer.

        `on_chunk` is called with every chunk of the utterance, in order, as it
        is collected - the kept lead-in first, at the moment the voice starts.
        That is what lets the recogniser decode while the operator is still
        talking instead of after, so it is handed the raw chunk and is given no
        way to hold this loop up.

        Returns b"" when nobody spoke inside the budget or the voice was briefer
        than the bar, which the caller turns into a timeout - a quiet room is not
        a transcript.
        """
        if not self.is_available():
            self.last_error = "no capture device"
            self.last_bytes = 0
            self.last_capture_ok = False
            self.last_gate = {"reason": "no capture device", "voiced_s": 0.0,
                              "seconds": 0.0, "threshold": float(threshold)}
            return b""
        chunk_s = _CHUNK_S
        chunk_bytes = int(self.sample_rate * chunk_s) * 2 * self.channels
        preroll = max(2, int(round(0.5 / _CHUNK_S)))  # half a second of lead-in
        budget_s = float(timeout)  # Respect the caller's timeout - don't force 2s
        onset_deadline = time.monotonic() + budget_s
        hard_deadline = time.monotonic() + budget_s
        command = ["arecord", "-q", "-D", self.device, "-t", "raw", "-f", "S16_LE",
                   "-r", str(self.sample_rate), "-c", str(self.channels)]
        proc = None
        audio: list[bytes] = []
        delivered = 0  # bytes the device streamed, speech or silence
        try:
            proc = subprocess.Popen(command, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL)
            assert proc.stdout is not None
            lead: list[bytes] = []
            started = False
            onset_at: float | None = None
            quiet = 0.0
            voiced = 0  # chunks at or over the floor, once the utterance began
            try:
                fd = proc.stdout.fileno()
            except (AttributeError, OSError, ValueError):
                # A pipe stand-in without a real descriptor falls back to a
                # plain read; end-of-stream (b"") is still the exit signal.
                fd = None
            while time.monotonic() < hard_deadline:
                # Never block in read(): a device that stops streaming would
                # otherwise leave this `arecord` alive holding the microphone
                # for the life of the process, and every later window would
                # report a quiet room while the node was actually busy.
                if fd is not None:
                    wait = min(0.25, max(0.0, hard_deadline - time.monotonic()))
                    try:
                        ready, _, _ = select.select([fd], [], [], wait)
                    except (OSError, ValueError):
                        break
                    if not ready:
                        continue
                data = proc.stdout.read(chunk_bytes)
                if not data:
                    break
                delivered += len(data)
                loud = _rms16(data) >= threshold
                if not started:
                    if time.monotonic() > onset_deadline and not loud:
                        # Nobody spoke, but the microphone was streaming the
                        # whole time: that is a quiet room, not a dead device.
                        self.last_error = ""
                        self.last_bytes = 0
                        self.last_capture_ok = delivered > 0
                        self.last_gate = {"reason": "quiet room", "voiced_s": 0.0,
                                          "seconds": 0.0,
                                          "threshold": float(threshold)}
                        return b""
                    if loud:
                        started = True
                        # When the first syllable was seen, not when it was
                        # spoken: the caller uses this to tell the robot's own
                        # voice (which begins with its playback) from a person
                        # (whose onset lands wherever they choose). The pipe
                        # and chunk add at most a chunk of lateness, which the
                        # caller's tail allowance already covers.
                        onset_at = time.monotonic()
                        voiced = 1
                        # `timeout` is the onset budget, not the sentence
                        # length. Once the first syllable lands, the capture
                        # runs to `max_s`; keeping the 0.3 s poll deadline here
                        # cut every phrase after ~0.2 s, which is why whole
                        # questions reached Vosk as fragments.
                        hard_deadline = time.monotonic() + max_s
                        audio = lead[-preroll:] + [data]
                        if on_chunk is not None:
                            for held in audio:
                                on_chunk(held)
                        continue
                    lead.append(data)
                    if len(lead) > preroll:
                        lead.pop(0)
                    continue
                audio.append(data)
                if on_chunk is not None:
                    on_chunk(data)
                if loud:
                    quiet = 0.0
                    voiced += 1
                else:
                    quiet += chunk_s
                    if quiet >= silence_s:
                        break
                if len(audio) * chunk_s >= max_s:
                    break
        except OSError as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"
            self.last_bytes = 0
            self.last_capture_ok = False
            self.last_gate = {"reason": "capture failed", "voiced_s": 0.0,
                              "seconds": 0.0, "threshold": float(threshold)}
            return b""
        finally:
            if proc is not None and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
            if proc is not None and proc.stdout is not None:
                proc.stdout.close()

        pcm = b"".join(audio)
        voiced_s = round(voiced * chunk_s, 3)
        reason = ""
        if voiced == 0:
            reason = "quiet room"
        elif voiced_s < max(0.0, float(min_voiced_s)):
            reason = "too brief to be speech"
        self.last_error = ""
        self.last_bytes = 0 if reason else len(pcm)
        self.last_capture_ok = delivered > 0
        self.last_gate = {"reason": reason, "voiced_s": voiced_s,
                          "seconds": round(len(audio) * chunk_s, 3),
                          "threshold": float(threshold),
                          "onset_at": round(onset_at, 3) if onset_at else None}
        return b"" if reason else pcm

    def noise_floor(self, sample_s: float = 2.0) -> dict[str, float]:
        """Measure what the room sounds like when nobody is talking.

        `mic_silence_rms` is one number from one microphone in one position, and
        trusting it forever is what let a re-wired USB card turn every silent
        window into a spoken answer. So read the actual floor at start-up: chunk
        it the way the gate chunks it, and report the percentiles.

        Returns {} when the device could not be opened - the caller then keeps
        the configured floor rather than inventing one. It says nothing about a
        room with people in it; the operator is told to stay quiet for the sample.
        """
        self.last_noise_floor = {}
        if not self.is_available() or sample_s <= 0:
            return {}
        chunk_s = _CHUNK_S
        chunk_bytes = int(self.sample_rate * chunk_s) * 2 * self.channels
        chunks = max(4, int(round(sample_s / chunk_s)))
        command = ["arecord", "-q", "-D", self.device, "-t", "raw", "-f", "S16_LE",
                   "-r", str(self.sample_rate), "-c", str(self.channels),
                   "-d", str(max(1, int(round(sample_s))))]
        levels: list[float] = []
        proc = None
        try:
            proc = subprocess.Popen(command, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL)
            assert proc.stdout is not None
            deadline = time.monotonic() + sample_s + 5.0
            while len(levels) < chunks and time.monotonic() < deadline:
                data = proc.stdout.read(chunk_bytes)
                if not data:
                    break
                levels.append(_rms16(data))
        except OSError as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"
            return {}
        finally:
            if proc is not None and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
            if proc is not None and proc.stdout is not None:
                proc.stdout.close()

        if len(levels) < 4:
            # Too few chunks to trust a percentile. A failed sample must not
            # quietly lower the gate the previous sample earned.
            self.last_error = self.last_error or "noise floor sample too short"
            return {}
        floor = {
            "min": round(min(levels), 1),
            "p50": round(_percentile(levels, 0.50), 1),
            "p95": round(_percentile(levels, 0.95), 1),
            "max": round(max(levels), 1),
            "chunks": float(len(levels)),
        }
        self.last_noise_floor = floor
        return floor


class AlsaSpeaker(Speaker):
    """Playback through aplay. `play` proves the device accepted the samples.

    It cannot prove sound came out of a physical speaker, so every success is
    recorded with audible="unverified"; the bench test is what closes that gap.
    """

    simulated = False

    def __init__(self, sample_rate: int = 16_000, channels: int = 1,
                 device: str = "", volume: float = 0.8,
                 timeout_s: float = 10.0) -> None:
        self.sample_rate = int(sample_rate)
        self.channels = max(1, int(channels))
        self.device = resolve_speaker_device(device)
        self.timeout_s = float(timeout_s)
        self.last_error = ""
        self.last_play: dict[str, Any] = {}
        self._proc: subprocess.Popen | None = None
        self.set_volume(volume)

    def is_available(self) -> bool:
        return bool(_tool("aplay") and self.device)

    def set_volume(self, volume: float) -> float:
        return super().set_volume(volume)

    def _apply_gain(self, pcm: bytes) -> bytes:
        volume = self.get_volume()
        if volume >= 0.999:
            return pcm
        samples = array.array("h")
        samples.frombytes(pcm[: len(pcm) - len(pcm) % 2])
        for i, value in enumerate(samples):
            samples[i] = max(-32_768, min(32_767, int(value * volume)))
        return samples.tobytes()

    def play(self, audio: bytes, check_interrupt: Callable[[], bool] | None = None) -> None:
        if not audio:
            return
        if not self.is_available():
            self.last_error = "no playback device"
            return
        is_wav = audio[:4] == b"RIFF"
        if is_wav:
            handle = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
            with handle:
                handle.write(audio)
                path = handle.name
            command = ["aplay", "-q", "-D", self.device, path]
        else:
            command = ["aplay", "-q", "-D", self.device, "-t", "raw", "-f", "S16_LE",
                       "-r", str(self.sample_rate), "-c", str(self.channels)]
            audio = self._apply_gain(audio)
        started = time.monotonic()
        proc: subprocess.Popen | None = None
        try:
            # Popen rather than run(): `stop()` has to be able to kill playback
            # from another thread while this call is still blocking, so the
            # process handle has to be visible while it lives.
            proc = subprocess.Popen(command,
                                    stdin=None if is_wav else subprocess.PIPE,
                                    stdout=subprocess.DEVNULL,
                                    stderr=subprocess.PIPE)
            self._proc = proc
            # Poll instead of communicate(): check_interrupt lets the operator
            # cut in mid-speech. Poll every 50 ms so interruption is responsive.
            # The WAV path needs the same poll as the raw one: espeak-ng hands
            # back a WAV, so treating WAV as "one blocking read" made every
            # spoken sentence uninterruptible - the listener could hear an
            # operator and the clip still ran to its last sample.
            deadline = started + self.timeout_s + 30.0
            if is_wav:
                while proc.poll() is None:
                    if check_interrupt is not None and check_interrupt():
                        proc.kill()
                        break
                    if time.monotonic() >= deadline:
                        proc.kill()
                        break
                    time.sleep(0.05)
                _, err = proc.communicate()
            else:
                # For raw audio, write stdin then poll for completion, checking
                # for interruption between polls.
                stdin_thread_done = False
                def _write_stdin():
                    nonlocal stdin_thread_done
                    try:
                        proc.stdin.write(audio)
                        proc.stdin.close()
                    except (BrokenPipeError, OSError):
                        pass
                    stdin_thread_done = True
                stdin_thread = threading.Thread(target=_write_stdin, daemon=True)
                stdin_thread.start()
                while proc.poll() is None:
                    if check_interrupt is not None and check_interrupt():
                        proc.kill()
                        break
                    time.sleep(0.05)
                stdin_thread.join(timeout=5.0)
                _, err = proc.communicate()
            ok = proc.returncode == 0
            self.last_error = "" if ok else \
                (err or b"").decode("utf-8", "replace").strip()[:200]
            self.last_play = {
                "device": self.device,
                "bytes": len(audio),
                "format": "wav" if is_wav else "raw",
                "ok": ok,
                "elapsed_s": round(time.monotonic() - started, 3),
                "audible": "unverified",
            }
        except (OSError, subprocess.TimeoutExpired) as exc:
            if proc is not None:
                proc.kill()
            self.last_error = f"{type(exc).__name__}: {exc}"
            self.last_play = {"device": self.device, "bytes": len(audio), "ok": False,
                              "audible": "no"}
        finally:
            self._proc = None
            if is_wav:
                Path(path).unlink(missing_ok=True)

    def stop(self) -> None:
        """Kill the aplay in progress, if any. Safe to call at any time."""
        proc = self._proc
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                proc.kill()


# The gate's read granularity, in seconds. One `arecord` chunk is what the
# energy floor is measured over, so this one number bounds both complaints: an
# onset is seen at worst one chunk after the first sound, and the utterance ends
# at worst one chunk after the tail silence is full. Halving it halves the dead
# time at both ends, and `_rms16` over 1600 samples is nothing beside the decode
# that follows. `noise_floor` chunks identically, because a bar derived from a
# different window than the gate uses is not that bar.
_CHUNK_S = 0.10

# The voice that pronounces Latin script inside a Hindi sentence. eSpeak's `hi`
# reads Latin letters by their Hindi letter-names, so a waypoint or an object label
# embedded in Devanagari comes out as gibberish; a `<lang>` switch keeps the single
# voice identity the operator asked for while giving the English run its English
# sounds. Measured on the Pi 2026-11-02 with espeak-ng 1.52.0:
#   -v hi -m -x  "नमस्ते <lang xml:lang=en-in>w2</lang> जा रहा हूँ"
#     ->  n@m'Vste: (en)d'Vb@Lj,u:(hi) d'o: J'a: r,@2Ha: Hu~
# Hindi for the sentence, "double you two" for the name, one clip.
LATIN_LANG = "en-in"

_DEVANAGARI = re.compile(r"[\u0900-\u097F]")
_LATIN_LETTER = re.compile(r"[A-Za-z]")
# eSpeak's own language-switch markers in `-x` output. They are not mouth shapes,
# and left in they would be read as the phonemes `e` + `n` - a phantom vowel and a
# lip closure at every switch, and a word group the measured word count cannot match.
_LANG_MARKER = re.compile(r"\([A-Za-z]{2}(?:[-_][A-Za-z]{2,4})?\)")


def _xml_escape(text: str) -> str:
    """Only what SSML element content needs: the text is never trusted to be markup-free."""
    return (text.replace("&", "&amp;").replace("<", "&lt;")
                .replace(">", "&gt;"))


def to_ssml(text: str) -> str:
    """Plain speech -> eSpeak SSML, with each Latin-letter run switched to `LATIN_LANG`.

    Digits and punctuation stay with the base voice on purpose: `-v hi` reads "7.51"
    as the Hindi number, which is exactly what a spoken battery figure needs, while
    "bottle" must keep its English sounds. Runs are grouped by consecutive tokens so
    a whole English sentence costs one switch, not one per word.
    """
    parts = re.findall(r"\S+|\s+", text)
    runs: list[tuple[bool, list[str]]] = []
    for token in parts:
        latin = bool(_LATIN_LETTER.search(token)) and not _DEVANAGARI.search(token)
        if runs and runs[-1][0] == latin:
            runs[-1][1].append(token)
        else:
            runs.append((latin, [token]))
    body = "".join(
        f'<lang xml:lang="{LATIN_LANG}">{_xml_escape("".join(tokens))}</lang>'
        if latin else _xml_escape("".join(tokens))
        for latin, tokens in runs
    )
    return f"<speak>{body}</speak>"


class EspeakTTS(TextToSpeech):
    """espeak-ng synthesis to WAV bytes. Missing binary means unavailable."""

    simulated = False

    def __init__(self, voice: str = "en-in", words_per_minute: int = 150,
                 pitch: int = 50, pitch_range: int = 50,
                 timeout_s: float = 10.0) -> None:
        self.binary = _tool("espeak-ng", "espeak") or ""
        self.voice = voice
        self.words_per_minute = int(words_per_minute)
        self.pitch = int(pitch)
        self.pitch_range = int(pitch_range)
        self.timeout_s = float(timeout_s)
        self.last_error = ""

    def is_available(self) -> bool:
        return bool(self.binary)

    def _argv(self) -> list[str]:
        """The voice and its prosody, asked for identically every time.

        Both the clip and the phoneme pass go through here on purpose: a viseme
        timeline built from a differently-tuned delivery is a mouth that follows
        a sentence the robot did not say. `-m` is here for the same reason - both
        passes are handed the same SSML, so what is measured is what was spoken.
        """
        return [self.binary, "-v", self.voice, "-m",
                "-s", str(self.words_per_minute),
                "-p", str(self.pitch), "-P", str(self.pitch_range)]

    def espeak_clip(self, text: str) -> bytes:
        """One eSpeak rendering of `text`, or b"" with `last_error` set."""
        if not text or not self.is_available():
            self.last_error = "" if not text else "espeak-ng is not installed"
            return b""
        try:
            proc = subprocess.run(
                self._argv() + ["--stdout", to_ssml(text)],
                capture_output=True, timeout=self.timeout_s + 10.0,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"
            return b""
        if proc.returncode != 0 or not proc.stdout:
            self.last_error = proc.stderr.decode("utf-8", "replace").strip()[:200]
            return b""
        self.last_error = ""
        return proc.stdout

    def synthesize(self, text: str) -> bytes:
        return self.espeak_clip(text)

    # A phoneme pass costs one extra synthesis per word. It is affordable only
    # because it runs while the real clip is already playing, and it is bounded so
    # that a long answer cannot occupy a thread for a second and a half.
    TRACK_WORD_CAP = 24
    TRACK_BUDGET_S = 0.8

    def phonemes_for(self, text: str) -> str:
        """eSpeak's own phoneme mnemonics for `text`, or "" if it will not say.

        This is the only honest source of mouth shapes available on this board:
        the same engine that made the audio, asked the same question at the same
        rate. Guessing phonemes from spelling would put the mouth on the wrong
        syllable of every word an Indian-English voice does not pronounce the way
        it is written.
        """
        if not text or not self.is_available():
            return ""
        try:
            proc = subprocess.run(
                self._argv() + ["-w", os.devnull, "-x", to_ssml(text)],
                capture_output=True, timeout=self.timeout_s,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"
            return ""
        if proc.returncode != 0:
            return ""
        phonemes = proc.stdout.decode("utf-8", "replace").strip()
        # The `<lang>` switches this class introduces are echoed back as `(en)` /
        # `(hi)`. They carry no mouth shape and would break the word-count match the
        # timeline relies on, so they leave here and never reach viseme building.
        return _LANG_MARKER.sub("", phonemes).strip()

    @staticmethod
    def _duration_of(audio: bytes) -> float | None:
        """Seconds of audio in a WAV blob, or None if it is not one."""
        if audio[:4] != b"RIFF":
            return None
        try:
            with wave.open(io.BytesIO(audio)) as handle:
                rate = handle.getframerate()
                return handle.getnframes() / rate if rate else None
        except (wave.Error, EOFError, OSError):
            return None

    def word_durations(self, words: list[str],
                       budget_s: float | None = None) -> list[float] | None:
        """Seconds each word takes on this voice, or None if any word refused.

        Partial results are thrown away rather than padded: a timeline whose first
        four words are measured and whose last two are guessed drifts by exactly
        the amount that shows up as the mouth outrunning the voice.

        This measures with eSpeak even when the clip that is about to play came
        from a cloud voice, and it goes through `espeak_clip` rather than
        `synthesize` for that reason: one timed HTTPS request per word to measure
        a mouth shape would cost the sentence twenty round trips and still be
        scaled to the real clip's length afterwards.
        """
        budget = self.TRACK_BUDGET_S if budget_s is None else float(budget_s)
        deadline = time.monotonic() + budget
        out: list[float] = []
        for word in words:
            if time.monotonic() > deadline:
                return None
            duration = self._duration_of(self.espeak_clip(word))
            if duration is None or duration <= 0.0:
                return None
            out.append(duration)
        return out

    def phoneme_track(self, text: str, *, env: Sequence[float], rate: float,
                      duration_s: float) -> list[dict[str, Any]]:
        """The timed mouth shapes for a clip that is about to play.

        Empty means "the envelope alone drives the mouth", which is the behaviour
        this robot had before visemes; every failure below returns that rather
        than raising, because lip-sync is decoration and the voice is not.
        """
        from app.voice.visemes import build_timeline

        if not text or duration_s <= 0.0 or not self.is_available():
            return []
        words = text.split()[:self.TRACK_WORD_CAP]
        if not words:
            return []
        phonemes = self.phonemes_for(" ".join(words))
        if not phonemes:
            return []
        groups = [g for g in phonemes.split() if g]
        durations = (self.word_durations(words)
                     if len(groups) == len(words) else None)
        return build_timeline(phonemes, durations or [], duration_s,
                              rate=rate, env=list(env or []))


# Sarvam's hosted Hindi voice. Only the clip comes from this endpoint: eSpeak stays
# the source of the phonemes and the per-word timings the face is animated from,
# because Bulbul returns audio and no alignment, and because measuring one mouth
# shape with a network round trip would cost a sentence twenty requests.
SARVAM_TTS_URL = "https://api.sarvam.ai/text-to-speech"


def _as_wav(raw: bytes, rate: int) -> bytes | None:
    """Return a playable 16-bit WAV blob, wrapping headerless PCM if needed.

    Bulbul answers with base64 audio, and the integrations in the wild differ on
    whether the payload still carries its RIFF header - one of them strips 44 bytes
    before decoding frames - so both shapes are real. `aplay` and `speech_envelope`
    need a RIFF file, which is also exactly what eSpeak returns, so the format the
    rest of the pipeline sees does not change with the voice.
    """
    if not raw:
        return None
    if raw[:4] == b"RIFF":
        try:
            with wave.open(io.BytesIO(raw), "rb") as handle:
                playable = handle.getsampwidth() == 2 and handle.getnframes() > 0
        except (wave.Error, EOFError, OSError):
            playable = False
        return raw if playable else None
    if len(raw) < 2 or len(raw) % 2:
        return None
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(raw)
    return buffer.getvalue()


def _join_clips(clips: Sequence[bytes]) -> bytes:
    """One WAV out of several, so a long answer stays one clip to the speaker.

    The alternative is to ask for each sentence separately and play them back to
    back, which the announcement queue would treat as several utterances: the face
    would restart its mouth and a barge-in could cut between two halves of the same
    sentence. Every clip here came from the same configured sample rate, so the
    first one's parameters describe all of them.
    """
    with wave.open(io.BytesIO(clips[0]), "rb") as handle:
        params = handle.getparams()
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setnchannels(params.nchannels)
        out.setsampwidth(params.sampwidth)
        out.setframerate(params.framerate)
        for clip in clips:
            with wave.open(io.BytesIO(clip), "rb") as handle:
                out.writeframes(handle.readframes(handle.getnframes()))
    return buffer.getvalue()


class SarvamTTS(EspeakTTS):
    """Sarvam Bulbul v3 synthesis to WAV bytes, eSpeak as the announced fallback.

    The ask was a voice replacement, not a pipeline change, so this answers the
    same `synthesize(text) -> WAV` question the voice stack already asks and
    changes only who records the answer. It inherits eSpeak rather than sitting
    beside it because the lip-sync track belongs to eSpeak, and because a cloud
    voice that cannot be reached has to be reported as not speaking rather than
    quietly presented as one that is: every clip states its own source, and every
    fallback names the exact failure in the log.
    """

    def __init__(self, *, speaker: str = "shubh", language: str = "hi-IN",
                 model: str = "bulbul:v3", sample_rate: int = 24_000,
                 pace: float = 1.0,
                 request_timeout_s: float = 8.0,
                 key_env: str = "SARVAM_API_KEY", **espeak: Any) -> None:
        super().__init__(**espeak)
        self.speaker = speaker
        self.language = language
        self.model = model
        self.sample_rate = int(sample_rate)
        self.pace = float(pace)
        self.request_timeout_s = float(request_timeout_s)
        self.key_env = key_env
        # Which voice made the last clip. Nothing may read this as Bulbul unless
        # it says "sarvam".
        self.last_source = ""
        self.last_request_ms = 0
        self.last_http = ""

    def is_available(self) -> bool:
        """A credential makes Bulbul reachable on its own; eSpeak is the stand-in.

        The stage must not be mocked away just because the fallback engine is
        absent. What espeak-ng uniquely carries is the lip-sync track, and its
        absence is already reported by an empty phoneme pass.
        """
        return bool(self.api_key()) or super().is_available()

    def api_key(self) -> str:
        """The credential, read from the process environment when a clip is asked.

        Never from YAML: that file is committed, so a key in it is a key in the
        repository. `SARVAM_API_KEY` reaches the service the way every other secret
        on this robot does - through the environment it is started with.
        """
        return os.environ.get(self.key_env, "").strip()

    def voice_id(self) -> str:
        return (f"sarvam {self.model} speaker={self.speaker} lang={self.language}"
                f" pace={self.pace:g}")

    def status(self) -> str:
        """The honest one-line verdict for the log and the status payload.

        "selected" before a request, because that is what the config says; the
        per-clip `tts=` line is what proves it. A missing key is named as the
        obstacle rather than hidden behind a voice that still works.
        """
        if not self.api_key():
            return (f"espeak-ng {self.voice} FALLBACK - {self.voice_id()} not "
                    f"selected: {self.key_env} is unset")
        return f"selected {self.voice_id()}"

    def synthesize(self, text: str) -> bytes:
        if not text:
            self.last_error = ""
            return b""
        key = self.api_key()
        if not key:
            return self._fallback(text, f"{self.key_env} is not set")
        self.last_request_ms = 0
        clips: list[bytes] = []
        for chunk in self._chunks(text):
            audio, fact = self._bulbul(chunk, key)
            if audio is None:
                return self._fallback(text, fact)
            clips.append(audio)
        audio = clips[0] if len(clips) == 1 else _join_clips(clips)
        self.last_source = "sarvam"
        self.last_error = ""
        logger.info("tts=sarvam %s ms=%d bytes=%d http=%s ask=%r", self.voice_id(),
                    self.last_request_ms, len(audio), self.last_http, text[:40])
        return audio

    # Documented ceiling for one bulbul:v3 REST request. Sarvam's own guidance for
    # longer text is to split it at sentence boundaries, and a spoken answer is
    # exactly the kind of text that can pass 2 500 characters: an operator who was
    # promised a full answer must not get half of it or a different voice.
    MAX_CHARS = 2500

    @classmethod
    def _chunks(cls, text: str) -> list[str]:
        """`text` cut into pieces that each fit one request, order preserved."""
        if len(text) <= cls.MAX_CHARS:
            return [text]
        out: list[str] = []
        buffer = ""
        for sentence in re.split(r"(?<=[.!?।])\s+", text):
            if not sentence:
                continue
            if len(sentence) > cls.MAX_CHARS:
                if buffer:
                    out.append(buffer)
                    buffer = ""
                out.extend(sentence[start:start + cls.MAX_CHARS] for start
                           in range(0, len(sentence), cls.MAX_CHARS))
                continue
            joined = f"{buffer} {sentence}" if buffer else sentence
            if len(joined) <= cls.MAX_CHARS:
                buffer = joined
            else:
                out.append(buffer)
                buffer = sentence
        if buffer:
            out.append(buffer)
        return out or [text[:cls.MAX_CHARS]]

    def _fallback(self, text: str, reason: str) -> bytes:
        """Speak with eSpeak and say, out loud in the log, that Bulbul did not."""
        audio = super().synthesize(text)
        self.last_source = "espeak"
        self.last_error = reason
        logger.warning("tts=sarvam FAILED (%s); this clip came from espeak-ng voice=%s"
                       " - %s is NOT speaking", reason, self.voice, self.voice_id())
        return audio

    def _bulbul(self, text: str,
               key: str) -> tuple[bytes | None, str]:
        """One Bulbul request. Audio bytes, or None with the reason it failed."""
        body = {"text": text, "target_language_code": self.language,
                "speaker": self.speaker, "model": self.model,
                "speech_sample_rate": self.sample_rate, "pace": self.pace,
                "enable_preprocessing": True}
        request = urllib.request.Request(
            SARVAM_TTS_URL, data=json.dumps(body).encode("utf-8"), method="POST")
        request.add_header("Content-Type", "application/json")
        request.add_header("api-subscription-key", key)
        started = time.monotonic()
        try:
            with urllib.request.urlopen(request,
                                        timeout=self.request_timeout_s) as response:
                payload = json.loads(
                    response.read().decode("utf-8", "replace") or "{}")
                self.last_http = str(response.status)
        except urllib.error.HTTPError as exc:
            # A bare status cannot be acted on: 401 is a wrong key, 402 is a
            # closed billing switch and 422 is a speaker this model does not have,
            # and those are three different fixes for the operator.
            detail = ""
            try:
                detail = exc.read().decode("utf-8", "replace").strip()[:300]
            except Exception:  # noqa: BLE001 - the status is still the fact
                detail = ""
            self.last_http = f"HTTP {exc.code}"
            return None, f"{self.last_http} {detail or exc.reason}".strip()
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            self.last_http = "no response"
            return None, f"{type(exc).__name__}: {exc}"
        except (json.JSONDecodeError, ValueError) as exc:
            self.last_http = "non-JSON"
            return None, f"{type(exc).__name__}: {exc}"
        self.last_request_ms += round((time.monotonic() - started) * 1000.0)
        blob = payload.get("audios") or payload.get("audio") or ""
        if isinstance(blob, list):
            blob = blob[0] if blob else ""
        if not isinstance(blob, str) or not blob:
            return None, f"no audio field in response keys={sorted(payload)}"
        try:
            raw = base64.b64decode(blob)
        except (ValueError, TypeError) as exc:
            return None, f"audio is not base64 ({type(exc).__name__})"
        audio = _as_wav(raw, self.sample_rate)
        if audio is None:
            return None, f"the audio is not a 16-bit PCM clip ({len(raw)} bytes)"
        return audio, ""


class VoskSTT(SpeechToText):
    """Vosk recognition, fed live audio when the microphone can supply it.

    Measured on this board 2026-11-02 with the batch path: a spoken question took
    2.9-6.1 s to transcribe *after* the operator stopped, while the answer behind
    it was ready in 0.03 s. Decoding the same utterance chunk by chunk while it
    is still being spoken leaves only the backlog to wait for, which is why
    `streaming` is on and `feed` hands work to a thread instead of doing it.
    """

    simulated = False
    streaming = True

    def __init__(self, model_path: str = "", sample_rate: int = 16_000,
                 timeout_s: float = 10.0) -> None:
        self.model_path = str(Path(model_path).expanduser()) if model_path else ""
        self.sample_rate = int(sample_rate)
        self.timeout_s = float(timeout_s)
        self._model: Any = None
        self.last_error = ""
        self._queue: Any = None
        self._thread: Any = None
        self._text = ""
        self._stream_error = ""

    def is_available(self) -> bool:
        return bool(self.model_path and Path(self.model_path).is_dir()
                    and _vosk_importable())

    def _load_model(self) -> Any:
        import vosk

        if self._model is None:
            self._model = vosk.Model(self.model_path)
        return self._model

    def begin_stream(self) -> None:
        """Open one recogniser and start draining it on its own thread.

        The model is loaded here, before the microphone is opened, so that a cold
        start cannot add its seconds to the answer. The thread exists because a
        decode slower than real time must never slow down the loop that reads
        `arecord`: audio left in the pipe is audio that is dropped.
        """
        import queue
        import threading

        try:
            recognizer = vosk_recognizer(self._load_model(), self.sample_rate)
        except Exception as exc:  # noqa: BLE001 - a dead model is a fact to show
            self.last_error = f"{type(exc).__name__}: {exc}"
            raise VoiceRecognitionError(self.last_error) from exc
        self._text = ""
        self._stream_error = ""
        self._queue = queue.Queue()
        stream = self._queue

        def _decode() -> None:
            import json

            collected: list[str] = []
            try:
                while True:
                    chunk = stream.get()
                    if chunk is None:
                        break
                    if recognizer.AcceptWaveform(chunk):
                        res = json.loads(recognizer.Result()).get("text", "")
                        if res:
                            collected.append(res)
                final = json.loads(recognizer.FinalResult()).get("text", "")
                if final:
                    collected.append(final)
                self._text = " ".join(collected).strip()
            except Exception as exc:  # noqa: BLE001 - reported to the caller
                self._stream_error = f"{type(exc).__name__}: {exc}"

        self._thread = threading.Thread(target=_decode, daemon=True,
                                        name="vosk-decode")
        self._thread.start()

    def feed(self, chunk: bytes) -> None:
        if self._queue is not None and chunk:
            self._queue.put_nowait(chunk)

    def end_stream(self) -> str:
        """Close the recogniser and return what it heard.

        Waits no longer than `timeout_s` for the backlog: a decoder that cannot
        keep up must delay one answer, not wedge the listener out of its turn.
        """
        thread, stream = self._thread, self._queue
        self._thread, self._queue = None, None
        if thread is None or stream is None:
            return ""
        stream.put_nowait(None)
        thread.join(timeout=self.timeout_s)
        if thread.is_alive():
            self.last_error = "vosk decode timed out"
            logger.warning("voice stream left decoding; transcript dropped")
            return ""
        if self._stream_error:
            self.last_error = self._stream_error
            raise VoiceRecognitionError(self.last_error)
        return self._text

    def abort_stream(self) -> None:
        thread, stream = self._thread, self._queue
        self._thread, self._queue = None, None
        if thread is None or stream is None:
            return
        stream.put_nowait(None)
        thread.join(timeout=self.timeout_s)

    def transcribe(self, audio: bytes) -> str:
        if not audio:
            return ""
        if not self.is_available():
            self.last_error = "vosk model not installed"
            raise VoiceRecognitionError(self.last_error)
        try:
            import json

            recognizer = vosk_recognizer(self._load_model(), self.sample_rate)
            collected: list[str] = []
            chunk_size = 4000
            for offset in range(0, len(audio), chunk_size):
                chunk = audio[offset : offset + chunk_size]
                if recognizer.AcceptWaveform(chunk):
                    res = json.loads(recognizer.Result()).get("text", "")
                    if res:
                        collected.append(res)
            final = json.loads(recognizer.FinalResult()).get("text", "")
            if final:
                collected.append(final)
            return " ".join(collected).strip()
        except Exception as exc:  # noqa: BLE001 - a dead model is a fact to show
            self.last_error = f"{type(exc).__name__}: {exc}"
            raise VoiceRecognitionError(self.last_error) from exc


def vosk_recognizer(model: Any, sample_rate: int) -> Any:
    import vosk

    return vosk.KaldiRecognizer(model, sample_rate)


def _vosk_importable() -> bool:
    try:
        import vosk  # noqa: F401
    except Exception:
        return False
    return True


def detect_microphones() -> list[Any]:
    """Kept for callers that want the raw device list."""
    return capture_devices()


def detect_speakers() -> list[Any]:
    return playback_devices()


def has_microphone() -> bool:
    return bool(_tool("arecord") and capture_devices())


def has_speaker() -> bool:
    return bool(_tool("aplay") and playback_devices())


def build_voice_orchestrator(config: Any) -> tuple[VoiceOrchestrator, dict[str, str]]:
    """Assemble the pipeline the config asks for, stage by stage.

    Returns the orchestrator plus a per-stage verdict for the status screen.
    A stage is "real" only when its tool and device are both present; anything
    else is named exactly as it is (missing, disabled, simulated).
    """
    voice = getattr(config, "voice", None)
    if voice is None or not voice.enabled:
        orchestrator = VoiceOrchestrator(
            mic=MockMicrophone(), speaker=MockSpeaker(), stt=MockSpeechToText(),
            tts=MockTextToSpeech(), wake=None, simulated=True,
        )
        return orchestrator, {"mic": "disabled", "speaker": "disabled",
                              "stt": "disabled", "tts": "disabled"}

    mic = AlsaMicrophone(sample_rate=voice.sample_rate, channels=voice.channels,
                         device=voice.mic_device, duration_s=voice.mic_duration_s,
                         timeout_s=voice.timeout_s,
                         preferred_name=voice.mic_device_name)
    speaker = AlsaSpeaker(sample_rate=voice.sample_rate, channels=voice.channels,
                          device=voice.speaker_device, volume=voice.volume,
                          timeout_s=voice.timeout_s)
    if voice.stt_engine == "vosk":
        stt: SpeechToText = VoskSTT(model_path=voice.stt_model_path,
                                    sample_rate=voice.sample_rate,
                                    timeout_s=voice.timeout_s)
    else:
        stt = MockSpeechToText()
    if voice.tts_engine == "espeak":
        tts: TextToSpeech = EspeakTTS(voice=voice.tts_voice,
                                      words_per_minute=voice.tts_words_per_minute,
                                      pitch=voice.tts_pitch,
                                      pitch_range=voice.tts_pitch_range,
                                      timeout_s=voice.timeout_s)
    elif voice.tts_engine == "sarvam":
        # `tts_voice` stays the eSpeak voice name on purpose: it is what pronounces
        # the mouth shapes, and Bulbul is chosen by `sarvam_speaker` instead. Both
        # numbers describe one sentence, so they cannot drift apart.
        tts = SarvamTTS(voice=voice.tts_voice,
                        words_per_minute=voice.tts_words_per_minute,
                        pitch=voice.tts_pitch, pitch_range=voice.tts_pitch_range,
                        timeout_s=voice.timeout_s,
                        speaker=voice.sarvam_speaker,
                        language=voice.sarvam_language,
                        model=voice.sarvam_model,
                        sample_rate=voice.sarvam_sample_rate,
                        pace=voice.sarvam_pace,
                        request_timeout_s=voice.sarvam_timeout_s,
                        key_env=voice.sarvam_key_env)
    else:
        tts = MockTextToSpeech()

    stages = {
        "mic": "real" if mic.is_available() else "missing capture device",
        "speaker": "real" if speaker.is_available() else "missing playback device",
        "stt": "real" if stt.is_available() else (
            "missing vosk model" if voice.stt_engine == "vosk" else "disabled"),
        "tts": "real" if tts.is_available() else (
            "missing espeak-ng" if voice.tts_engine == "espeak"
            else f"missing {voice.sarvam_key_env} and espeak-ng"
            if voice.tts_engine == "sarvam" else "disabled"),
    }
    if voice.tts_engine == "sarvam" and stages["tts"] == "real":
        # "real" stays the word the panel branches on, because sound does come out
        # either way. Which voice made it is a separate fact, and it is stated in
        # full rather than implied.
        stages["tts_voice"] = tts.status()
    # A backend that cannot stream would silently take the blind window, so
    # gating is only claimed when the real microphone is in play.
    gate = bool(voice.mic_wait_for_speech) and stages["mic"] == "real"
    silence_rms = float(voice.mic_silence_rms)
    floor: dict[str, float] = {}
    if gate and voice.mic_noise_floor_auto:
        # Two seconds of the room as it actually is, before anyone starts a
        # conversation. The configured floor stays as the minimum: a sample can
        # raise the bar in a noisy room, never lower the one the bench tuned.
        floor = mic.noise_floor(voice.mic_noise_floor_sample_s)
        if floor:
            silence_rms = max(silence_rms, floor["p95"] * voice.mic_noise_floor_factor)
        else:
            logger.warning("noise floor unmeasured (%s); gate stays %.0f rms",
                           mic.last_error or "no sample", silence_rms)
    logger.info("voice capture: device=%s floor=%s gate=%.0f rms min_voiced=%.2f s "
                "voice_check=%s",
                mic.device or "none", floor or "unmeasured", silence_rms,
                float(voice.mic_min_voiced_s),
                bool(gate and getattr(voice, "mic_voice_check", True)))
    orchestrator = VoiceOrchestrator(
        mic=mic if stages["mic"] == "real" else MockMicrophone(),
        speaker=speaker if stages["speaker"] == "real" else MockSpeaker(),
        stt=stt if stages["stt"] == "real" else MockSpeechToText(),
        tts=tts if stages["tts"] == "real" else MockTextToSpeech(),
        wake=None,
        timeout_s=voice.timeout_s,
        # Gated capture spends its budget waiting for a voice and then riding
        # it out, so the window is the listen bound plus the longest utterance -
        # the fixed mic_duration_s slice only matters for the blind path.
        listen_timeout_s=(voice.timeout_s + voice.mic_max_utterance_s if gate
                          else voice.mic_duration_s + voice.timeout_s),
        gate_capture=gate,
        utterance_max_s=voice.mic_max_utterance_s,
        tail_silence_s=voice.mic_tail_silence_s,
        silence_rms=silence_rms,
        min_voiced_s=voice.mic_min_voiced_s if gate else 0.0,
        transcript_gate=bool(voice.mic_transcript_gate),
        noise_floor=floor,
        # Only a real microphone is asked to prove its capture is a voice; a
        # stand-in has no room to measure and is never refused.
        voice_check=bool(gate and getattr(voice, "mic_voice_check", True)),
        pitch_strength=float(getattr(voice, "mic_pitch_strength", 0.55)),
        voice_min_s=float(getattr(voice, "mic_voice_min_s", 0.04)),
        speech_visemes=bool(getattr(voice, "speech_visemes", True)),
        # Read defensively for the same reason as the lip-sync flag: an older
        # config or a bench stand-in that predates the echo guard still starts
        # a voice, and the guard is on by default because this hardware has no
        # echo cancellation at all.
        echo_guard=bool(getattr(voice, "echo_guard", True)),
        echo_tail_s=float(getattr(voice, "echo_tail_s", 0.9)),
        simulated=not any(value == "real" for value in stages.values()),
    )
    return orchestrator, stages


__all__ = [
    "AlsaMicrophone",
    "AlsaSpeaker",
    "EspeakTTS",
    "VoskSTT",
    "build_voice_orchestrator",
    "detect_microphones",
    "detect_speakers",
    "has_microphone",
    "has_speaker",
    "resolve_mic_device",
    "resolve_speaker_device",
]
