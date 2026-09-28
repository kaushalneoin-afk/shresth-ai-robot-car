"""Voice I/O abstraction.

Real backends arrive in a later phase: ASR via Whisper/Vosk (or Ollama-audio on
the Pi's CPU), TTS via espeak-ng / piper. For now a deterministic Mock owns the
interface so the orchestrator and tests don't block on audio hardware.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field


class VoiceIOBase(ABC):
    simulated: bool = True

    @abstractmethod
    def listen(self) -> str:
        """Blocking capture of one phrase, transcribed to text."""
        raise NotImplementedError

    @abstractmethod
    def speak(self, text: str) -> None:
        raise NotImplementedError


@dataclass
class MockVoiceIO(VoiceIOBase):
    """Echoes a configured transcript; records everything spoken."""

    transcript: str = ""
    spoken: list[str] = field(default_factory=list)
    simulated: bool = True

    def set_transcript(self, text: str) -> None:
        self.transcript = text

    def listen(self) -> str:
        return self.transcript

    def speak(self, text: str) -> None:
        self.spoken.append(text)
