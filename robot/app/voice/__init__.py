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

import logging
import re
import threading
import time
from abc import ABC, abstractmethod
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from app.core.commands import CommandKind
from app.voice.envelope import speech_envelope
from app.voice.speech_shape import is_voice, speech_shape
from app.voice.transcript import noise_reason

logger = logging.getLogger("robot.voice")

# Everything `confirm_dangerous` accepts as an answer. It is a constant rather
# than a literal inside the method because the same list has to be handed to the
# noise gate: "no" is a two-letter transcript the shortest-word rule would throw
# away, and an unanswered confirmation must read as no, not as silence.
#
# Both scripts are listed because the recogniser and the speaker are being moved
# to Hindi in different steps: today Vosk returns English words for an English
# model, and the moment `vosk-model-small-hi` is wired it returns Devanagari. A
# confirmation gate that only knew one of them would silently treat the other as
# a refusal - which is the safe direction, but would make the robot unaskable.
CONFIRM_ANSWERS = ("yes", "y", "no", "n", "affirmative", "negative", "confirm",
                   "cancel", "ok", "okay", "sure", "stop",
                   "हाँ", "हां", "जी", "जी हाँ", "जी हां", "हाँ जी", "हां जी",
                   "ठीक", "ठीक है", "कर", "करो", "ना", "नहीं", "नही", "रद्द",
                   "रुक", "रुक जा")
# Spoken whenever a heard utterance could not be answered - the transcript was
# too mangled to act on, the model turn failed, or the turn timed out. Measured
# live 2026-11-23: the operator asked several questions in a row and heard
# nothing back, which reads as a deaf robot even though the microphone worked.
# The earlier fallback listed topics ("ask me my name, battery..."); he asked for
# a repeat request in Hindi instead, so that is the one sentence every dead end
# speaks.
REPEAT_REQUEST_SPEECH = ("क्षमा करें, मैं ठीक से समझ नहीं पाया। "
                        "कृपया दोबारा और विस्तार में बताइए।")
# The affirmative half of that list, spelled out rather than derived, so a
# negative word can never be re-classified as consent by a substring match.
# Matching stays exact-and-whole rather than token-any, on purpose: this gate
# consents to a dangerous action, so the failure worth avoiding is a sentence
# that merely *contains* "हाँ" being read as yes.
_CONFIRMED_ANSWERS = ("yes", "y", "affirmative", "confirm", "ok", "okay", "sure",
                      "हाँ", "हां", "जी", "जी हाँ", "जी हां", "हाँ जी", "हां जी",
                      "ठीक", "ठीक है", "कर", "करो")


class VoiceError(Exception):
    """Base voice error."""


class VoiceTimeout(VoiceError):
    """Timeout waiting for speech."""


class VoiceRecognitionError(VoiceError):
    """Speech recognition failed."""


class VoiceSelfSpeech(VoiceRecognitionError):
    """The capture was this robot's own playback returning through the mic.

    A subclass so every existing caller that tolerates "could not recognise
    that" still works; the listener logs the distinct class so a bench can tell
    a self-echo drop from a real failed transcription.
    """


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
                     threshold: float = 400.0, timeout: float = 5.0,
                     min_voiced_s: float = 0.0,
                     on_chunk: Any = None) -> bytes:
        """Capture one utterance: wait for speech, stop when it ends.

        The default is the honest fallback for a backend that cannot stream -
        take a blind window, exactly as `record()` does. A real microphone
        overrides this, because a fixed window cuts a spoken question in half
        and no matcher can recover from that.

        `min_voiced_s` (the shortest stretch of audio above `threshold` that can
        count as speech) is accepted and ignored here: a blind window has no
        voiced duration to measure, and inventing one would be a fake gate.

        `on_chunk` is accepted and ignored here too. A backend that only has a
        blind window cannot hand out the utterance as it is spoken, so it cannot
        be decoded while the operator is still talking.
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
    def play(self, audio: bytes, check_interrupt: Callable[[], bool] | None = None) -> None:
        """Play audio bytes. Non-blocking if possible.

        `check_interrupt`, when given, is polled during playback. If it returns
        True, playback should stop as soon as possible - the operator said
        something and the robot needs to listen.
        """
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
    # Whether this backend can transcribe audio that is still being spoken. A
    # batch-only decoder is handed the whole utterance after the operator stops,
    # so every second of the question is also a second of silence from the robot;
    # a streaming one is fed chunk by chunk while the mouth is still moving and
    # only the backlog is left to wait for.
    streaming: bool = False

    @abstractmethod
    def transcribe(self, audio: bytes) -> str:
        """Transcribe audio bytes to text. Raises on failure."""
        raise NotImplementedError

    def is_available(self) -> bool:
        """Whether this backend can really transcribe right now."""
        return not self.simulated

    def begin_stream(self) -> None:  # noqa: B027 - optional hook, no-op default
        """Open one incremental recognition. Only called when `streaming`."""

    def feed(self, chunk: bytes) -> None:  # noqa: B027 - optional hook, no-op default
        """Hand one captured chunk over, while the operator is still talking.

        Must never block on the decode: the caller is reading a live device, and
        audio that is not taken off the pipe in time is audio that is lost.
        """

    def end_stream(self) -> str:
        """Close the stream opened by `begin_stream` and return its transcript."""
        return ""

    def abort_stream(self) -> None:  # noqa: B027 - optional hook, no-op default
        """Close the stream and throw the transcript away (no utterance, or barge-in)."""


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
        "dart",
        "move backward",
        "go backward",
        "backward",
        "back",
        "reverse",
        "turn left",
        "left",
        "turn right",
        "right",
        "rotate left",
        "rotate right",
        "spin",
        "move",
        "drive",
        "autodrive",
    }

    @staticmethod
    def _normalize(text: str) -> str:
        return text.lower().strip().strip(".,!?")

    @classmethod
    def is_bare_motion(cls, text: str, allowed: Any = None) -> bool:
        """True when the *whole* utterance is one motion word and nothing else.

        `parse` matches a keyword anywhere in the sentence, which is right for a
        command and wrong for deciding whether somebody was speaking to this
        robot: "and then we moved forward" parses as MOVE and is a sentence about
        other people. An exact match is the difference.

        `allowed`, when given, can only narrow the list - a word that this
        parser does not read as a movement is never a movement, whatever the
        configuration says.
        """
        if not text:
            return False
        norm = cls._normalize(text)
        if norm not in cls.MOVE_KEYWORDS:
            return False
        if allowed is None:
            return True
        return norm in {str(word).strip().lower() for word in allowed}

    @classmethod
    def parse(cls, text: str) -> VoiceCommand | None:
        if not text:
            return None
        norm = cls._normalize(text)
        original = text

        # Stop/abort - highest priority (English + Hindi + Hinglish)
        stop_pattern = (
            r"\b(stop|stops|stopped|stopping|halt|halts|abort|cancel|cease|estop|"
            r"ruko|ruk|roko|rok|band|bas)\b"
            r"|(?:^|\s)(?:रुक|रुको|रुकिए|रुक\s*जाओ|रोक|रोको|रोक\s*दो|बंद|बंद\s*करो|बस|बस\s*करो)(?:\s|$)"
        )
        if re.search(stop_pattern, norm):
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

        # Go to room / place
        if re.search(r"go to (?:the )?(next room|room|waypoint|w\d+|\w+)", norm):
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
            if "dart" in norm or "forward" in norm:
                return VoiceCommand(
                    kind=CommandKind.MOVE,
                    text="move forward",
                    original=original,
                    dangerous=True,
                    needs_confirmation=True,
                    params={"direction": "forward"},
                )
            if "back" in norm or "reverse" in norm:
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

    def play(self, audio: bytes, check_interrupt: Callable[[], bool] | None = None) -> None:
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
    # Shortest stretch of above-floor audio that can be a sentence, and whether a
    # transcript has to earn its way to a spoken turn. Both exist because of one
    # measured failure: a microphone whose floor sat above the gate ran the full
    # window every turn, Vosk printed "the", and the robot answered out loud every
    # eight seconds. See app.voice.transcript.
    min_voiced_s: float = 0.0
    transcript_gate: bool = True
    # Acoustic voice check before recognition. The room crosses the energy gate
    # - measured live 2026-11-23, the gate was 250 rms while the room's own p95
    # chunk was 290 - and Vosk turns that noise into fluent English
    # ("the people i pulled over for up to date could be available") that the
    # transcript gate cannot tell from a sentence. So the capture is measured
    # before it is decoded: a person's voice repeats at a pitch period, a fan or
    # the microphone's AGC recovering after a clip does not. See
    # app.voice.speech_shape. Off in the dataclass for the same reason as
    # `gate_capture`: only a capture that came from a real microphone can be
    # asked, and the builder turns it on when the config asks for it.
    voice_check: bool = False
    voice_min_s: float = 0.16
    pitch_strength: float = 0.55
    shape_dropped: int = 0
    # Chunk-RMS percentiles the gate was set from, empty when the room was never
    # sampled. The screen shows it so a threshold is never an unexplained number.
    noise_floor: dict[str, float] = field(default_factory=dict)
    noise_dropped: int = 0
    last_noise: str = ""
    last_gate: dict[str, Any] = field(default_factory=dict)
    # Consecutive windows in which nothing crossed the floor, and how many of
    # them stop being a quiet house and start being a robot that cannot hear.
    # Measured 2026-11-01: the pinned PnP microphone reads this room at p50 144 /
    # p95 162 rms and peaked at 180 with a question playing on the speaker at
    # full card volume, while the inherited gate was 1200. Every window came
    # back "quiet room" - identical to an empty house, at debug level.
    quiet_streak: int = 0
    deaf_after_windows: int = 12
    simulated: bool = True
    _last_listen_time: float = 0.0
    _listening: bool = False
    _interrupted: bool = False
    # Per-stage seconds for the most recent listen and speak. A turn total cannot
    # say which stage is slow, and the latency work needs capture, recognition,
    # synthesis and playback measured separately on the board.
    last_listen: dict[str, float] = field(default_factory=dict)
    last_speak: dict[str, float] = field(default_factory=dict)
    # The screen cannot sample the speaker from another process, so it is handed
    # the measured envelope of the exact bytes about to play. `VoiceService`
    # installs this; None (never installed, or an older stand-in orchestrator)
    # simply means no lip-sync, and speaking still works.
    on_speech: Callable[[dict[str, Any] | None], None] | None = None
    # Viseme lip-sync asks eSpeak one extra synthesis per word to learn where the
    # syllables actually fall. It runs beside playback, never before it, so first
    # audio is untouched - but it is extra work on a Pi 4 that is already running
    # a model, a camera and a listener, so the operator can turn it off and go
    # back to the loudness-only mouth that shipped before this.
    speech_visemes: bool = True
    # The speaker (Pi 3.5 mm jack) and the microphone (USB conference puck) have
    # no hardware echo path, so the robot hears its own voice. Waveform matching
    # cannot identify the copy - measured 2026-11-23: the USB capture clock runs
    # ~0.1 % off playback, which rotates a 1 kHz copy a full cycle every 0.25 s -
    # so the guard uses WHEN the capture ran: a voiced onset inside a playback
    # window, or a capture that was still recording through one, belongs to
    # that playback and is never turned into a turn.
    echo_guard: bool = True
    # Measured acoustic round trip speaker -> mic on this bench 2026-11-23 is
    # 0.68-0.74 s (a 0.3 s tail let a late fragment reach Vosk).
    echo_tail_s: float = 0.9
    echo_dropped: int = 0
    last_echo: str = ""
    _play_windows: deque = field(default_factory=deque)
    _play_lock: threading.Lock = field(default_factory=threading.Lock)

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

    # -- own-voice bookkeeping --------------------------------------------- #

    def _playback_started(self) -> None:
        """Open a window before the first sample can reach the amplifier.

        Recorded before `speaker.play` so the listener can classify a capture
        that begins while this clip is still running. The end is filled in when
        playback returns, closing the window; an open window (`inf`) is a clip
        that is sounding right now.
        """
        now = time.monotonic()
        with self._play_lock:
            self._play_windows.append([now, float("inf")])
            cutoff = now - 60.0
            while self._play_windows and self._play_windows[0][1] < cutoff:
                self._play_windows.popleft()

    def _playback_ended(self) -> None:
        with self._play_lock:
            if self._play_windows and self._play_windows[-1][1] == float("inf"):
                self._play_windows[-1][1] = time.monotonic()

    def speaking(self) -> bool:
        """True while a clip is playing, or inside the echo tail after one."""
        now = time.monotonic()
        with self._play_lock:
            return any(start <= now <= end + self.echo_tail_s
                       for start, end in self._play_windows)

    def _capture_is_self_echo(self, onset_at: float,
                              captured_s: float = 0.0) -> str | None:
        """Name the own-voice evidence in a capture, or None if there is none.

        A capture is an interval, not a point. Two shapes are this robot's own
        playback:

          - the voiced onset landed inside a window or its tail (`"onset"`);
          - the capture opened just before a window - a click, the table, the
            operator moving - and was still recording while the speaker ran,
            so the audio behind the onset was the robot's own sentence
            (`"overlap"`). Measured 2026-11-23: classifying on the onset alone
            let exactly this capture through, and Vosk decoded the Hindi reply
            it contained into English nonsense that was answered out loud.

        `record_gated` keeps 0.5 s of preroll before the onset, and the onset is
        *seen* up to a chunk late, so the capture begins up to 0.75 s early.
        The end already carries `echo_tail_s` for the measured 0.68-0.74 s
        acoustic round trip after the last sample.
        """
        start = onset_at - 0.75
        end = onset_at + max(0.0, captured_s - 0.5)
        now = time.monotonic()
        with self._play_lock:
            for w_start, w_end in self._play_windows:
                closed = w_end if w_end != float("inf") else now
                if w_start - 0.25 <= onset_at <= closed + self.echo_tail_s:
                    return "onset"
                if start <= closed + self.echo_tail_s and end >= w_start:
                    return "overlap"
        return None

    def _playback_gap(self, onset_at: float) -> float | None:
        """Seconds from the nearest playback end, when a capture lands close.

        Returned only for a capture within five seconds of a clip, so a normal
        conversation does not fill the journal. It exists to check
        `echo_tail_s` against the device instead of trusting it: an accepted
        onset that sits a fraction of a second past the tail is the number a
        longer tail has to cover.
        """
        now = time.monotonic()
        nearest: float | None = None
        with self._play_lock:
            for _, w_end in self._play_windows:
                delta = onset_at - (w_end if w_end != float("inf") else now)
                if abs(delta) <= 5.0 and (nearest is None or abs(delta) < abs(nearest)):
                    nearest = delta
        return nearest

    def _count_quiet_window(self) -> None:
        """Warn once when a long run of "quiet room" means the bar is above the mic.

        A gate the microphone can never reach looks exactly like nobody talking:
        same empty capture, same reason, forever, logged at debug. The streak is
        the only thing that tells those two states apart, so it gets a warning a
        bench can see without opening the journal looking for it.
        """
        self.quiet_streak += 1
        if self.quiet_streak != self.deaf_after_windows:
            return
        floor = self.noise_floor.get("p95")
        logger.warning(
            "voice heard nothing for %d windows: gate=%.0f rms, room floor=%s. "
            "If a spoken sentence is refused too, the bar is above what this "
            "microphone reads - measure it and lower mic_silence_rms.",
            self.quiet_streak, self.silence_rms,
            f"p95 {floor:.0f}" if isinstance(floor, (int, float)) else "unmeasured",
        )

    def listen_once(self, timeout: float | None = None, *,
                    trusted: Sequence[str] = ()) -> str:
        """Capture one utterance and transcribe it, or say why there was none.

        `trusted` is the set of transcripts the caller asked for - a yes/no
        answer, for instance. Everything else has to clear the noise gate, because
        a decoder handed a silent room does not return "nothing", it returns a
        word, and that word used to become a spoken answer.
        """
        timeout = min(timeout or self.listen_timeout_s, 2.0)
        self._listening = True
        self.last_listen = {}
        # One recogniser per utterance, opened before the microphone is. Loading
        # the model has to happen here rather than after the speech, or its cost
        # lands on the answer instead of on the silence.
        stream = bool(self.gate_capture and getattr(self.stt, "streaming", False))
        opened = False
        if stream:
            self.stt.begin_stream()
            opened = True
        try:
            started = time.monotonic()
            if self.gate_capture:
                audio = self.mic.record_gated(max_s=self.utterance_max_s,
                                              silence_s=self.tail_silence_s,
                                              threshold=self.silence_rms,
                                              timeout=timeout,
                                              min_voiced_s=self.min_voiced_s,
                                              on_chunk=(self.stt.feed
                                                        if stream else None))
            else:
                audio = self.mic.record(timeout=timeout)
            capture_s = time.monotonic() - started
            gate = dict(getattr(self.mic, "last_gate", None) or {})
            if gate:
                self.last_gate = gate
            onset_at = gate.get("onset_at")
            echo_shape = None
            if self.echo_guard and onset_at is not None:
                echo_shape = self._capture_is_self_echo(
                    float(onset_at), float(gate.get("seconds") or 0.0))
            if echo_shape is not None:
                # Emergency Stop Priority (AGENTS.md Rule 1):
                # When playback is active (e.g. robot speaking commentary while driving),
                # an operator shouting STOP / RUKO / HALT must immediately interrupt
                # the playback and halt the robot, rather than being discarded as self-echo.
                candidate_text = ""
                if opened:
                    try:
                        candidate_text = self.stt.end_stream()
                    except Exception:
                        candidate_text = ""
                    opened = False
                elif audio:
                    try:
                        candidate_text = self.stt.transcribe(audio)
                    except Exception:
                        candidate_text = ""

                candidate_tokens = set(re.findall(r"\b\w+\b", candidate_text.lower()))
                stop_tokens = frozenset({
                    "stop", "stops", "top", "tom", "pop", "hop", "cop", "tap",
                    "step", "stock", "stub", "stuff", "shop", "halt", "pause",
                    "ruk", "roko", "rok", "ruko", "band", "bas", "tham",
                    "abort", "cancel", "freeze", "stuck", "quiet", "shut",
                    "drop", "dock", "sock", "talk", "wait", "hold", "cut",
                })
                hindi_stops = ("stop", "रुको", "रुक", "रोको", "रोक", "बंद", "बस", "थम")
                is_breakthrough_stop = bool(candidate_tokens & stop_tokens) or any(
                    k in candidate_text for k in hindi_stops
                )

                if is_breakthrough_stop:
                    logger.warning(
                        "voice STOP command %r broke through self-echo guard!", candidate_text
                    )
                    if hasattr(self.speaker, "stop"):
                        self.speaker.stop()
                    text = candidate_text
                    self.quiet_streak = 0
                    self.last_listen = {
                        "capture_s": round(capture_s, 3),
                        "stt_s": 0.0,
                        "audio_bytes": len(audio) if audio else 0,
                    }
                    self._last_listen_time = time.time()
                    return text

                self.echo_dropped += 1
                self.last_echo = (f"{echo_shape} {float(onset_at):.2f} s inside "
                                  f"own playback (seen {self.echo_dropped})")
                self.last_listen = {"capture_s": round(capture_s, 3),
                                    "echo": 1}
                logger.info("voice self-echo rejected: %s", self.last_echo)
                raise VoiceSelfSpeech("own playback")
            if self.echo_guard and onset_at is not None:
                gap = self._playback_gap(float(onset_at))
                if gap is not None:
                    # A capture this close to a clip is the only case the tail
                    # decision can be wrong about; print the distance instead of
                    # trusting the configured number.
                    logger.info(
                        "voice capture near playback: onset %+.2f s from clip "
                        "end (echo_tail_s=%.2f)", gap, self.echo_tail_s)
            if self._check_interrupted():
                raise VoiceInterrupted("Interrupted during listen")
            if not audio:
                if opened:
                    self.stt.abort_stream()
                    opened = False
                self.last_listen = {"capture_s": round(capture_s, 3)}
                reason = gate.get("reason") or ""
                if reason == "quiet room":
                    self._count_quiet_window()
                else:
                    self.quiet_streak = 0
                if reason:
                    # Why the room produced nothing is a fact the screen can show:
                    # a quiet room and a dead microphone must not look alike.
                    raise VoiceTimeout(f"no utterance ({reason})")
                raise VoiceTimeout("No audio captured")
            self.quiet_streak = 0
            # The capture exists, but the room can open an energy gate: live
            # 2026-11-23 the gate was 250 rms and the room's p95 chunk 290, so
            # room tone crossed it for two chunks and Vosk printed a sentence
            # that was answered aloud. Measure the audio before it is decoded.
            shape: dict[str, Any] = {}
            if self.voice_check:
                shape_started = time.monotonic()
                shape = speech_shape(
                    audio, int(getattr(self.mic, "sample_rate", 16_000)),
                    strength=self.pitch_strength)
                shape["shape_s"] = round(time.monotonic() - shape_started, 3)
                if not is_voice(shape, self.voice_min_s):
                    if opened:
                        self.stt.abort_stream()
                        opened = False
                    self.shape_dropped += 1
                    self.noise_dropped += 1
                    self.last_noise = (
                        f"{shape['periodic_s']:.2f} s periodic of "
                        f"{shape['frames']} frames, peak {shape['peak']:.0f} rms "
                        f"[no voice]")
                    self.last_listen = {"capture_s": round(capture_s, 3), **shape}
                    logger.info(
                        "voice noise rejected: no periodic voice (%.2f s "
                        "periodic, best %.2f, peak %.0f rms, level cv %.2f)",
                        shape["periodic_s"], shape["best"], shape["peak"],
                        shape["level_cv"])
                    raise VoiceRecognitionError("not an utterance (no voice)")
            started = time.monotonic()
            text = (self.stt.end_stream() if opened
                    else self.stt.transcribe(audio))
            opened = False
            self.last_listen = {
                "capture_s": round(capture_s, 3),
                "stt_s": round(time.monotonic() - started, 3),
                "audio_bytes": len(audio),
                **shape,
            }
            if not text:
                raise VoiceRecognitionError("Empty transcription")
            if self.transcript_gate:
                reason = noise_reason(text, allow=trusted)
                if reason:
                    self.noise_dropped += 1
                    self.last_noise = f"{text} [{reason}]"
                    logger.info("voice noise rejected: %r (%s)", text, reason)
                    raise VoiceRecognitionError(f"not an utterance ({reason})")
            self._last_listen_time = time.time()
            return text
        finally:
            if opened:
                # A turn that left by an exception must not hand a half-decoded
                # utterance to the next one.
                try:
                    self.stt.abort_stream()
                except Exception:  # noqa: BLE001 - cleanup never makes the turn fail
                    logger.debug("stt stream cleanup failed", exc_info=True)
            self._listening = False

    def stop_speaking(self) -> None:
        """Kill the current playback, if the speaker can be killed."""
        stop = getattr(self.speaker, "stop", None)
        if callable(stop):
            stop()

    def _publish_speech(self, payload: dict[str, Any] | None) -> None:
        """Hand the speech envelope to whoever shows it.

        Lip-sync is decoration: a screen that cannot take the payload, or a hook
        that raises, must never cost the robot its voice.
        """
        # Every publish moves the generation, including the one that clears it. A
        # viseme track that finishes after its clip stopped must not put a mouth
        # back on a face that has already gone quiet.
        self._speech_seq = getattr(self, "_speech_seq", 0) + 1
        hook = getattr(self, "on_speech", None)
        if hook is None:
            return
        try:
            hook(payload)
        except Exception:  # noqa: BLE001 - the face is not worth losing speech
            logger.debug("speech envelope hook failed", exc_info=True)

    def _start_viseme_track(self, text: str, payload: dict[str, Any],
                            seq: int) -> None:
        """Ask the engine for its own syllable timing, beside the playback.

        The thread is the entire reason this costs nothing to speak: the clip is
        already on its way to the amplifier when the first measurement is taken,
        so an answer that takes a quarter of a second to map is still lip-synced
        from its second word onward. A track that arrives after the speaker has
        cleared itself is dropped by the generation guard rather than reopening a
        closed mouth.
        """
        track_for = getattr(self.tts, "phoneme_track", None)
        if not callable(track_for):
            return

        def run() -> None:
            started = time.monotonic()
            try:
                vis = track_for(text, env=payload["env"], rate=payload["rate"],
                                duration_s=payload["duration_s"]) or []
            except Exception:  # noqa: BLE001 - the voice does not depend on this
                logger.debug("viseme track failed", exc_info=True)
                return
            took_ms = round((time.monotonic() - started) * 1000.0, 1)
            if not vis or getattr(self, "_speech_seq", 0) != seq:
                return
            merged = dict(payload)
            merged["vis"] = vis
            self._publish_speech(merged)
            logger.info("viseme track: %d shapes in %.0f ms for %d words",
                        len(vis), took_ms, len(text.split()))

        threading.Thread(target=run, name="viseme-track", daemon=True).start()

    def speak(self, text: str, check_interrupt: Callable[[], bool] | None = None) -> None:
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
        # Measured off the bytes that are about to play, so the kiosk's jaw
        # follows this sentence rather than a wave it invented. The measurement
        # happens before `started_at` because it costs a pass over the samples:
        # the timestamp has to be as close to the spawn as this design allows.
        env = speech_envelope(audio)
        payload = {
            "text": text,
            "started_at": time.time(),
            "duration_s": env["duration_s"],
            "rate": env["rate"],
            "frames": len(env["env"]),
            "env": env["env"],
        }
        self._publish_speech(payload)
        if self.speech_visemes:
            self._start_viseme_track(text, payload, self._speech_seq)
        started = time.monotonic()
        self._playback_started()
        try:
            self.speaker.play(audio, check_interrupt=check_interrupt)
        finally:
            # Close the playback window before clearing the face: the gap the
            # next sentence leaves is the only time a person can be told apart
            # from this robot's own return echo.
            self._playback_ended()
            # None is the contract for "the speaker is done". The board has no
            # way to know that by itself, and a payload left standing would keep
            # the mouth moving over silence.
            self._publish_speech(None)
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
        prompt = f"खतरनाक कमांड है: {cmd.text}। पुष्टि के लिए हाँ या ना बोलिए।"
        self.speak(prompt)
        try:
            resp = self.listen_once(timeout=timeout, trusted=CONFIRM_ANSWERS)
            norm = resp.lower().strip()
            confirmed = norm in _CONFIRMED_ANSWERS
            return VoiceConfirmation(confirmed=confirmed, text=norm)
        except (VoiceTimeout, VoiceRecognitionError):
            return VoiceConfirmation(confirmed=False, text="timeout")

    def handle_error(self, error: Exception) -> str:
        """Generate appropriate response for errors."""
        if isinstance(error, VoiceTimeout):
            return "क्षमा करें, मुझे सुनाई नहीं दिया। फिर से पूछिए।"
        if isinstance(error, VoiceRecognitionError):
            return "क्षमा करें, मैं समझ नहीं पाया। फिर से बोलिए।"
        if isinstance(error, VoiceActivationError):
            return "वेक वर्ड नहीं मिला।"
        return "आवाज़ में कोई समस्या हुई। फिर से कोशिश कीजिए।"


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
