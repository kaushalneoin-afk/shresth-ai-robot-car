"""Voice I/O and speech interface.

Full voice interaction stack:
- Microphone detection and audio capture
- Speech-to-text (STT)
- Wake/activation architecture
- Command parsing with intent mapping
- Confirmation for dangerous actions
- Text-to-speech (TTS)
- Audio output and volume control
- Interruption, timeout, error handling

Real backends arrive in a later phase (Whisper/Vosk for STT, espeak-ng/piper for TTS).
Mock implementations allow testing and keep the core functional without hardware.
"""
from __future__ import annotations

import re
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

from app.core.commands import CommandKind


class VoiceError(Exception):
    """Base voice error."""


class VoiceTimeout(VoiceError):
    """Timeout waiting for speech."""


class VoiceRecognitionError(VoiceError):
    """Speech recognition failed."""


class VoiceActivationError(VoiceError):
    """Wake word/activation failed."""


@dataclass
class VoiceCommand:
    """Parsed voice command."""

    kind: CommandKind
    text: str
    original: str
    dangerous: bool = False
    needs_confirmation: bool = False
    params: dict[str, Any] = field(default_factory=dict)


@dataclass
class VoiceConfirmation:
    """Confirmation response for dangerous action."""

    confirmed: bool
    text: str = ""


class Microphone(ABC):
    """Microphone interface."""

    simulated: bool = True

    @abstractmethod
    def is_available(self) -> bool:
        """Check if microphone is detected/available."""
        raise NotImplementedError

    @abstractmethod
    def record(self, duration: float | None = None, timeout: float = 5.0) -> bytes:
        """Record audio bytes. Returns empty bytes on timeout/error."""
        raise NotImplementedError

    def record_gated(self, *, max_s: float = 6.0, silence_s: float = 0.7,
                     threshold: float = 400.0, timeout: float = 5.0) -> bytes:
        """Capture one utterance: wait for speech, stop when it ends.

        The default is the honest fallback for a backend that cannot stream -
        take a blind window, exactly as `record()` does. A real microphone
        overrides this, because a fixed window cuts a spoken question in half
        and no matcher can recover from that.
        """
        return self.record(timeout=timeout)


class Speaker(ABC):
    """Speaker interface."""

    simulated: bool = True
    _volume: float = 0.5  # 0.0 to 1.0

    @abstractmethod
    def is_available(self) -> bool:
        """Check if speaker is detected/available."""
        raise NotImplementedError

    @abstractmethod
    def play(self, audio: bytes) -> None:
        """Play audio bytes. Non-blocking if possible."""
        raise NotImplementedError

    def set_volume(self, volume: float) -> float:
        """Set volume (0.0-1.0). Returns actual volume set."""
        volume = max(0.0, min(1.0, float(volume)))
        self._volume = volume
        return self._volume

    def get_volume(self) -> float:
        """Get current volume."""
        return self._volume

    def stop(self) -> None:  # noqa: B027 - deliberate no-op default
        """Stop any playback in progress. Default: nothing to stop.

        Backends that play synchronously in-process (mocks) have no separate
        output to interrupt; real backends override this to kill the player.
        """


class SpeechToText(ABC):
    """Speech-to-text interface."""

    simulated: bool = True

    @abstractmethod
    def transcribe(self, audio: bytes) -> str:
        """Transcribe audio bytes to text. Raises on failure."""
        raise NotImplementedError

    def is_available(self) -> bool:
        """Whether this backend can really transcribe right now."""
        return not self.simulated


class TextToSpeech(ABC):
    """Text-to-speech interface."""

    simulated: bool = True

    @abstractmethod
    def synthesize(self, text: str) -> bytes:
        """Synthesize text to audio bytes. Returns empty on failure."""
        raise NotImplementedError

    def is_available(self) -> bool:
        """Whether this backend can really synthesize right now."""
        return not self.simulated


@dataclass
class WakeWordDetector(ABC):
    """Wake word/activation detector."""

    simulated: bool = True
    active: bool = False

    @abstractmethod
    def detect(self, audio: bytes) -> bool:
        """Detect wake word in audio. Returns True if detected."""
        raise NotImplementedError

    def start(self) -> None:
        self.active = True

    def stop(self) -> None:
        self.active = False


class CommandParser:
    """Parse voice text into structured commands."""

    DANGEROUS_ACTIONS = {
        CommandKind.MOVE,
        CommandKind.MISSION,  # missions can involve movement
    }

    MOVE_KEYWORDS = {
        "move forward",
        "go forward",
        "forward",
        "move backward",
        "go backward",
        "backward",
        "back",
        "turn left",
        "left",
        "turn right",
        "right",
        "rotate left",
        "rotate right",
        "spin",
        "move",
        "drive",
    }

    @staticmethod
    def _normalize(text: str) -> str:
        return text.lower().strip().strip(".,!?")

    @classmethod
    def parse(cls, text: str) -> VoiceCommand | None:
        if not text:
            return None
        norm = cls._normalize(text)
        original = text

        # Stop/abort - highest priority
        if re.search(r"\b(stop|halt|abort|cancel|cease)\b", norm):
            return VoiceCommand(
                kind=CommandKind.STOP,
                text="stop",
                original=original,
                dangerous=False,
                needs_confirmation=False,
            )

        # Battery/status
        if re.search(r"battery|charge|power level", norm):
            return VoiceCommand(
                kind=CommandKind.QUERY,
                text="check_battery",
                original=original,
                dangerous=False,
            )

        # Find object
        if "find" in norm and "object" in norm:
            # Try to extract color/object
            m = re.search(r"find (?:the )?(\w+) object", norm)
            target = m.group(1) if m else "object"
            return VoiceCommand(
                kind=CommandKind.QUERY,
                text=f"find {target}",
                original=original,
                dangerous=False,
                params={"target": target},
            )

        # Count
        if "count" in norm:
            m = re.search(r"count (?:the )?(\w+)", norm)
            target = m.group(1) if m else "items"
            return VoiceCommand(
                kind=CommandKind.QUERY,
                text=f"count {target}",
                original=original,
                dangerous=False,
                params={"target": target},
            )

        # What's in front
        if re.search(r"what'?s in front|what is in front|in front of you", norm):
            return VoiceCommand(
                kind=CommandKind.QUERY,
                text="analyze_scene",
                original=original,
                dangerous=False,
            )

        # Return to charging
        if re.search(r"return to (charge|charging|dock|base|home)", norm):
            return VoiceCommand(
                kind=CommandKind.MISSION,
                text="return to charge",
                original=original,
                dangerous=True,
                needs_confirmation=True,
                params={"goal": "charge"},
            )

        # Go to room
        if re.search(r"go to (?:the )?(next room|room|waypoint|w\d+)", norm):
            m = re.search(r"go to (.+)$", norm)
            target = m.group(1).strip() if m else "next room"
            return VoiceCommand(
                kind=CommandKind.MISSION,
                text=f"go to {target}",
                original=original,
                dangerous=True,
                needs_confirmation=True,
                params={"goal": target},
            )

        # Follow me
        if re.search(r"follow me|follow", norm):
            return VoiceCommand(
                kind=CommandKind.MISSION,
                text="follow me",
                original=original,
                dangerous=True,
                needs_confirmation=True,
            )

        # Patrol
        if re.search(r"start patrol|patrol", norm):
            return VoiceCommand(
                kind=CommandKind.MISSION,
                text="patrol",
                original=original,
                dangerous=True,
                needs_confirmation=True,
            )

        # Check area
        if re.search(r"check (?:this )?(area|room|location)", norm):
            return VoiceCommand(
                kind=CommandKind.QUERY,
                text="check area",
                original=original,
                dangerous=False,
                params={"target": "area"},
            )

        # Move commands
        if any(k in norm for k in cls.MOVE_KEYWORDS):
            # Extract direction
            if "forward" in norm:
                return VoiceCommand(
                    kind=CommandKind.MOVE,
                    text="move forward",
                    original=original,
                    dangerous=True,
                    needs_confirmation=True,
                    params={"direction": "forward"},
                )
            if "back" in norm:
                return VoiceCommand(
                    kind=CommandKind.MOVE,
                    text="move backward",
                    original=original,
                    dangerous=True,
                    needs_confirmation=True,
                    params={"direction": "backward"},
                )
            if "left" in norm:
                return VoiceCommand(
                    kind=CommandKind.MOVE,
                    text="turn left",
                    original=original,
                    dangerous=True,
                    needs_confirmation=True,
                    params={"direction": "left"},
                )
            if "right" in norm:
                return VoiceCommand(
                    kind=CommandKind.MOVE,
                    text="turn right",
                    original=original,
                    dangerous=True,
                    needs_confirmation=True,
                    params={"direction": "right"},
                )
            return VoiceCommand(
                kind=CommandKind.MOVE,
                text=norm,
                original=original,
                dangerous=True,
                needs_confirmation=True,
            )

        # Try to infer general command - anything unrecognised is a question,
        # never an action. CommandKind has no TEXT member, and inventing one
        # would give speech a path into the validator it has no business with.
        return VoiceCommand(
            kind=CommandKind.QUERY,
            text=norm,
            original=original,
            dangerous=False,
        )


@dataclass
class MockMicrophone(Microphone):
    available: bool = True
    audio_data: bytes = b""
    simulated: bool = True

    def is_available(self) -> bool:
        return self.available

    def record(self, duration: float | None = None, timeout: float = 5.0) -> bytes:
        return self.audio_data


@dataclass
class MockSpeaker(Speaker):
    available: bool = True
    played: list[bytes] = field(default_factory=list)
    spoken: list[str] = field(default_factory=list)  # for convenience
    simulated: bool = True

    def is_available(self) -> bool:
        return self.available

    def play(self, audio: bytes) -> None:
        self.played.append(audio)


@dataclass
class MockSpeechToText(SpeechToText):
    transcript: str = ""
    fail_next: bool = False
    simulated: bool = True

    def transcribe(self, audio: bytes) -> str:
        if self.fail_next:
            self.fail_next = False
            raise VoiceRecognitionError("Mock STT failure")
        return self.transcript


@dataclass
class MockTextToSpeech(TextToSpeech):
    audio: bytes = b"fake_audio"
    fail_next: bool = False
    simulated: bool = True

    def synthesize(self, text: str) -> bytes:
        if self.fail_next:
            self.fail_next = False
            return b""
        return self.audio


@dataclass
class MockWakeWordDetector(WakeWordDetector):
    wake_next: bool = False
    simulated: bool = True

    def detect(self, audio: bytes) -> bool:
        if self.wake_next:
            self.wake_next = False
            return True
        return False


@dataclass
class VoiceOrchestrator:
    """Orchestrates voice I/O, parsing, and command flow."""

    mic: Microphone
    speaker: Speaker
    stt: SpeechToText
    tts: TextToSpeech
    parser: CommandParser = field(default_factory=CommandParser)
    wake: WakeWordDetector | None = None
    timeout_s: float = 5.0
    listen_timeout_s: float = 5.0
    confirmation_timeout_s: float = 5.0
    # Energy-gated capture (see Microphone.record_gated). Off by default so a
    # backend that cannot stream is never asked to; the hardware builder turns
    # it on when the config asks for it.
    gate_capture: bool = False
    utterance_max_s: float = 6.0
    tail_silence_s: float = 0.7
    silence_rms: float = 400.0
    simulated: bool = True
    _last_listen_time: float = 0.0
    _listening: bool = False
    _interrupted: bool = False
    # Per-stage seconds for the most recent listen and speak. A turn total cannot
    # say which stage is slow, and the latency work needs capture, recognition,
    # synthesis and playback measured separately on the board.
    last_listen: dict[str, float] = field(default_factory=dict)
    last_speak: dict[str, float] = field(default_factory=dict)

    def is_microphone_available(self) -> bool:
        return self.mic.is_available()

    def is_speaker_available(self) -> bool:
        return self.speaker.is_available()

    def set_volume(self, volume: float) -> float:
        return self.speaker.set_volume(volume)

    def get_volume(self) -> float:
        return self.speaker.get_volume()

    def interrupt(self) -> None:
        self._interrupted = True

    def reset_interrupt(self) -> None:
        self._interrupted = False

    def _check_interrupted(self) -> bool:
        if self._interrupted:
            self._interrupted = False
            return True
        return False

    def listen_once(self, timeout: float | None = None) -> str:
        timeout = timeout or self.listen_timeout_s
        self._listening = True
        self.last_listen = {}
        try:
            started = time.monotonic()
            if self.gate_capture:
                audio = self.mic.record_gated(max_s=self.utterance_max_s,
                                              silence_s=self.tail_silence_s,
                                              threshold=self.silence_rms,
                                              timeout=timeout)
            else:
                audio = self.mic.record(timeout=timeout)
            capture_s = time.monotonic() - started
            if self._check_interrupted():
                raise VoiceInterrupted("Interrupted during listen")
            if not audio:
                self.last_listen = {"capture_s": round(capture_s, 3)}
                raise VoiceTimeout("No audio captured")
            started = time.monotonic()
            text = self.stt.transcribe(audio)
            self.last_listen = {
                "capture_s": round(capture_s, 3),
                "stt_s": round(time.monotonic() - started, 3),
                "audio_bytes": len(audio),
            }
            if not text:
                raise VoiceRecognitionError("Empty transcription")
            self._last_listen_time = time.time()
            return text
        finally:
            self._listening = False

    def stop_speaking(self) -> None:
        """Kill the current playback, if the speaker can be killed."""
        stop = getattr(self.speaker, "stop", None)
        if callable(stop):
            stop()

    def speak(self, text: str) -> None:
        if not text:
            return
        started = time.monotonic()
        audio = self.tts.synthesize(text)
        synth_s = round(time.monotonic() - started, 3)
        if not audio:
            # Synthesis failure stays lenient for the caller, but it is measured:
            # a silent robot whose TTS died mid-turn has to be distinguishable on
            # the board from one that never got an answer at all.
            self.last_speak = {"words": len(text.split()), "tts_s": synth_s,
                               "play_s": 0.0, "first_audio_s": None, "bytes": 0}
            return
        started = time.monotonic()
        self.speaker.play(audio)
        play_s = round(time.monotonic() - started, 3)
        # `first_audio_s` is the synthesis bound, not a measurement of the card
        # starting: playback here is a blocking subprocess handed the whole clip,
        # so audio cannot begin before synthesis ends. Sampling the real start
        # needs chunked playback, and that is what this number is staged for.
        self.last_speak = {"words": len(text.split()), "tts_s": synth_s,
                           "play_s": play_s, "first_audio_s": synth_s,
                           "bytes": len(audio)}

    def wait_for_wake_word(self, timeout: float = 10.0) -> bool:
        if self.wake is None:
            return True  # No wake word, always ready
        start = time.time()
        if not self.wake.is_active() if hasattr(self.wake, "is_active") else True:
            self.wake.start() if hasattr(self.wake, "start") else None
        try:
            while time.time() - start < timeout:
                if self._check_interrupted():
                    return False
                # In mock, we rely on external control; in real, record small chunks
                # For now, just check if wake_next was set via mock
                # This is simplified for the interface
                time.sleep(0.01)
            return False
        finally:
            self.wake.stop() if hasattr(self.wake, "stop") else None

    def parse_command(self, text: str) -> VoiceCommand | None:
        try:
            return self.parser.parse(text)
        except Exception:
            # The fallback used to name a CommandKind that does not exist, so
            # the safety net raised instead of catching. Unrecognised speech is
            # a question.
            return VoiceCommand(
                kind=CommandKind.QUERY,
                text=text,
                original=text,
                dangerous=False,
            )

    def confirm_dangerous(
        self, cmd: VoiceCommand, timeout: float | None = None
    ) -> VoiceConfirmation:
        timeout = timeout or self.confirmation_timeout_s
        prompt = f"Confirm dangerous action: {cmd.text}? Say yes or no."
        self.speak(prompt)
        try:
            resp = self.listen_once(timeout=timeout)
            norm = resp.lower().strip()
            confirmed = norm in ("yes", "y", "affirmative", "confirm", "ok", "okay", "sure")
            return VoiceConfirmation(confirmed=confirmed, text=norm)
        except (VoiceTimeout, VoiceRecognitionError):
            return VoiceConfirmation(confirmed=False, text="timeout")

    def handle_error(self, error: Exception) -> str:
        """Generate appropriate response for errors."""
        if isinstance(error, VoiceTimeout):
            return "Sorry, I didn't hear you. Please try again."
        if isinstance(error, VoiceRecognitionError):
            return "Sorry, I couldn't understand that. Please try again."
        if isinstance(error, VoiceActivationError):
            return "Wake word detection failed."
        return "Sorry, a voice error occurred. Please try again."


class VoiceInterrupted(VoiceError):
    """Interrupted during voice operation."""


# Alias for backward compatibility
# (class already defined as VoiceInterrupted)


def create_mock_orchestrator() -> VoiceOrchestrator:
    """Create a fully mocked voice orchestrator for testing."""
    return VoiceOrchestrator(
        mic=MockMicrophone(),
        speaker=MockSpeaker(),
        stt=MockSpeechToText(),
        tts=MockTextToSpeech(),
        wake=MockWakeWordDetector(),
        simulated=True,
    )
