"""Threaded voice service: listens off the main loop, commands on it.

The runtime's main loop owns the serial link, so it must never block on a
microphone or a speaker. This service runs the listen/transcribe cycle on its
own daemon thread and hands the finished text to the loop through a queue; the
loop decides what to do with it (always through `submit()`), and the thread
speaks whatever comes back.

A dead or silent microphone therefore costs a conversation turn, never a
heartbeat.
"""
from __future__ import annotations

import logging
import queue
import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Any

from app.voice import VoiceRecognitionError, VoiceTimeout

logger = logging.getLogger("robot.voice.service")


def _fmt(value: Any) -> str:
    """Stage seconds for the log line. A stage that did not run says so."""
    if value is None:
        return "n/a"
    return f"{float(value):.3f}"


class VoiceService:
    """Owns one `VoiceOrchestrator` and the thread that drives it."""

    def __init__(self, orchestrator: Any, *, reply_timeout_s: float = 10.0,
                 retry_delay_s: float = 1.0,
                 on_activity: Callable[[str], None] | None = None,
                 on_transcript: Callable[[str, str], None] | None = None) -> None:
        self.voice = orchestrator
        self.reply_timeout_s = float(reply_timeout_s)
        self.retry_delay_s = float(retry_delay_s)
        self.on_activity = on_activity
        self.on_transcript = on_transcript
        self._requests: queue.Queue[str] = queue.Queue()
        # (kind, text) with kind in {"final", "frag"}: `final` is a whole
        # answer, `frag` is one streamed sentence of an answer in progress.
        self._events: queue.Queue[tuple[str, str]] = queue.Queue()
        self._cancel = threading.Event()
        self._slow_until = 0.0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.last_error = ""
        self.turns = 0
        self.heard: list[str] = []
        # Stage timings for recent turns, oldest first, bounded so a long-running
        # service cannot grow memory from its own instrumentation.
        self.turn_timings: deque[dict[str, Any]] = deque(maxlen=64)
        self.last_turn: dict[str, Any] = {}

    # -- lifecycle -------------------------------------------------------- #

    def start(self) -> VoiceService:
        if self._thread is not None:
            return self
        self._thread = threading.Thread(target=self._loop, name="voice-listener",
                                        daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=self.reply_timeout_s + 2.0)
            self._thread = None

    @property
    def running(self) -> bool:
        return self._thread is not None and not self._stop.is_set()

    # -- voice thread ----------------------------------------------------- #

    def _loop(self) -> None:
        while not self._stop.is_set():
            self._activity("listening")
            self._discard_stale_replies()
            try:
                text = self.voice.listen_once()
            except (VoiceTimeout, VoiceRecognitionError) as exc:
                # Nobody said anything. That is the normal state of a quiet
                # room, not a fault to page about.
                self.last_error = str(exc)
                logger.debug("voice heard nothing: %s", exc)
                self._activity("idle")
                self._stop.wait(self.retry_delay_s)
                continue
            except Exception as exc:  # noqa: BLE001 - one bad turn is not fatal
                self.last_error = f"{type(exc).__name__}: {exc}"
                logger.warning("voice listen failed: %s", self.last_error)
                self._activity("idle")
                self._stop.wait(self.retry_delay_s)
                continue
            if not text:
                self._activity("idle")
                self._stop.wait(self.retry_delay_s)
                continue
            self.turns += 1
            self.heard.append(text)
            self.last_error = ""
            logger.info("voice heard: %s", text)
            self._transcript("heard", text)
            heard_at = time.monotonic()
            listen = dict(getattr(self.voice, "last_listen", None) or {})
            self._requests.put(text)
            self._activity("thinking")
            self._cancel.clear()
            fragments, reply, first_audio_s = self._collect_reply(heard_at)
            replied_at = time.monotonic()
            cancelled = self._cancel.is_set()
            self._slow_until = 0.0
            spoken_text = " ".join(fragments).strip() if fragments else reply
            # Publish even when it is empty: a turn that got no answer must not
            # leave the previous answer on the screen looking like this one.
            self._transcript("spoken", spoken_text)
            speak = dict(getattr(self.voice, "last_speak", None) or {}) if fragments else {}
            if not fragments and reply and not cancelled:
                # `cancelled` matters for the streamed case: the operator said
                # stop after sentence one, so the whole answer that lands after
                # must not start speaking again.
                self._activity("speaking")
                self.voice.speak(reply)
                speak = dict(getattr(self.voice, "last_speak", None) or {})
            self._activity("idle")
            self._record_turn(heard_at, replied_at, listen, speak,
                              fragments, first_audio_s)

    def _record_turn(self, heard_at: float, replied_at: float,
                     listen: dict[str, Any], speak: dict[str, Any],
                     fragments: list[str] | None = None,
                     first_audio_s: float | None = None) -> None:
        """Log one turn as separate stages rather than a single elapsed time.

        The latency brief is answered by journald lines like this, so each stage
        has to be attributable: `reply_s` is the wait for the robot loop to hand
        an answer back, and `first_audio_s` is when sound could have started.
        `heard_at` sits after recognition, so `stt_s` is reported beside the turn
        rather than being folded into the routing wait. For a streamed answer
        `first_audio_s` was measured at the first fragment, not derived from the
        final, because the final arrives long after speaking began.
        """
        reply_s = round(replied_at - heard_at, 3)
        tts_s = speak.get("tts_s")
        if first_audio_s is None and not fragments and tts_s is not None:
            first_audio_s = round(reply_s + tts_s, 3)
        turn = {
            "turn": self.turns,
            "capture_s": listen.get("capture_s"),
            "stt_s": listen.get("stt_s"),
            "reply_s": reply_s,
            "tts_s": tts_s,
            "first_audio_s": first_audio_s,
            "play_s": speak.get("play_s"),
            "total_s": round(time.monotonic() - heard_at, 3),
            "words": speak.get("words"),
            "fragments": len(fragments or []),
            "answered": bool(speak or fragments),
        }
        self.last_turn = turn
        self.turn_timings.append(turn)
        logger.info("voice turn %s: capture=%s stt=%s reply=%s tts=%s "
                    "first_audio=%s play=%s total=%s",
                    turn["turn"], _fmt(turn["capture_s"]), _fmt(turn["stt_s"]),
                    _fmt(turn["reply_s"]), _fmt(turn["tts_s"]),
                    _fmt(turn["first_audio_s"]), _fmt(turn["play_s"]),
                    _fmt(turn["total_s"]))

    def _collect_reply(self, heard_at: float
                       ) -> tuple[list[str], str, float | None]:
        """Wait for the answer, speaking streamed sentences as they land.

        The deterministic path answers inside a tick, so the short deadline is
        the normal case. A local model turn is tens of seconds, and the runtime
        raises the deadline for that turn only (`expect_slow_reply`). Dropping
        the answer because a timer expired would leave the robot silently
        ignoring an operator who is standing right next to it.

        A streamed answer arrives as `frag` events followed by a `final`. The
        first fragment ends the silent wait: the robot starts speaking sentence
        one while the model is still decoding sentence two, which on this board
        (measured 2026-10-15: warm TTFT under 1 s, decode ~4 tok/s) turns a
        3-10 s wait for whole audio into about a third of it. Returns
        (fragments spoken, final text, time-to-first-audio since heard_at).
        """
        fragments: list[str] = []
        reply = ""
        first_audio_s: float | None = None
        deadline = time.monotonic() + self.reply_timeout_s
        while not self._stop.is_set():
            if self._slow_until > deadline:
                deadline = self._slow_until
            now = time.monotonic()
            if now >= deadline:
                break
            try:
                kind, text = self._events.get(timeout=min(0.5, deadline - now))
            except queue.Empty:
                continue
            if kind == "final":
                reply = text
                # Fragments always precede the final, but drain defensively so
                # a reordered pair cannot strand a half-spoken answer.
                while True:
                    try:
                        k2, t2 = self._events.get_nowait()
                    except queue.Empty:
                        break
                    if k2 == "frag" and not self._cancel.is_set():
                        self._speak_now(t2)
                        fragments.append(t2)
                break
            if self._cancel.is_set():
                continue
            self._activity("speaking")
            speak_at = time.monotonic()
            self._speak_now(text)
            fragments.append(text)
            if first_audio_s is None:
                tts_s = float(
                    (getattr(self.voice, "last_speak", None) or {}).get("tts_s") or 0.0)
                first_audio_s = round(speak_at - heard_at + tts_s, 3)
        return fragments, reply, first_audio_s

    def _speak_now(self, text: str) -> None:
        """Speak one fragment; a speaker fault loses the sentence, not the turn."""
        try:
            self.voice.speak(text)
        except Exception as exc:  # noqa: BLE001 - silence is better than a dead thread
            self.last_error = f"speak failed: {type(exc).__name__}: {exc}"
            logger.warning(self.last_error)

    def expect_slow_reply(self, seconds: float) -> None:
        """Tell the listener the next answer may legitimately take this long."""
        self._slow_until = time.monotonic() + max(0.0, float(seconds))

    def _discard_stale_replies(self) -> None:
        """Drop answers for a turn that already gave up.

        Speaking a late answer after the operator has said something else would
        attribute one utterance's reply to another.
        """
        while True:
            try:
                self._events.get_nowait()
            except queue.Empty:
                return

    def _activity(self, state: str) -> None:
        if self.on_activity is None:
            return
        try:
            self.on_activity(state)
        except Exception:  # noqa: BLE001 - the face is not worth losing voice
            logger.debug("voice activity callback failed", exc_info=True)

    def _transcript(self, kind: str, text: str) -> None:
        """Publish the words themselves, cleared when there were none."""
        if self.on_transcript is None:
            return
        try:
            self.on_transcript(kind, str(text or ""))
        except Exception:  # noqa: BLE001 - the screen is not worth losing voice
            logger.debug("voice transcript callback failed", exc_info=True)

    # -- main-loop side --------------------------------------------------- #

    def drain_requests(self) -> list[str]:
        """Everything heard since the last tick. Called on the robot loop."""
        out: list[str] = []
        while True:
            try:
                out.append(self._requests.get_nowait())
            except queue.Empty:
                return out

    def pending_requests(self) -> int:
        """Heard text waiting for the main loop to act on it."""
        return self._requests.qsize()

    def reply(self, text: str) -> None:
        """Hand the speakable answer back to the voice thread."""
        if text:
            self._events.put(("final", str(text)))

    def reply_fragment(self, text: str) -> None:
        """Hand one streamed sentence to the voice thread to be spoken now.

        Called from the AI worker thread while the same turn is still
        generating; the whole answer arrives later as `reply`.
        """
        if text:
            self._events.put(("frag", str(text)))

    def cancel_speaking(self) -> None:
        """Stop speaking the answer in progress, as far as it can be stopped.

        The voice thread checks this between sentences. What it cannot do is
        hear the operator over its own speaker - true barge-in needs a second
        listener running during playback, which this board does not do - so
        this is cancellation, not interruption mid-word.
        """
        self._cancel.set()
        stop = getattr(self.voice, "stop_speaking", None)
        if callable(stop):
            try:
                stop()
            except Exception:  # noqa: BLE001 - cancelling speech must not raise
                logger.debug("stop_speaking failed", exc_info=True)

    def status(self) -> dict[str, Any]:
        return {
            "running": self.running,
            "turns": self.turns,
            "last_error": self.last_error,
            "pending": self._requests.qsize(),
            "simulated": bool(getattr(self.voice, "simulated", True)),
            # The stage breakdown of the last completed turn. Full history stays
            # in the log rather than in every status snapshot.
            "last_turn": dict(self.last_turn),
        }


__all__ = ["VoiceService"]
