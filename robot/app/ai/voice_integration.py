"""Voice AI Integration - connects voice, STT, TTS, AI, face.

Simple orchestrator for end-to-end voice interaction.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any, Callable, Optional

from app.ai import AIAgent
from app.ui.face import AnimatedFace, FaceState
from app.voice import (
    CommandParser,
    Microphone,
    MockMicrophone,
    MockSpeaker,
    MockSpeechToText,
    MockTextToSpeech,
    Speaker,
    SpeechToText,
    TextToSpeech,
)

logger = logging.getLogger("shresth.voice_ai")


@dataclass
class VoiceSession:
    listening: bool = False
    thinking: bool = False
    speaking: bool = False
    last_utterance: str = ""
    last_response: str = ""
    error_count: int = 0


class VoiceAI:
    """End-to-end voice AI integration."""

    def __init__(
        self,
        mic: Microphone | None = None,
        speaker: Speaker | None = None,
        stt: SpeechToText | None = None,
        tts: TextToSpeech | None = None,
        agent: AIAgent | None = None,
        face: AnimatedFace | None = None,
    ) -> None:
        self.mic = mic or MockMicrophone()
        self.speaker = speaker or MockSpeaker()
        self.stt = stt or MockSpeechToText()
        self.tts = tts or MockTextToSpeech()
        self.agent = agent
        self.face = face or AnimatedFace()
        self.session = VoiceSession()
        self.on_response: Optional[Callable[[str, str], None]] = None  # (utterance, response)

    def is_ready(self) -> bool:
        """Check if voice AI is ready."""
        ready = True
        if not self.mic.is_available():
            ready = False
            logger.warning("mic not available")
        if not self.speaker.is_available():
            ready = False
            logger.warning("speaker not available")
        return ready

    def listen_once(self, timeout: float = 5.0) -> Optional[str]:
        """Listen for one utterance."""
        self.session.listening = True
        if self.face:
            self.face.listening()
        try:
            audio = self.mic.record(timeout=timeout)
            if not audio:
                return None
            text = self.stt.transcribe(audio)
            self.session.last_utterance = text
            self.session.listening = False
            return text.strip() if text else None
        except Exception as exc:
            logger.error("listen failed: %s", exc)
            self.session.listening = False
            self.session.error_count += 1
            if self.face:
                self.face.error()
            return None
        finally:
            if self.face and self.session.listening is False and self.state_idle():
                pass

    def process_utterance(self, text: str) -> Optional[str]:
        """Process utterance through AI agent."""
        if not text or not self.agent:
            return None
        self.session.thinking = True
        if self.face:
            self.face.thinking()
        try:
            cmd = CommandParser.parse(text)
            if cmd:
                # Simple command handling
                if cmd.kind.value == "stop":
                    self.session.last_response = "Stopping."
                    return self.session.last_response
            reply = self.agent.chat(text)
            resp = reply.reply if reply else "I understand."
            self.session.last_response = resp
            return resp
        except Exception as exc:
            logger.error("process failed: %s", exc)
            self.session.error_count += 1
            if self.face:
                self.face.error()
            return "I encountered an error."
        finally:
            self.session.thinking = False

    def speak(self, text: str) -> None:
        """Speak response."""
        if not text:
            return
        self.session.speaking = True
        if self.face:
            self.face.speaking()
        try:
            audio = self.tts.synthesize(text)
            if audio:
                self.speaker.play(audio)
        except Exception as exc:
            logger.error("speak failed: %s", exc)
            self.session.error_count += 1
            if self.face:
                self.face.error()
        finally:
            self.session.speaking = False
            if self.face:
                self.face.idle()

    def full_turn(self, timeout: float = 5.0) -> bool:
        """Do a full listen-process-speak turn."""
        text = self.listen_once(timeout)
        if not text:
            return False
        resp = self.process_utterance(text)
        if resp:
            self.speak(resp)
            if self.on_response:
                self.on_response(text, resp)
            return True
        return False

    def state_idle(self) -> bool:
        return not (self.session.listening or self.session.thinking or self.session.speaking)

    def get_status(self) -> dict[str, Any]:
        return {
            "ready": self.is_ready(),
            "listening": self.session.listening,
            "thinking": self.session.thinking,
            "speaking": self.session.speaking,
            "mic_ok": self.mic.is_available(),
            "speaker_ok": self.speaker.is_available(),
            "last_utterance": self.session.last_utterance,
            "last_response": self.session.last_response,
            "error_count": self.session.error_count,
        }


__all__ = ["VoiceAI", "VoiceSession"]
