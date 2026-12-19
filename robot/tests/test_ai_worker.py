"""The advisory AI worker: memory guard, threading, and honest refusal.

`AgentWorker` exists because one local model turn on a Pi 4 costs tens of
seconds and about a gigabyte of RAM, and neither of those is allowed to occupy
the loop that owns the serial link or to push the machine into the out-of-memory
killer. These tests pin the guard and the thread, not the model.
"""
from __future__ import annotations

import time
from pathlib import Path

from app.ai.worker import AgentWorker, available_memory_mb


class _Reply:
    def __init__(self, text: str, degraded: bool = False, reason: str = "",
                 cancelled: bool = False) -> None:
        self.text = text
        self.degraded = degraded
        self.reason = reason
        self.cancelled = cancelled
        self.model = "test-model"


class _FakeAgent:
    """Stands in for AIAgent; `ask` is the only method the worker calls."""

    def __init__(self, reply: _Reply | None = None, delay_s: float = 0.0,
                 error: Exception | None = None) -> None:
        self.reply = reply or _Reply("answering")
        self.delay_s = delay_s
        self.error = error
        self.asked: list[str] = []

    def ask(self, text: str) -> _Reply:
        self.asked.append(text)
        if self.delay_s:
            time.sleep(self.delay_s)
        if self.error is not None:
            raise self.error
        return self.reply


class _StreamingAgent:
    """An agent that receives the per-sentence callback and fires it."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, object]] = []

    def ask(self, text: str, on_sentence=None, should_stop=None) -> _Reply:
        self.calls.append((text, on_sentence))
        if on_sentence is not None:
            on_sentence("first sentence.")
        return _Reply("first sentence.")

    def warm_up(self) -> bool:
        return True


class _InterruptibleAgent:
    """Stays inside the first turn until a newer question replaces it."""

    def __init__(self) -> None:
        self.asked: list[str] = []
        self.abandoned = False

    def ask(self, text: str, on_sentence=None, should_stop=None) -> _Reply:
        self.asked.append(text)
        if on_sentence is not None:
            on_sentence(f"heard {text}.")
        if len(self.asked) == 1:
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                if should_stop is not None and should_stop():
                    self.abandoned = True
                    return _Reply("", cancelled=True)
                time.sleep(0.01)
            return _Reply("too slow")
        return _Reply("second answer")


def _meminfo(tmp_path: Path, available_kb: int | None) -> str:
    path = tmp_path / "meminfo"
    lines = [
        "MemTotal:        3886080 kB",
        "MemFree:         1234567 kB",
    ]
    if available_kb is not None:
        lines.append(f"MemAvailable:    {available_kb} kB")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return str(path)


def _wait(predicate, timeout_s: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


class TestAvailableMemory:
    def test_reads_mem_available_in_mb(self, tmp_path: Path) -> None:
        assert available_memory_mb(_meminfo(tmp_path, 450_000)) == 439

    def test_missing_file_is_unknown_not_zero(self, tmp_path: Path) -> None:
        assert available_memory_mb(str(tmp_path / "nope")) is None

    def test_file_without_memavailable_is_unknown(self, tmp_path: Path) -> None:
        assert available_memory_mb(_meminfo(tmp_path, None)) is None


class TestAgentWorkerGuard:
    def test_refuses_before_start(self, tmp_path: Path) -> None:
        worker = AgentWorker(_FakeAgent(), lambda text, meta: None,
                             meminfo_path=_meminfo(tmp_path, 3_000_000))
        assert worker.request("hello") is False
        assert worker.running is False

    def test_refuses_when_memory_is_below_the_floor(self, tmp_path: Path) -> None:
        # 175 MB available is what loading qwen2.5vl:3b measured on the Pi 4B
        # while the robot service ran. That is the case this guard exists for.
        worker = AgentWorker(_FakeAgent(), lambda text, meta: None,
                             memory_floor_mb=450,
                             meminfo_path=_meminfo(tmp_path, 179_200)).start()
        try:
            assert worker.request("hello") is False
            assert "memory low" in worker.last_refusal
            assert worker.status()["refused"] == 1
        finally:
            worker.stop()

    def test_refuses_when_memory_is_unknown(self, tmp_path: Path) -> None:
        # Unknown is never a pass: the guard protects the serial owner.
        worker = AgentWorker(_FakeAgent(), lambda text, meta: None,
                             meminfo_path=_meminfo(tmp_path, None)).start()
        try:
            assert worker.request("hello") is False
            assert worker.last_refusal == "memory unknown"
        finally:
            worker.stop()

    def test_accepts_when_memory_clears_the_floor(self, tmp_path: Path) -> None:
        worker = AgentWorker(_FakeAgent(), lambda text, meta: None,
                             memory_floor_mb=450,
                             meminfo_path=_meminfo(tmp_path, 3_300_000)).start()
        try:
            assert worker.request("hello") is True
        finally:
            worker.stop()

    def test_stops_accepting_once_the_queue_is_full(self, tmp_path: Path) -> None:
        agent = _FakeAgent(delay_s=1.0)
        worker = AgentWorker(agent, lambda text, meta: None, max_pending=1,
                             meminfo_path=_meminfo(tmp_path, 3_300_000)).start()
        try:
            assert worker.request("first") is True
            assert _wait(lambda: worker.busy)
            assert worker.request("second") is True
            assert worker.request("third") is False
            assert worker.last_refusal == "agent queue full"
        finally:
            worker.stop()


class TestAgentWorkerThread:
    def test_answers_on_a_worker_thread(self, tmp_path: Path) -> None:
        spoken: list[tuple[str, dict]] = []
        agent = _FakeAgent(_Reply("the gate is holding"))
        worker = AgentWorker(agent, lambda text, meta: spoken.append((text, meta)),
                             meminfo_path=_meminfo(tmp_path, 3_300_000)).start()
        try:
            assert worker.request("status?") is True
            assert _wait(lambda: bool(spoken))
        finally:
            worker.stop()
        assert spoken[0][0] == "the gate is holding"
        assert spoken[0][1]["degraded"] is False
        assert spoken[0][1]["model"] == "test-model"
        assert worker.status()["turns"] == 1

    def test_a_degraded_answer_is_labelled_as_such(self, tmp_path: Path) -> None:
        spoken: list[tuple[str, dict]] = []
        agent = _FakeAgent(_Reply("AI unavailable", degraded=True,
                                  reason="ollama unreachable"))
        worker = AgentWorker(agent, lambda text, meta: spoken.append((text, meta)),
                             meminfo_path=_meminfo(tmp_path, 3_300_000)).start()
        try:
            worker.request("status?")
            assert _wait(lambda: bool(spoken))
        finally:
            worker.stop()
        # Truthfulness: the caller must be able to tell a model answer from the
        # deterministic fallback.
        assert spoken[0][1] == {"degraded": True, "reason": "ollama unreachable",
                                "model": "test-model", "latency_s": spoken[0][1]["latency_s"]}

    def test_a_model_fault_does_not_kill_the_worker(self, tmp_path: Path) -> None:
        spoken: list[tuple[str, dict]] = []
        agent = _FakeAgent(error=RuntimeError("model exploded"))
        worker = AgentWorker(agent, lambda text, meta: spoken.append((text, meta)),
                             meminfo_path=_meminfo(tmp_path, 3_300_000)).start()
        try:
            worker.request("boom?")
            assert _wait(lambda: worker.errors == 1)
            assert "model exploded" in worker.last_error
            # The fault still ends the turn with a callback (empty text), because
            # a heard question that produces no callback is silence to the
            # operator - measured live 2026-11-23 as unanswered questions.
            assert _wait(lambda: bool(spoken))
            assert spoken[0][0] == ""
            assert "model exploded" in spoken[0][1]["reason"]
            # The thread survives, so the next question still gets an answer.
            worker.agent = _FakeAgent(_Reply("still here"))
            assert worker.request("again?") is True
            assert _wait(lambda: len(spoken) > 1)
        finally:
            worker.stop()
        assert [text for text, _ in spoken][-1] == "still here"

    def test_stop_is_idempotent(self, tmp_path: Path) -> None:
        worker = AgentWorker(_FakeAgent(), lambda text, meta: None,
                             meminfo_path=_meminfo(tmp_path, 3_300_000)).start()
        worker.stop()
        worker.stop()
        assert worker.running is False

    def test_the_sentence_callback_reaches_the_agent(self, tmp_path: Path) -> None:
        # Streaming is the whole latency win, and it only exists if the worker
        # hands the callback across the thread boundary instead of dropping it.
        agent = _StreamingAgent()
        seen: list[str] = []
        worker = AgentWorker(agent, lambda text, meta: seen.append(text),
                             meminfo_path=_meminfo(tmp_path, 3_300_000)).start()
        try:
            fired: list[str] = []
            callback = fired.append
            assert worker.request("who are you?", on_sentence=callback) is True
            assert _wait(lambda: bool(seen))
        finally:
            worker.stop()
        assert fired == ["first sentence."]
        assert agent.calls[0][0] == "who are you?"
        # The worker passes a guarded wrapper, so a sentence produced after the
        # turn was replaced cannot reach the speaker; while the turn is live it
        # must forward the sentence to the caller's callback unchanged.
        assert callable(agent.calls[0][1])
        assert agent.calls[0][1] is not callback
        assert seen == ["first sentence."]

    def test_a_plain_request_passes_no_callback(self, tmp_path: Path) -> None:
        # The non-voice callers (web API) must keep hitting the old signature.
        agent = _StreamingAgent()
        worker = AgentWorker(agent, lambda text, meta: None,
                             meminfo_path=_meminfo(tmp_path, 3_300_000)).start()
        try:
            assert worker.request("status?") is True
            assert _wait(lambda: bool(agent.calls))
        finally:
            worker.stop()
        assert agent.calls[0][1] is None

    def test_a_new_question_supersedes_the_turn_in_flight(
        self, tmp_path: Path
    ) -> None:
        # The operator asked again while the model was still thinking. The old
        # turn must be abandoned where it stands and its answer never spoken;
        # only the newest question gets a voice.
        agent = _InterruptibleAgent()
        spoken: list[str] = []
        worker = AgentWorker(agent, lambda text, meta: spoken.append(text),
                             meminfo_path=_meminfo(tmp_path, 3_300_000)).start()
        try:
            assert worker.request("first question", on_sentence=spoken.append)
            assert _wait(lambda: "heard first question." in spoken)
            worker.interrupt()
            assert worker.request("second question", on_sentence=spoken.append)
            assert _wait(lambda: "second answer" in spoken)
        finally:
            worker.stop()
        assert agent.abandoned is True
        assert agent.asked == ["first question", "second question"]
        assert spoken[-1] == "second answer"
        assert "heard second question." in spoken
        assert worker.status()["cancelled"] == 1
        assert worker.turns == 1

    def test_interrupt_drops_questions_still_waiting(self, tmp_path: Path) -> None:
        # A question that has not started yet is not worth an answer the
        # operator has already moved past. It is dropped unseen, and the
        # question asked after the interrupt is the one that gets answered.
        agent = _FakeAgent(delay_s=0.5)
        worker = AgentWorker(agent, lambda text, meta: None,
                             meminfo_path=_meminfo(tmp_path, 3_300_000)).start()
        try:
            assert worker.request("first") is True
            assert _wait(lambda: worker.busy)
            assert worker.request("second") is True
            assert worker.interrupt() == 1
            assert worker.status()["pending"] == 0
            assert worker.request("third") is True
            assert _wait(lambda: "third" in agent.asked)
            assert _wait(lambda: worker.turns >= 1)
        finally:
            worker.stop()
        assert agent.asked == ["first", "third"]
        assert worker.status()["cancelled"] == 1
        assert worker.turns == 1


class TestRuntimeAgentWiring:
    """The agent is only ever consulted for what the planner already refused."""

    def test_no_worker_when_the_llm_is_disabled(self, tmp_path: Path) -> None:
        from types import SimpleNamespace

        from app.main import RobotRuntime

        runtime = SimpleNamespace(
            agent=object(), config=SimpleNamespace(llm=SimpleNamespace(enabled=False)),
            agent_worker=None,
        )
        assert RobotRuntime._init_agent_worker(runtime) is None
        assert runtime.agent_worker is None

    def test_request_agent_without_a_worker_still_answers(self) -> None:
        # The turn may not end in silence. With no worker the runtime says what
        # it can answer itself, and owns the turn so nothing downstream speaks
        # a second answer.
        from types import SimpleNamespace

        from app.main import RobotRuntime

        replies: list[str] = []
        runtime = SimpleNamespace(
            agent_worker=None,
            config=SimpleNamespace(llm=SimpleNamespace(enabled=True)),
            voice_service=SimpleNamespace(reply=replies.append),
        )
        assert RobotRuntime._request_agent(runtime, "anything") is True
        assert len(replies) == 1


class _WarmingAgent(_FakeAgent):
    """An agent that can be asked to load its model, like `AIAgent` can."""

    def __init__(self, *, raises: Exception | None = None,
                 loads_after: int = 1) -> None:
        super().__init__()
        self.warm_calls = 0
        self.raises = raises
        self.loads_after = loads_after

    def warm_up(self) -> bool:
        self.warm_calls += 1
        if self.raises is not None:
            raise self.raises
        return self.warm_calls >= self.loads_after


class TestModelWarmUp:
    """A cold model cannot answer inside the operator's wait.

    Measured on the board 2026-10-13: the same question cost 89.9 s cold and
    0.62 s warm, against a 75 s chat budget - so the first spoken question after
    a boot used to always degrade. The worker loads the model on its own thread
    at start-up, never on the loop that owns the serial link.
    """

    def test_the_model_is_loaded_before_any_question_arrives(
        self, tmp_path: Path
    ) -> None:
        agent = _WarmingAgent()
        worker = AgentWorker(agent, lambda text, meta: None,
                             meminfo_path=_meminfo(tmp_path, 2_000_000)).start()
        try:
            assert _wait(lambda: agent.warm_calls == 1)
        finally:
            worker.stop()
        assert agent.asked == []

    def test_no_model_is_loaded_under_the_memory_floor(
        self, tmp_path: Path
    ) -> None:
        agent = _WarmingAgent()
        replies: list[str] = []
        worker = AgentWorker(agent, lambda text, meta: replies.append(text),
                             memory_floor_mb=450,
                             meminfo_path=_meminfo(tmp_path, 100_000)).start()
        try:
            assert worker.request("who are you?") is False
            assert agent.warm_calls == 0
        finally:
            worker.stop()

    def test_a_failed_warm_up_does_not_stop_the_worker(
        self, tmp_path: Path
    ) -> None:
        agent = _WarmingAgent(raises=RuntimeError("ollama is down"))
        replies: list[str] = []
        worker = AgentWorker(agent, lambda text, meta: replies.append(text),
                             meminfo_path=_meminfo(tmp_path, 2_000_000)).start()
        try:
            assert worker.request("who are you?") is True
            assert _wait(lambda: bool(replies))
        finally:
            worker.stop()
        assert agent.asked == ["who are you?"]

    def test_a_cold_boot_is_retried_until_the_model_is_loaded(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        # Ollama loses this race on the board: on 2026-11-03, after a reboot, its
        # single warm-up answer was `timed out waiting for llama-server to start`
        # because the kiosk, the camera pipeline and the detector were starting on
        # the same two cores. The model itself was fine - a curl moments later
        # answered normally.
        monkeypatch.setattr("app.ai.worker.WARM_UP_RETRY_S", 0.05)
        agent = _WarmingAgent(loads_after=3)
        worker = AgentWorker(agent, lambda text, meta: None,
                             meminfo_path=_meminfo(tmp_path, 2_000_000)).start()
        try:
            assert _wait(lambda: agent.warm_calls >= 3)
            time.sleep(0.3)
            assert agent.warm_calls == 3
        finally:
            worker.stop()

    def test_a_pending_retry_never_holds_up_an_operator(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        # The retry waits between attempts on the idle ticks only. Sleeping
        # between attempts would make a question arrive up to one retry interval
        # late, which is the latency this whole class exists to remove.
        monkeypatch.setattr("app.ai.worker.WARM_UP_RETRY_S", 30.0)
        agent = _WarmingAgent(loads_after=10**6)
        replies: list[str] = []
        worker = AgentWorker(agent, lambda text, meta: replies.append(text),
                             meminfo_path=_meminfo(tmp_path, 2_000_000)).start()
        try:
            assert _wait(lambda: agent.warm_calls == 1)
            assert worker.request("what is llm?") is True
            assert _wait(lambda: bool(replies))
            assert agent.asked == ["what is llm?"]
            assert agent.warm_calls == 1
        finally:
            worker.stop()
