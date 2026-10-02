"""Voice hardware detection and real backends.

Detects USB microphone and speaker devices on Linux/Pi.
Real backends use pyaudio/portaudio for audio, vosk/whisper for STT, espeak/piper for TTS.
Simulated backends are used when hardware is not available.
"""
from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

from app.voice import (
    Microphone,
    MockMicrophone,
    MockSpeaker,
    MockSpeechToText,
    MockTextToSpeech,
    Speaker,
    SpeechToText,
    TextToSpeech,
)


@dataclass
class AudioDeviceInfo:
    name: str
    index: int
    device_type: str  # "input" or "output"


def detect_microphones() -> list[AudioDeviceInfo]:
    """Detect available microphone devices."""
    try:
        # Try using arecord -l on Linux
        result = subprocess.run(
            ["arecord", "-l"],
            capture_output=True,
            text=True,
            timeout=2,
        )
        if result.returncode == 0:
            devices = []
            lines = result.stdout.splitlines()
            for _i, line in enumerate(lines):
                if "card" in line:
                    devices.append(
                        AudioDeviceInfo(
                            name=line.strip(),
                            index=len(devices),
                            device_type="input",
                        )
                    )
            return devices
    except Exception:
        pass
    return []


def detect_speakers() -> list[AudioDeviceInfo]:
    """Detect available speaker devices."""
    try:
        # Try using aplay -l on Linux
        result = subprocess.run(
            ["aplay", "-l"],
            capture_output=True,
            text=True,
            timeout=2,
        )
        if result.returncode == 0:
            devices = []
            lines = result.stdout.splitlines()
            for _i, line in enumerate(lines):
                if "card" in line:
                    devices.append(
                        AudioDeviceInfo(
                            name=line.strip(),
                            index=len(devices),
                            device_type="output",
                        )
                    )
            return devices
    except Exception:
        pass
    return []


def has_microphone() -> bool:
    """Check if any microphone is detected."""
    # Check common USB audio devices
    try:
        # Check /proc/asound/cards
        if Path("/proc/asound/cards").exists():
            content = Path("/proc/asound/cards").read_text()
            if "USB Audio" in content or "Microphone" in content or "mic" in content.lower():
                return True
    except Exception:
        pass

    mics = detect_microphones()
    return len(mics) > 0


def has_speaker() -> bool:
    """Check if any speaker is detected."""
    try:
        if Path("/proc/asound/cards").exists():
            content = Path("/proc/asound/cards").read_text()
            if "Speaker" in content or "Headphone" in content or "USB Audio" in content:
                return True
    except Exception:
        pass

    spk = detect_speakers()
    return len(spk) > 0


class RealMicrophone(Microphone):
    """Real microphone using sounddevice/pyaudio if available."""

    def __init__(self, device_index: int | None = None):
        self.device_index = device_index
        self._available = has_microphone()
        self.simulated = not self._available

    def is_available(self) -> bool:
        return self._available

    def record(self, duration: float | None = None, timeout: float = 5.0) -> bytes:
        # Placeholder for real implementation
        # In practice, would use sounddevice or pyaudio
        return b""


class RealSpeaker(Speaker):
    """Real speaker using sounddevice/pyaudio if available."""

    def __init__(self, device_index: int | None = None):
        self.device_index = device_index
        self._available = has_speaker()
        self.simulated = not self._available

    def is_available(self) -> bool:
        return self._available

    def play(self, audio: bytes) -> None:
        # Placeholder for real implementation
        pass


class RealSpeechToText(SpeechToText):
    """Real STT (Whisper/Vosk) - placeholder."""

    def __init__(self, model: str = "small"):
        self.model = model
        self.simulated = True  # Placeholder until implemented

    def transcribe(self, audio: bytes) -> str:
        # Placeholder - would call Vosk/Whisper
        raise RuntimeError("Real STT not yet implemented")


class RealTextToSpeech(TextToSpeech):
    """Real TTS (espeak-ng/piper) - placeholder."""

    def __init__(self):
        self.simulated = True  # Placeholder until implemented

    def synthesize(self, text: str) -> bytes:
        # Placeholder - would call espeak-ng or piper
        return b""


def create_microphone(simulated: bool | None = None) -> Microphone:
    """Create microphone instance."""
    if simulated is None:
        # Auto-detect
        simulated = not has_microphone()
    if simulated:
        return MockMicrophone()
    return RealMicrophone()


def create_speaker(simulated: bool | None = None) -> Speaker:
    """Create speaker instance."""
    if simulated is None:
        simulated = not has_speaker()
    if simulated:
        return MockSpeaker()
    return RealSpeaker()


def create_stt(simulated: bool = True) -> SpeechToText:
    """Create STT instance."""
    if simulated:
        return MockSpeechToText()
    return RealSpeechToText()


def create_tts(simulated: bool = True) -> TextToSpeech:
    """Create TTS instance."""
    if simulated:
        return MockTextToSpeech()
    return RealTextToSpeech()
