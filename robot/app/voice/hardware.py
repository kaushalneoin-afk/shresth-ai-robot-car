"""Real ALSA voice backends: arecord, aplay, espeak-ng and vosk.

Every stage reports what it actually did. A missing tool or model degrades that
one stage to a mock and says which, so the screen can show "microphone real,
TTS missing" instead of one green row hiding four lies.

Nothing here touches a motor. Voice produces text and speaks text; the safety
path is the deterministic command chain in app.main.
"""
from __future__ import annotations

import array
import math
import shutil
import subprocess
import tempfile
import time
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


def resolve_mic_device(spec: str = "") -> str:
    """Pick the capture device to record from. Never picks all of them.

    The Pi's second capture node is the webcam's own microphone; streaming it
    while libcamera holds the same USB device wedged the board (2026-10-12).
    """
    if spec:
        return spec
    devices = capture_devices()
    return devices[0].spec if devices else ""


def resolve_speaker_device(spec: str = "") -> str:
    if spec:
        return spec
    devices = playback_devices()
    return devices[0].spec if devices else ""


class AlsaMicrophone(Microphone):
    """Capture through arecord. Returns raw s16le PCM at the configured rate."""

    simulated = False

    def __init__(self, sample_rate: int = 16_000, channels: int = 1,
                 device: str = "", duration_s: float = 3.0,
                 timeout_s: float = 10.0) -> None:
        self.sample_rate = int(sample_rate)
        self.channels = max(1, int(channels))
        self.device = resolve_mic_device(device)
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
                     threshold: float = 400.0, timeout: float = 5.0) -> bytes:
        """Capture one whole utterance instead of a blind slice of the room.

        arecord streams into this thread; chunks are read until one is loud
        enough to be speech, then collection continues until the voice stops
        (`silence_s` of quiet chunks) or `max_s` runs out. The chunks just
        before the onset are kept, so the first syllable is not lost.

        Returns b"" when nobody spoke inside the budget, which the caller turns
        into a timeout - a quiet room is not a transcript.
        """
        if not self.is_available():
            self.last_error = "no capture device"
            self.last_bytes = 0
            self.last_capture_ok = False
            return b""
        chunk_s = 0.25
        chunk_bytes = int(self.sample_rate * chunk_s) * 2 * self.channels
        preroll = 2  # half a second of lead-in kept before the onset
        budget_s = max(2.0, float(timeout))
        onset_deadline = time.monotonic() + budget_s * 0.6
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
            quiet = 0.0
            while time.monotonic() < hard_deadline:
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
                        return b""
                    if loud:
                        started = True
                        audio = lead[-preroll:] + [data]
                        continue
                    lead.append(data)
                    if len(lead) > preroll:
                        lead.pop(0)
                    continue
                audio.append(data)
                if loud:
                    quiet = 0.0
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
        self.last_bytes = len(pcm)
        self.last_error = ""
        self.last_capture_ok = delivered > 0
        return pcm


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

    def play(self, audio: bytes) -> None:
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
            if is_wav:
                _, err = proc.communicate(timeout=self.timeout_s + 30.0)
            else:
                _, err = proc.communicate(input=audio, timeout=self.timeout_s + 30.0)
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


class EspeakTTS(TextToSpeech):
    """espeak-ng synthesis to WAV bytes. Missing binary means unavailable."""

    simulated = False

    def __init__(self, voice: str = "en-in", words_per_minute: int = 150,
                 timeout_s: float = 10.0) -> None:
        self.binary = _tool("espeak-ng", "espeak") or ""
        self.voice = voice
        self.words_per_minute = int(words_per_minute)
        self.timeout_s = float(timeout_s)
        self.last_error = ""

    def is_available(self) -> bool:
        return bool(self.binary)

    def synthesize(self, text: str) -> bytes:
        if not text or not self.is_available():
            self.last_error = "" if not text else "espeak-ng is not installed"
            return b""
        try:
            proc = subprocess.run(
                [self.binary, "-v", self.voice, "-s", str(self.words_per_minute),
                 "--stdout", text],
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


class VoskSTT(SpeechToText):
    """Vosk batch recognition. The model is loaded on first use."""

    simulated = False

    def __init__(self, model_path: str = "", sample_rate: int = 16_000,
                 timeout_s: float = 10.0) -> None:
        self.model_path = str(Path(model_path).expanduser()) if model_path else ""
        self.sample_rate = int(sample_rate)
        self.timeout_s = float(timeout_s)
        self._model: Any = None
        self.last_error = ""

    def is_available(self) -> bool:
        return bool(self.model_path and Path(self.model_path).is_dir()
                    and _vosk_importable())

    def transcribe(self, audio: bytes) -> str:
        if not audio:
            return ""
        if not self.is_available():
            self.last_error = "vosk model not installed"
            raise VoiceRecognitionError(self.last_error)
        try:
            import vosk

            if self._model is None:
                self._model = vosk.Model(self.model_path)
            recognizer = vosk.KaldiRecognizer(self._model, self.sample_rate)
            recognizer.AcceptWaveform(audio)
            import json

            return str(json.loads(recognizer.FinalResult()).get("text", ""))
        except Exception as exc:  # noqa: BLE001 - a dead model is a fact to show
            self.last_error = f"{type(exc).__name__}: {exc}"
            raise VoiceRecognitionError(self.last_error) from exc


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
                         timeout_s=voice.timeout_s)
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
                                      timeout_s=voice.timeout_s)
    else:
        tts = MockTextToSpeech()

    stages = {
        "mic": "real" if mic.is_available() else "missing capture device",
        "speaker": "real" if speaker.is_available() else "missing playback device",
        "stt": "real" if stt.is_available() else (
            "missing vosk model" if voice.stt_engine == "vosk" else "disabled"),
        "tts": "real" if tts.is_available() else (
            "missing espeak-ng" if voice.tts_engine == "espeak" else "disabled"),
    }
    # A backend that cannot stream would silently take the blind window, so
    # gating is only claimed when the real microphone is in play.
    gate = bool(voice.mic_wait_for_speech) and stages["mic"] == "real"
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
        silence_rms=voice.mic_silence_rms,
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
