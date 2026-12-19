"""Threaded voice service: always-listening, always-answering.

The voice service is ALWAYS listening. It uses two threads:

  - listener thread: continuously calls `UltrasonicArray`-style capture via
    `UltrasonicArray.scan()` ... no, wait - this is voice, not ultrasonic.
    It calls `VoiceArray.listen_once()` with a short timeout so it returns
    quickly whether or not someone spoke. Every utterance is queued.

  - speaker thread (the main loop via `_tick`): drains the queue, sends each
    utterance to the AI/deterministic answerer, and speaks the reply.

During TTS playback, `check_interrupt` lets the operator cut in: if they speak
while the robot is talking, playback stops and the new utterance is handled
immediately. Listening never stops.

Every utterance gets a spoken answer. Silence is never the answer.
"""

from __future__ import annotations

import logging
import queue
import re
import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Any

from app.voice import REPEAT_REQUEST_SPEECH, VoiceRecognitionError, VoiceSelfSpeech, VoiceTimeout

logger = logging.getLogger("robot.voice.service")

# Sentence ends a reply is split on so the robot can be interrupted: English
# punctuation plus the Devanagari danda, which is what every Hindi answer uses.
_SENTENCE_END = re.compile(r"(?<=[.!?\u0964])\s+")


def _fmt(value: Any) -> str:
    """Stage seconds for the log line. A stage that did not run says so."""
    if value is None:
        return "n/a"
    return f"{float(value):.3f}"


class VoiceService:
    """Owns one `VoiceOrchestrator` and the threads that drive it.

    Two threads run continuously:

      - `_listener_thread`: calls `UltrasonicArray.scan()`... no, calls
        `VoiceOrchestrator.listen_once()` with a short timeout (0.3s) so it
        returns quickly whether or not someone spoke. Every utterance is put
        on `self._requests`.

      - `_thread` (the main loop tick, actually): drains `self._requests`,
        routes each utterance to the answerer/AI, and speaks the reply.

    `check_interrupt` during TTS playback lets the operator cut in mid-sentence.
    """

    def __init__(self, orchestrator: Any, *, reply_timeout_s: float = 10.0,
                 retry_delay_s: float = 0.01, reply_gap_s: float = 0.25,
                 on_activity: Callable[[str], None] | None = None,
                 on_transcript: Callable[[str, str], None] | None = None,
                 on_speech: Callable[[dict[str, Any] | None], None] | None = None
                 ) -> None:
        self.voice = orchestrator
        self.reply_timeout_s = float(reply_timeout_s)
        self.retry_delay_s = float(retry_delay_s)
        # Silence the robot leaves between its own sentences. It is the window
        # in which a person is distinguishable from the robot's echo: an
        # utterance that starts in a gap is outside every playback window and
        # is accepted, so it can cut the remaining sentences off.
        self.reply_gap_s = max(0.0, float(reply_gap_s))
        self.on_activity = on_activity
        self.on_transcript = on_transcript
        self.on_speech = on_speech
        try:
            self.voice.on_speech = self._publish_speech
        except Exception:  # noqa: BLE001
            logger.debug("speech envelope hook could not be installed",
                         exc_info=True)
        # Heard utterances waiting for the main loop to act on them.
        self._requests: queue.Queue[str] = queue.Queue()
        # (kind, text) for the current turn: "final" = whole answer,
        # "frag" = streamed sentence, "ignore" = drop this turn.
        self._events: queue.Queue[tuple[str, str]] = queue.Queue()
        self._announcements: queue.Queue[str] = queue.Queue()
        self._tts_lock = threading.Lock()
        self._turn_active = threading.Event()
        self._cancel = threading.Event()
        self._slow_until = 0.0
        self._ignore_reason = ""
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._listener_thread: threading.Thread | None = None
        self._reply_thread: threading.Thread | None = None
        self.last_error = ""
        self.turns = 0
        self.heard: list[str] = []
        self.turn_timings: deque[dict[str, Any]] = deque(maxlen=64)
        self.last_turn: dict[str, Any] = {}
        self._turn_started_at: float | None = None
        # Interruption is an ordering fact, not a switch: a reply is cut off only
        # by an utterance heard *after* that reply began speaking. The old Event
        # was set on every utterance and never cleared, so once anyone had ever
        # spoken every later clip would have been killed on its first poll.
        self._heard_seq = 0
        # Which spoken answer owns the fragment run in the reply loop. A turn
        # that was replaced must not make its successor's whole answer look like
        # a receipt, or the new answer would never be spoken.
        self._speech_gen = 0
        self._seq_lock = threading.Lock()

    # -- lifecycle -------------------------------------------------------- #

    def start(self) -> VoiceService:
        if self._thread is not None:
            return self
        # Discard any stale events queued before start() so a late answer from
        # a previous turn is never spoken on a new turn.
        while True:
            try:
                self._events.get_nowait()
            except queue.Empty:
                break
        # Exactly one listener owns the capture device. A second thread here
        # used to run the same loop, so two `arecord` children raced for one
        # ALSA node: one of them blocked in `read()` and held the microphone
        # forever while the other reported a quiet room - the robot looked
        # deaf with a live device.
        self._thread = threading.Thread(target=self._listener_loop, name="voice-listener",
                                        daemon=True)
        self._thread.start()
        # Reply loop: consumes events queued by service.reply()/reply_fragment()
        # and speaks them. Without this thread, replies are queued but never
        # spoken - the listener only hears, it does not answer.
        self._reply_thread = threading.Thread(
            target=self._reply_loop, name="voice-reply-loop", daemon=True)
        self._reply_thread.start()
        return self

    def _reply_loop(self) -> None:
        """Process reply events and speak them.

        Runs on its own daemon thread. Receives ("final", text), ("frag", text),
        and ("ignore", reason) events queued by service.reply(),
        service.reply_fragment(), and service.ignore().

        A "final" event is spoken only when no fragments were already spoken
        for this turn - if fragments were sent, the final is just a receipt,
        not a second chance to speak the same answer.
        """
        fragments = 0
        first_audio_s: float | None = None
        fragments_spoken = False
        fragments_gen = -1
        while not self._stop.is_set():
            try:
                kind, text = self._events.get(timeout=0.1)
            except queue.Empty:
                continue
            # A new final or ignore ends any fragment run from the previous turn.
            # Check fragments_spoken BEFORE resetting it, so a final that
            # arrives after fragments were spoken is treated as a receipt,
            # not a second answer.
            final_should_speak = False
            if kind in ("final", "ignore"):
                # Sentences spoken before a supersede belong to the old turn.
                # Counting them here would swallow the new answer as a receipt.
                same_turn = fragments_gen == self._speech_gen
                final_should_speak = (kind == "final"
                                      and not (fragments_spoken and same_turn)
                                      and not self._cancel.is_set())
                turn_fragments = fragments  # Save before reset
                turn_first_audio_s = first_audio_s
                fragments = 0
                first_audio_s = None
                fragments_spoken = False
                fragments_gen = -1
            started = self._turn_started_at or time.monotonic()
            reply_s = time.monotonic() - started
            if kind == "final":
                # The answer landed, so this turn is over before the speaker
                # starts. Leaving the turn marked active while a long answer is
                # being spoken is what produced the spurious `ignored=timeout`
                # lines measured 2026-11-23: the deadline expired mid-sentence
                # and the listener queued an auto-clear for a turn that had
                # already been answered.
                self._turn_active.clear()
                self._turn_started_at = None
                self._activity("speaking")
                if final_should_speak:
                    # No fragments were spoken for this turn, so the final is
                    # the complete answer - speak it.
                    self._speak_now(text)
                    # Compute first_audio_s from the voice backend's timing.
                    tts_s = float(
                        (getattr(self.voice, "last_speak", None) or {}).get(
                            "first_audio_s") or 0.0)
                    turn_first_audio_s = round(
                        time.monotonic() - started + tts_s, 3)
                self._transcript("spoken", text)
                self._turn_active.clear()
                listen_data = getattr(self.voice, "last_listen", None) or {}
                self.last_turn = {
                    "ignored": False,
                    "ignore_reason": "",
                    "answered": True,
                    "reply_s": reply_s,
                    "total_s": reply_s,
                    "fragments": turn_fragments,
                    "first_audio_s": turn_first_audio_s,
                    **listen_data,
                }
                self.turn_timings.append(dict(self.last_turn))
                logger.info("voice turn answered reply=%.3f", reply_s)
            elif kind == "frag":
                if not self._cancel.is_set():
                    self._speak_now(text)
                    fragments += 1
                    fragments_spoken = True
                    fragments_gen = self._speech_gen
                    if first_audio_s is None:
                        tts_s = float(
                            (getattr(self.voice, "last_speak", None) or {}).get(
                                "tts_s") or 0.0)
                        first_audio_s = round(
                            time.monotonic() - started + tts_s, 3)
            elif kind == "auto_clear":
                # Nobody answered this turn. Silence is the one thing the
                # operator reads as a dead robot, so ask for a repeat - unless
                # part of an answer was already spoken, in which case asking to
                # repeat would contradict what he just heard and the empty
                # string only clears the screen.
                prompt = "" if fragments else REPEAT_REQUEST_SPEECH
                self._activity("speaking")
                self._speak_now(prompt)
                self._transcript("spoken", prompt)
                self._turn_active.clear()
                self._turn_started_at = None
                listen_data = getattr(self.voice, "last_listen", None) or {}
                self.last_turn = {
                    "ignored": True,
                    "ignore_reason": "timeout",
                    "answered": False,
                    "prompted": bool(prompt),
                    "reply_s": reply_s,
                    "total_s": reply_s,
                    "tts_s": None,
                    "fragments": 0,
                    "first_audio_s": None,
                    **listen_data,
                }
                self.turn_timings.append(dict(self.last_turn))
                logger.info(
                    "voice turn unanswered reply=%.3f (%s)", reply_s,
                    "asked the operator to repeat" if prompt
                    else "an answer was already partly spoken",
                )
            elif kind == "ignore":
                self._ignore_reason = text or "dropped"
                self._turn_active.clear()
                self._turn_started_at = None
                listen_data = getattr(self.voice, "last_listen", None) or {}
                self.last_turn = {
                    "ignored": True,
                    "ignore_reason": text or "dropped",
                    "answered": False,
                    "reply_s": reply_s,
                    "total_s": reply_s,
                    "tts_s": None,
                    "fragments": turn_fragments,
                    "first_audio_s": turn_first_audio_s,
                    **listen_data,
                }
                self.turn_timings.append(dict(self.last_turn))
                logger.info(
                    "voice turn ignored=%s reply=%.3f",
                    self._ignore_reason, reply_s,
                )

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=self.reply_timeout_s + 2.0)
            self._thread = None
        if self._reply_thread is not None:
            self._reply_thread.join(timeout=self.reply_timeout_s + 2.0)
            self._reply_thread = None

    @property
    def running(self) -> bool:
        return self._thread is not None and not self._stop.is_set()

    # -- listener thread: ALWAYS listening -------------------------------- #

    def _listener_loop(self) -> None:
        """Continuously listen for utterances and queue them.

        Calls `listen_once()` with a short timeout so it returns quickly
        whether or not someone spoke. Every utterance is queued for the main
        loop to answer. Never stops listening - even during TTS playback.
        """
        while not self._stop.is_set():
            # Auto-clear: if a turn is active and no reply came within
            # reply_timeout_s (or the extended _slow_until deadline), speak an
            # empty string to clear the screen.
            deadline = max(
                self._turn_started_at + self.reply_timeout_s,
                self._slow_until,
            ) if self._turn_started_at is not None else 0.0
            if (self._turn_active and self._turn_started_at is not None
                    and time.monotonic() > deadline):
                self._events.put(("auto_clear", ""))
                self._turn_active.clear()
                self._turn_started_at = None
                continue

            # Announce that we are listening before each attempt, so the
            # activity callback can track the listen → think → speak cycle.
            self._activity("listening")
            try:
                text = self.voice.listen_once()
            except VoiceSelfSpeech:
                # The capture was this robot's own playback. Not a fault and not
                # a turn: the orchestrator counted it and said so at info level,
                # so the status keeps showing the last real error instead.
                self.last_error = ""
                continue
            except (VoiceTimeout, VoiceRecognitionError) as exc:
                # Nobody said anything this cycle - keep listening. Record the
                # error so a persistently failing microphone is visible.
                self.last_error = f"{type(exc).__name__}: {exc}"
                self._stop.wait(self.retry_delay_s)
                continue
            except Exception as exc:  # noqa: BLE001
                self.last_error = f"{type(exc).__name__}: {exc}"
                logger.warning("voice listen failed: %s", self.last_error)
                self._stop.wait(self.retry_delay_s)
                continue

            if not text:
                self._stop.wait(self.retry_delay_s)
                continue

            # Heard something. Interrupt any ongoing speech immediately: the
            # sequence number is what the speaker's poll compares against.
            self.turns += 1
            self.heard.append(text)
            self.last_error = ""
            logger.info("voice heard: %s", text)
            self._transcript("heard", text)

            with self._seq_lock:
                self._heard_seq += 1
            # A newer question ends the previous answer: its sentences still
            # waiting in the queue must not be spoken over the new turn.
            self._discard_stale_replies()
            self._cancel.clear()

            self._requests.put(text)
            self._activity("thinking")
            self._turn_active.set()
            self._turn_started_at = time.monotonic()
            self._stop.wait(0.01)  # brief yield without perceptible delay

    # -- reply/speak ------------------------------------------------------- #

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
        self._events.put(("final", str(text)))

    def announce(self, text: str) -> None:
        """Speak a sentence nobody asked for, such as a face greeting."""
        if not text:
            return
        self._announcements.put(str(text))
        self._pump_announcements()

    def _pump_announcements(self) -> int:
        """Say whatever is queued, unless a live turn owns the speaker."""
        if self._stop.is_set() or self._turn_active.is_set():
            return 0
        spoken = 0
        while True:
            try:
                text = self._announcements.get_nowait()
            except queue.Empty:
                return spoken
            self._activity("speaking")
            self._speak_now(text)
            self._transcript("spoken", text)
            spoken += 1
        return spoken

    def ignore(self, reason: str = "") -> None:
        """End the current turn without an answer."""
        self._events.put(("ignore", str(reason or "")))

    def reply_fragment(self, text: str) -> None:
        """Hand one streamed sentence to the voice thread to be spoken now."""
        if text:
            self._events.put(("frag", str(text)))

    def cancel_speaking(self) -> None:
        """Stop speaking the answer in progress."""
        self._cancel.set()
        stop = getattr(self.voice, "stop_speaking", None)
        if callable(stop):
            try:
                stop()
            except Exception:  # noqa: BLE001
                logger.debug("stop_speaking failed", exc_info=True)

    def supersede_turn(self) -> None:
        """A newer utterance replaces the answer still being prepared or said.

        The routing loop calls this after telling the agent worker to abandon
        its turn. It kills the current playback, drops the old answer's
        sentences still queued, and reopens speech for the turn that replaces
        it, so the operator hears only the newest answer.
        """
        self.cancel_speaking()
        self._discard_stale_replies()
        with self._seq_lock:
            self._speech_gen += 1
        self._cancel.clear()

    # -- speaking ---------------------------------------------------------- #

    def _speak_now(self, text: str) -> None:
        """Speak one answer, sentence by sentence, leaving a listening gap.

        The gaps are not decoration. The microphone shares the room with the
        speaker and nothing cancels the echo, so the only moment a person can be
        told apart from the robot's own voice is the silence between sentences.
        A reply handed over as one long clip gives them none; splitting it gives
        them one every few seconds, and an utterance heard in a gap stops the
        remaining sentences here.
        """
        pieces = [p.strip() for p in _SENTENCE_END.split(str(text).strip()) if p.strip()]
        if not pieces:
            return
        # The baseline is the count of utterances heard when this answer starts
        # speaking. Only something heard after this point is an interruption.
        with self._seq_lock:
            baseline = self._heard_seq
        for index, piece in enumerate(pieces):
            if index and self.reply_gap_s > 0.0:
                if self._stop.wait(self.reply_gap_s):
                    return
            if self._cancel.is_set() or self._check_interrupt(baseline):
                return
            try:
                with self._tts_lock:
                    self.voice.speak(
                        piece,
                        check_interrupt=lambda: self._check_interrupt(baseline),
                    )
            except Exception as exc:  # noqa: BLE001
                self.last_error = f"speak failed: {type(exc).__name__}: {exc}"
                logger.warning(self.last_error)
                return

    def _check_interrupt(self, baseline: int | None = None) -> bool:
        """Called by the speaker during playback to check for interruption.

        True only for an utterance heard after `baseline` - the count taken when
        this answer began speaking - or for a stopping service. Anything older
        has already been answered or is the very request being spoken, and must
        not silence it.
        """
        if self._stop.is_set():
            return True
        with self._seq_lock:
            heard = self._heard_seq
        return baseline is not None and heard > baseline

    def _collect_reply(self, heard_at: float
                       ) -> tuple[list[str], str, float | None]:
        """Wait for the answer, speaking streamed sentences as they land.

        If the operator interrupts during speech, we stop speaking and let the
        new utterance be handled on the next cycle.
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
                kind, text = self._events.get(
                    timeout=min(0.5, deadline - now))
            except queue.Empty:
                continue
            if kind == "final":
                reply = text
                while True:
                    try:
                        k2, t2 = self._events.get_nowait()
                    except queue.Empty:
                        break
                    if k2 == "frag" and not self._cancel.is_set():
                        self._speak_now(t2)
                        fragments.append(t2)
                break
            if kind == "ignore":
                self._ignore_reason = text or "dropped"
                break
            if self._cancel.is_set():
                continue
            self._activity("speaking")
            speak_at = time.monotonic()
            self._speak_now(text)
            fragments.append(text)
            if first_audio_s is None:
                tts_s = float(
                    (getattr(self.voice, "last_speak", None) or {}).get(
                        "tts_s") or 0.0)
                first_audio_s = round(speak_at - heard_at + tts_s, 3)
        return fragments, reply, first_audio_s

    def expect_slow_reply(self, seconds: float) -> None:
        """Tell the listener the next answer may legitimately take this long."""
        self._slow_until = time.monotonic() + max(0.0, float(seconds))

    def _discard_stale_replies(self) -> None:
        """Drop answers for a turn that already gave up."""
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
        except Exception:  # noqa: BLE001
            logger.debug("voice activity callback failed", exc_info=True)

    def _transcript(self, kind: str, text: str) -> None:
        """Publish the words themselves."""
        if self.on_transcript is None:
            return
        try:
            self.on_transcript(kind, str(text or ""))
        except Exception:  # noqa: BLE001
            logger.debug("voice transcript callback failed", exc_info=True)

    def _publish_speech(self, payload: dict[str, Any] | None) -> None:
        """Relay the envelope the voice thread measured, or its clearing."""
        if self.on_speech is None:
            return
        try:
            self.on_speech(payload)
        except Exception:  # noqa: BLE001
            logger.debug("voice speech envelope hook failed", exc_info=True)

    def status(self) -> dict[str, Any]:
        return {
            "running": self.running,
            "turns": self.turns,
            "last_error": self.last_error,
            "pending": self._requests.qsize(),
            "simulated": bool(getattr(self.voice, "simulated", True)),
            "last_turn": dict(self.last_turn),
            "noise_dropped": int(getattr(self.voice, "noise_dropped", 0) or 0),
            "last_noise": str(getattr(self.voice, "last_noise", "") or ""),
            # Own playback that came back through the microphone. A separate
            # counter from `noise_dropped`: one is "not words", the other is
            # "these were our words", and a bench needs to tell them apart.
            "echo_dropped": int(getattr(self.voice, "echo_dropped", 0) or 0),
            "last_echo": str(getattr(self.voice, "last_echo", "") or ""),
            # Captures refused acoustically before recognition: the room crossed
            # the energy gate but nothing in the audio had a voice's period.
            "shape_dropped": int(getattr(self.voice, "shape_dropped", 0) or 0),
            "last_gate": dict(getattr(self.voice, "last_gate", None) or {}),
            "silence_rms": float(getattr(self.voice, "silence_rms", 0.0) or 0.0),
            "noise_floor": dict(getattr(self.voice, "noise_floor", None) or {}),
            "quiet_streak": int(getattr(self.voice, "quiet_streak", 0) or 0),
        }
