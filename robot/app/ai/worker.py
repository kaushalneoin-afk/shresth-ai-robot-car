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
        memory_floor_mb: int = 450,
        max_pending: int = 2,
        meminfo_path: str = _MEMINFO,
    ) -> None:
        self.agent = agent
        self.on_reply = on_reply
        self.memory_floor_mb = int(memory_floor_mb)
        self.max_pending = int(max_pending)
        self.meminfo_path = meminfo_path
        self._questions: queue.Queue[str] = queue.Queue()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.busy = False
        self.turns = 0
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
        self._questions.put((text, on_sentence))
        return True

    def pending(self) -> int:
        return self._questions.qsize()

    # -- worker thread ---------------------------------------------------- #

    def _warm_up(self) -> None:
        """Load the model on this thread while the robot is still booting.

        The request itself belongs to `AIAgent.warm_up`; the memory floor belongs
        to this thread, because loading a model straight over the floor is how
        the out-of-memory killer ends up choosing the process that owns the
        serial link.
        """
        warm = getattr(self.agent, "warm_up", None)
        if not callable(warm):
            return
        free = available_memory_mb(self.meminfo_path)
        if free is None:
            logger.warning("model warm-up skipped: MemAvailable unreadable")
            return
        if free < self.memory_floor_mb:
            logger.warning("model warm-up skipped: %d MB available, floor %d MB",
                           free, self.memory_floor_mb)
            return
        self.busy = True
        try:
            loaded = bool(warm())
        except Exception as exc:  # noqa: BLE001 - a model fault is not a robot fault
            logger.warning("model warm-up failed: %s: %s", type(exc).__name__, exc)
            return
        finally:
            self.busy = False
        logger.info("model warm-up %s", "loaded" if loaded else "declined")

    def _loop(self) -> None:
        self._warm_up()
        while not self._stop.is_set():
            try:
                text, on_sentence = self._questions.get(timeout=0.5)
            except queue.Empty:
                continue
            self.busy = True
            started = time.monotonic()
            try:
                if on_sentence is None:
                    reply = self.agent.ask(text)
                else:
                    reply = self.agent.ask(text, on_sentence=on_sentence)
            except Exception as exc:  # noqa: BLE001 - a model fault is not a robot fault
                self.errors += 1
                self.last_error = f"{type(exc).__name__}: {exc}"
                logger.warning("agent turn failed: %s", self.last_error)
                self.busy = False
                continue
            finally:
                self.busy = False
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
            "refused": self.refused,
            "errors": self.errors,
            "last_error": self.last_error,
            "last_refusal": self.last_refusal,
            "last_latency_s": round(self.last_latency_s, 2),
            "memory_floor_mb": self.memory_floor_mb,
        }


__all__ = ["AgentWorker", "available_memory_mb"]
