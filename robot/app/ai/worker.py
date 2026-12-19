"""Advisory AI turns run outside the robot's main loop.

A single local model turn on a Pi 4 costs tens of seconds and roughly a
gigabyte of RAM. The main loop owns the serial link to the ESP32 and has to
beat a heartbeat deadline, so it can never wait on either of those. This module
puts the agent behind its own thread and a memory floor: the loop hands over a
question, keeps ticking, and the answer comes back through a callback whenever
the model is done.

Nothing here touches hardware directly. `AIAgent` holds no motor, gate or link
reference (see `app.ai.bridge`), and this worker adds no capability to it - it
only decides *when* the agent is allowed to think.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from collections.abc import Callable
from typing import Any

logger = logging.getLogger("robot.ai.worker")

# /proc/meminfo is the same number `free` prints, in kB.
_MEMINFO = "/proc/meminfo"

# A boot-time model load races the rest of the robot, so it gets a bounded number of
# attempts rather than one. Six tries fifteen seconds apart span the minute this
# board takes to settle after a cold start, and each attempt costs one token of a
# throwaway prompt.
WARM_UP_ATTEMPTS = 6
WARM_UP_RETRY_S = 15.0


def available_memory_mb(path: str = _MEMINFO) -> int | None:
    """MemAvailable in MB, or None when it cannot be read.

    None is deliberately not a pass. Callers treat unknown memory as "do not
    load a model", because the whole point of the check is to avoid the
    out-of-memory killer taking the robot process down mid-run.
    """
    try:
        with open(path, encoding="utf-8") as handle:
            for line in handle:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) // 1024
    except OSError as exc:
        logger.debug("memory reading unavailable: %s", exc)
    return None


class AgentWorker:
    """Runs `agent.ask()` calls on one daemon thread, one turn at a time."""

    def __init__(
        self,
        agent: Any,
        on_reply: Callable[[str, dict[str, Any]], None],
        *,
        memory_floor_mb: int = 100,
        max_pending: int = 5,
        meminfo_path: str = _MEMINFO,
    ) -> None:
        self.agent = agent
        self.on_reply = on_reply
        self.memory_floor_mb = int(memory_floor_mb)
        self.max_pending = int(max_pending)
        self.meminfo_path = meminfo_path
        self._questions: queue.Queue[tuple[str, Callable[[str], None] | None,
                                           int]] = queue.Queue()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        # One counter decides which turn is live. `interrupt()` bumps it; the
        # turn that was already running sees the change and abandons itself,
        # and its callbacks are dropped instead of spoken.
        self._generation = 0
        self._emit_lock = threading.Lock()
        self.busy = False
        self.turns = 0
        self.cancelled = 0
        self.refused = 0
        self.errors = 0
        self.last_error = ""
        self.last_refusal = ""
        self.last_latency_s = 0.0
        self.last_answer = ""

    # -- lifecycle -------------------------------------------------------- #

    def start(self) -> AgentWorker:
        if self._thread is not None:
            return self
        self._thread = threading.Thread(target=self._loop, name="ai-worker",
                                        daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

    @property
    def running(self) -> bool:
        return self._thread is not None and not self._stop.is_set()

    # -- request side (robot main loop) ----------------------------------- #

    def request(self, text: str,
                on_sentence: Callable[[str], None] | None = None) -> bool:
        """Ask the agent. Returns False when it will not be answered.

        The caller keeps the deterministic reply in that case, so a refused
        request never leaves the operator with silence. `on_sentence` is passed
        to `agent.ask` and runs on this worker thread: it exists so the voice
        path can start speaking a streamed answer before the turn finishes.
        """
        if not self.running or not text:
            return False
        if self._questions.qsize() >= self.max_pending:
            self.last_refusal = "agent queue full"
            self.refused += 1
            return False
        free = available_memory_mb(self.meminfo_path)
        if free is None:
            self.last_refusal = "memory unknown"
            self.refused += 1
            logger.warning("agent request refused: MemAvailable unreadable")
            return False
        if free < self.memory_floor_mb:
            self.last_refusal = f"memory low ({free} MB free)"
            self.refused += 1
            logger.warning(
                "agent request refused: %d MB available, floor %d MB",
                free, self.memory_floor_mb,
            )
            return False
        with self._emit_lock:
            generation = self._generation
        self._questions.put((text, on_sentence, generation))
        return True

    def pending(self) -> int:
        return self._questions.qsize()

    def interrupt(self) -> int:
        """A newer question replaces the turn in flight and the ones waiting.

        Returns how many queued questions were dropped. The in-flight turn is
        not killed from here: it is asked to stop at its next sentence, and
        its callbacks are suppressed from the moment this returns, so the
        replacing question is the only one the operator hears.
        """
        with self._emit_lock:
            self._generation += 1
        dropped = 0
        while True:
            try:
                self._questions.get_nowait()
            except queue.Empty:
                break
            dropped += 1
        if dropped:
            logger.info("agent queue superseded: %d waiting question(s) dropped",
                        dropped)
        return dropped

    # -- worker thread ---------------------------------------------------- #

    def _warm_up(self) -> bool:
        """Load the model on this thread while the robot is still booting.

        The request itself belongs to `AIAgent.warm_up`; the memory floor belongs
        to this thread, because loading a model straight over the floor is how
        the out-of-memory killer ends up choosing the process that owns the
        serial link.

        True means the model is in RAM or no retry can help; False means the load
        should be attempted again.
        """
        warm = getattr(self.agent, "warm_up", None)
        if not callable(warm):
            return True
        free = available_memory_mb(self.meminfo_path)
        if free is None:
            logger.warning("model warm-up skipped: MemAvailable unreadable")
            return True
        if free < self.memory_floor_mb:
            logger.warning("model warm-up skipped: %d MB available, floor %d MB",
                           free, self.memory_floor_mb)
            return False
        self.busy = True
        try:
            loaded = bool(warm())
        except Exception as exc:  # noqa: BLE001 - a model fault is not a robot fault
            logger.warning("model warm-up failed: %s: %s", type(exc).__name__, exc)
            return False
        finally:
            self.busy = False
        logger.info("model warm-up %s", "loaded" if loaded else "declined")
        return loaded

    def _loop(self) -> None:
        # A boot-time model load races the rest of the robot, so a failed attempt is
        # retried on the idle ticks rather than once and never again. Measured on the
        # board 2026-11-03 after a reboot: Ollama answered the single warm-up request
        # with `Load failed: timed out waiting for llama-server to start`, because the
        # kiosk, the camera pipeline and the detector were starting on the same two
        # cores. With the model cold the next spoken question pays the load inside its
        # own timeout - 89.9 s measured against `chat_timeout_s` 75 s - so it degrades,
        # and every question after it degrades too. The retry lives on the empty-queue
        # branch on purpose: sleeping between attempts would hold up an operator who
        # asked in the meantime.
        loaded = self._warm_up()
        attempts = 1
        next_retry = time.monotonic() + WARM_UP_RETRY_S
        while not self._stop.is_set():
            try:
                text, on_sentence, gen = self._questions.get(timeout=0.5)
            except queue.Empty:
                if loaded or attempts >= WARM_UP_ATTEMPTS:
                    continue
                if time.monotonic() < next_retry:
                    continue
                attempts += 1
                logger.info("model still cold; warm-up attempt %d of %d",
                            attempts, WARM_UP_ATTEMPTS)
                loaded = self._warm_up()
                next_retry = time.monotonic() + WARM_UP_RETRY_S
                continue
            # The generation the question was enqueued under is its turn's
            # identity, so a question taken from the queue a moment before an
            # interrupt is superseded too, not only the ones still waiting. An
            # interrupt bumps the generation; everything below checks, and the
            # callbacks emit under the same lock, so nothing from a replaced
            # turn can reach the speaker after `interrupt()` returns.
            def superseded(gen: int = gen) -> bool:
                return self._generation != gen

            def guarded_sentence(sentence: str, gen: int = gen,
                                 emit=on_sentence) -> None:
                with self._emit_lock:
                    if self._generation == gen:
                        emit(sentence)

            self.busy = True
            started = time.monotonic()
            try:
                if on_sentence is None:
                    reply = self.agent.ask(text)
                else:
                    reply = self.agent.ask(
                        text, on_sentence=guarded_sentence, should_stop=superseded)
            except Exception as exc:  # noqa: BLE001 - a model fault is not a robot fault
                self.errors += 1
                self.last_error = f"{type(exc).__name__}: {exc}"
                logger.warning("agent turn failed: %s", self.last_error)
                self.busy = False
                if superseded():
                    # The failure belongs to a question the operator has already
                    # replaced; answering it would talk over the new turn.
                    self.cancelled += 1
                    logger.info("agent turn superseded while failing")
                    continue
                # Answer anyway. Returning here without a reply left the voice
                # turn waiting on a callback that never came, and the operator
                # heard nothing - measured live 2026-11-23 as questions going
                # unanswered. Empty text tells the runtime to speak its own
                # repeat request instead of a model answer.
                try:
                    self.on_reply("", {"degraded": True,
                                       "reason": self.last_error, "model": ""})
                except Exception:  # noqa: BLE001
                    logger.exception("agent failure callback failed")
                continue
            finally:
                self.busy = False
            if superseded() or bool(getattr(reply, "cancelled", False)):
                self.cancelled += 1
                logger.info("agent turn superseded; answer discarded")
                continue
            self.turns += 1
            self.last_latency_s = time.monotonic() - started
            self.last_error = ""
            meta = {
                "degraded": bool(getattr(reply, "degraded", False)),
                "reason": str(getattr(reply, "reason", "") or ""),
                "model": str(getattr(reply, "model", "") or ""),
                "latency_s": round(self.last_latency_s, 2),
            }
            answer = str(getattr(reply, "text", "") or "")
            self.last_answer = answer
            logger.info(
                "agent answered %s in %.1fs (degraded=%s)",
                meta["model"] or "?", self.last_latency_s, meta["degraded"],
            )
            with self._emit_lock:
                if self._generation != gen:
                    self.cancelled += 1
                    logger.info("agent turn superseded just before speaking")
                    continue
                try:
                    self.on_reply(answer, meta)
                except Exception:  # noqa: BLE001 - the speaker is not worth losing the loop
                    logger.exception("agent reply callback failed")

    def status(self) -> dict[str, Any]:
        return {
            "running": self.running,
            "busy": self.busy,
            "pending": self._questions.qsize(),
            "turns": self.turns,
            "cancelled": self.cancelled,
            "refused": self.refused,
            "errors": self.errors,
            "last_error": self.last_error,
            "last_refusal": self.last_refusal,
            "last_latency_s": round(self.last_latency_s, 2),
            "memory_floor_mb": self.memory_floor_mb,
        }


__all__ = ["AgentWorker", "available_memory_mb"]
