"""What the Ollama client reports when the server answers badly.

A model that cannot load and a model that was never pulled need different
operator actions, and the robot can only tell them apart if the client keeps
the server's own words. On 2026-10-13 every vision request on the Pi came back
as a bare "HTTP Error 500"; the reason ("was unable to fit model into system
memory") was only in the response body, which the client threw away.
"""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.request

import pytest

from app.ai.ollama_client import OllamaClient, OllamaClientError


def _http_error(code: int, body: str, reason: str = "Internal Server Error"):
    return urllib.error.HTTPError(
        "http://localhost:11434/api/generate", code, reason,
        hdrs=None,  # type: ignore[arg-type]
        fp=io.BytesIO(body.encode("utf-8")))


class TestErrorSurfacing:
    def test_a_server_error_keeps_the_reason_from_the_body(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        body = json.dumps({"error": "was unable to fit model into system memory"})

        def fake_urlopen(req, timeout=None):
            raise _http_error(500, body)

        monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
        client = OllamaClient("http://localhost:11434", timeout_s=5.0)
        with pytest.raises(OllamaClientError) as caught:
            client.generate("hi", model="m")
        message = str(caught.value)
        assert "HTTP 500" in message
        assert "unable to fit model into system memory" in message

    def test_a_long_body_is_truncated_not_dumped(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def fake_urlopen(req, timeout=None):
            raise _http_error(500, "x" * 5000)

        monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
        client = OllamaClient("http://localhost:11434", timeout_s=5.0)
        with pytest.raises(OllamaClientError) as caught:
            client.generate("hi", model="m")
        assert len(str(caught.value)) < 450

    def test_a_body_that_cannot_be_read_still_reports_the_status(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        error = _http_error(500, "{}")

        def no_body():
            raise OSError("connection closed")

        monkeypatch.setattr(error, "read", no_body)
        monkeypatch.setattr(urllib.request, "urlopen",
                            lambda req, timeout=None: (_ for _ in ()).throw(error))
        client = OllamaClient("http://localhost:11434", timeout_s=5.0)
        with pytest.raises(OllamaClientError, match="HTTP 500"):
            client.generate("hi", model="m")

    def test_a_plain_connection_failure_is_unchanged(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def fake_urlopen(req, timeout=None):
            raise urllib.error.URLError("connection refused")

        monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
        client = OllamaClient("http://localhost:11434", timeout_s=5.0)
        with pytest.raises(OllamaClientError, match="connection refused"):
            client.generate("hi", model="m")


class TestResidency:
    """`keep_alive` is the request-side half of the memory plan.

    The board has 3.8 GB and a resident model costs about 1.3 GB of it, so which
    model stays loaded is decided per request - the server default would keep
    both.
    """

    def _capture(self, monkeypatch: pytest.MonkeyPatch,
                 body: str = '{"response": "ok"}') -> dict:
        seen: dict = {}

        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self) -> bytes:
                return body.encode("utf-8")

        def fake_urlopen(req, timeout=None):
            seen["payload"] = json.loads(req.data.decode("utf-8"))
            return Resp()

        monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
        return seen

    def test_keep_alive_reaches_the_generate_payload(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen = self._capture(monkeypatch)
        OllamaClient("http://localhost:11434", timeout_s=5.0).generate(
            "hi", model="m", keep_alive="10s")
        assert seen["payload"]["keep_alive"] == "10s"

    def test_keep_alive_reaches_the_json_payload(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen = self._capture(monkeypatch, '{"response": "{\\"answer\\": \\"a hand\\"}"}')
        reply = OllamaClient("http://localhost:11434", timeout_s=5.0).generate_json(
            "hi", model="m", keep_alive="10s")
        assert seen["payload"]["keep_alive"] == "10s"
        assert reply == {"answer": "a hand"}

    def test_an_unset_keep_alive_is_left_to_the_server(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen = self._capture(monkeypatch)
        OllamaClient("http://localhost:11434", timeout_s=5.0).generate("hi", model="m")
        assert "keep_alive" not in seen["payload"]


class TestGenerateStream:
    """The streaming half of the latency plan, line by line.

    Ollama answers a `stream: true` request as NDJSON - one JSON object per
    line, the last one carrying `done: true`. The agent speaks each sentence as
    these lines land, so a chunk that errors or a line that is not JSON has to
    surface as `OllamaClientError` rather than silently truncating the answer.
    """

    def _fake(self, monkeypatch: pytest.MonkeyPatch, lines: list[str]) -> dict:
        seen: dict = {}

        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def __iter__(self):
                return iter(lines)

        def fake_urlopen(req, timeout=None):
            seen["payload"] = json.loads(req.data.decode("utf-8"))
            return Resp()

        monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
        return seen

    def test_fragments_arrive_in_order_until_done(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen = self._fake(monkeypatch, [
            json.dumps({"response": "I am ", "done": False}),
            json.dumps({"response": "SHRESTH.", "done": False}),
            json.dumps({"response": "", "done": True}),
            json.dumps({"response": "ignored after done", "done": False}),
        ])
        client = OllamaClient("http://localhost:11434", timeout_s=5.0)
        assert list(client.generate_stream("hi", model="m")) == ["I am ", "SHRESTH."]
        assert seen["payload"]["stream"] is True

    def test_streaming_payload_carries_system_options_and_keep_alive(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen = self._fake(monkeypatch, [json.dumps({"response": "x", "done": True})])
        client = OllamaClient("http://localhost:11434", timeout_s=5.0)
        list(client.generate_stream("hi", model="m", system="be brief",
                                    options={"temperature": 0.0},
                                    keep_alive="60m"))
        assert seen["payload"]["system"] == "be brief"
        assert seen["payload"]["options"] == {"temperature": 0.0}
        assert seen["payload"]["keep_alive"] == "60m"

    def test_a_mid_stream_error_chunk_raises_with_the_server_reason(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._fake(monkeypatch, [
            json.dumps({"response": "half an", "done": False}),
            json.dumps({"error": "model was evicted"}),
        ])
        client = OllamaClient("http://localhost:11434", timeout_s=5.0)
        got = []
        with pytest.raises(OllamaClientError, match="model was evicted"):
            for fragment in client.generate_stream("hi", model="m"):
                got.append(fragment)
        # The caller needs the fragments it already spoke to stay valid; the
        # raise happens on the next line, not retroactively.
        assert got == ["half an"]

    def test_a_garbage_line_is_reported_not_skipped(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._fake(monkeypatch, ["not json at all"])
        client = OllamaClient("http://localhost:11434", timeout_s=5.0)
        with pytest.raises(OllamaClientError, match="non-JSON"):
            list(client.generate_stream("hi", model="m"))

    def test_an_http_failure_keeps_the_body_reason(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def fake_urlopen(req, timeout=None):
            raise _http_error(500, json.dumps(
                {"error": "was unable to fit model into system memory"}))

        monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
        client = OllamaClient("http://localhost:11434", timeout_s=5.0)
        with pytest.raises(OllamaClientError) as caught:
            list(client.generate_stream("hi", model="m"))
        assert "HTTP 500" in str(caught.value)
        assert "unable to fit model" in str(caught.value)

    def test_a_connection_failure_is_reported(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def fake_urlopen(req, timeout=None):
            raise urllib.error.URLError("connection refused")

        monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
        client = OllamaClient("http://localhost:11434", timeout_s=5.0)
        with pytest.raises(OllamaClientError, match="connection refused"):
            list(client.generate_stream("hi", model="m"))
