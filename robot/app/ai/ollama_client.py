"""Ollama (local LLM) text client for PieBot.

Pure stdlib HTTP. The client returns TEXT ONLY. This module never computes or
passes motor values: any velocity an LLM mentions must be re-parsed by the
deterministic rule layer (app/ai/intent.py) and flow through the safety gate.

The robot never calls a cloud model by default; the default `base_url` is the
local `http://localhost:11434`.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from collections.abc import Iterator
from typing import Any


class OllamaClientError(RuntimeError):
    pass


class OllamaClient:
    def __init__(self, base_url: str = "http://localhost:11434", timeout_s: float = 30.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout_s = timeout_s

    # -- low level ---------------------------------------------------------- #

    def _request(
        self,
        path: str,
        payload: dict[str, Any] | None = None,
        timeout_s: float | None = None,
    ) -> dict:
        url = f"{self.base_url}{path}"
        data = json.dumps(payload).encode("utf-8") if payload else None
        req = urllib.request.Request(url, data=data, method="POST" if payload else "GET")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        # A vision completion on a Pi 4 can take minutes while a ping must not,
        # so callers with a known-long job override the client default.
        deadline = self.timeout_s if timeout_s is None else float(timeout_s)
        try:
            with urllib.request.urlopen(req, timeout=deadline) as resp:
                body = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            # The status line alone is useless for diagnosis: on 2026-10-13 the
            # Pi answered every vision request with a bare "HTTP Error 500" while
            # the body said the model could not be fitted into system memory.
            detail = ""
            try:
                detail = exc.read().decode("utf-8", errors="replace").strip()
            except Exception:  # noqa: BLE001 - the status is still the fact
                detail = ""
            if len(detail) > 300:
                detail = detail[:300] + "..."
            raise OllamaClientError(
                f"ollama request to {path} failed: HTTP {exc.code} "
                + (f"{detail}" if detail else exc.reason)) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise OllamaClientError(f"ollama request to {path} failed: {exc}") from exc
        except (json.JSONDecodeError, ValueError) as exc:
            raise OllamaClientError(f"ollama returned non-JSON from {path}") from exc
        return json.loads(body) if body else {}

    # -- public ------------------------------------------------------------- #

    def ping(self) -> str | None:
        try:
            data = self._request("/api/version")
            return str(data.get("version", "")) or None
        except OllamaClientError:
            return None

    def list_models(self) -> list[str]:
        data = self._request("/api/tags")
        return [m.get("name", "") for m in data.get("models", [])]

    def loaded_models(self) -> list[str]:
        """Which models Ollama is holding in RAM right now.

        Residency has to be decided against what is loaded, not what is
        installed: asking Ollama to release a model it never loaded makes it load
        that model first to answer, which on this board costs about 90 s.
        """
        try:
            data = self._request("/api/ps")
        except OllamaClientError:
            return []
        return [m.get("name", "") for m in data.get("models", [])]

    def generate(
        self,
        prompt: str,
        model: str = "",
        system: str | None = None,
        options: dict[str, Any] | None = None,
        images_b64: list[str] | None = None,
        timeout_s: float | None = None,
        keep_alive: str | None = None,
    ) -> str:
        payload: dict[str, Any] = {"model": model, "prompt": prompt, "stream": False}
        if system:
            payload["system"] = system
        if options:
            payload["options"] = options
        if images_b64:
            payload["images"] = images_b64
        if keep_alive:
            payload["keep_alive"] = keep_alive
        data = self._request("/api/generate", payload, timeout_s=timeout_s)
        return data.get("response", "")

    def generate_stream(
        self,
        prompt: str,
        model: str = "",
        system: str | None = None,
        options: dict[str, Any] | None = None,
        timeout_s: float | None = None,
        keep_alive: str | None = None,
    ) -> Iterator[str]:
        """Yield response text fragments as Ollama produces them.

        Same payload as `generate` with `stream` flipped on, so the answer
        arrives as NDJSON and the caller can start speaking the first sentence
        while the rest is still decoding. Each socket read honours the deadline,
        so a stalled generation raises `OllamaClientError` exactly like the
        non-streaming path. Fragments are not sentences: splitting into
        speakable phrases is the caller's job.
        """
        payload: dict[str, Any] = {"model": model, "prompt": prompt, "stream": True}
        if system:
            payload["system"] = system
        if options:
            payload["options"] = options
        if keep_alive:
            payload["keep_alive"] = keep_alive
        url = f"{self.base_url}/api/generate"
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(url, data=data, method="POST")
        req.add_header("Content-Type", "application/json")
        deadline = self.timeout_s if timeout_s is None else float(timeout_s)
        try:
            with urllib.request.urlopen(req, timeout=deadline) as resp:
                for line in resp:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        chunk = json.loads(line)
                    except (json.JSONDecodeError, ValueError) as exc:
                        raise OllamaClientError(
                            "ollama streamed non-JSON from /api/generate") from exc
                    if chunk.get("error"):
                        raise OllamaClientError(
                            f"ollama streaming error: {chunk['error']}")
                    fragment = chunk.get("response", "")
                    if fragment:
                        yield fragment
                    if chunk.get("done"):
                        return
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8", errors="replace").strip()[:300]
            except Exception:  # noqa: BLE001
                pass
            raise OllamaClientError(
                f"ollama stream request failed: HTTP {exc.code} {detail}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise OllamaClientError(f"ollama stream request failed: {exc}") from exc

    def list_installed_models(self) -> list[str]:
        return self.list_models()

    def has_model(self, model: str) -> bool:
        """True when `model` (or its `:latest` alias) is already pulled.

        Used by the agent to distinguish "Ollama is down" from "Ollama is up but
        the model was never pulled" - the two need different operator messages.
        """
        wanted = model.split(":", 1)[0]
        for name in self.list_models():
            if name == model or name.split(":", 1)[0] == wanted:
                return True
        return False

    def generate_json(
        self,
        prompt: str,
        model: str = "",
        system: str | None = None,
        images_b64: list[str] | None = None,
        options: dict[str, Any] | None = None,
        timeout_s: float | None = None,
        keep_alive: str | None = None,
    ) -> dict[str, Any] | None:
        """Ask for a JSON object and parse it.

        Ollama's `format: "json"` constrains decoding to valid JSON, which stops
        the model wrapping its answer in prose or a fenced block. Returns None
        when the reply is not valid JSON so the caller can fall back rather than
        crashing on a malformed completion.

        `images_b64` feeds a vision-language model (qwen2.5vl) a single frame.
        """
        payload: dict[str, Any] = {
            "model": model,
            "prompt": prompt,
            "stream": False,
            "format": "json",
        }
        if system:
            payload["system"] = system
        if options:
            payload["options"] = options
        if images_b64:
            payload["images"] = images_b64
        if keep_alive:
            payload["keep_alive"] = keep_alive
        data = self._request("/api/generate", payload, timeout_s=timeout_s)
        raw = data.get("response", "")
        if not raw:
            return None
        try:
            return json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            # Some builds ignore `format` and answer with a fenced block.
            text = raw.strip()
            if text.startswith("```"):
                text = text.strip("`")
                if text.lower().startswith("json"):
                    text = text[4:]
            try:
                return json.loads(text.strip())
            except (json.JSONDecodeError, TypeError):
                return None


def ollama_available(url: str = "http://localhost:11434", timeout_s: float = 5.0) -> bool:
    return OllamaClient(url, timeout_s).ping() is not None


__all__ = ["OllamaClient", "OllamaClientError", "ollama_available"]
