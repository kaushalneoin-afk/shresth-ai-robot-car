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
from typing import Any


class OllamaClientError(RuntimeError):
    pass


class OllamaClient:
    def __init__(self, base_url: str = "http://localhost:11434", timeout_s: float = 30.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout_s = timeout_s

    # -- low level ---------------------------------------------------------- #

    def _request(self, path: str, payload: dict[str, Any] | None = None) -> dict:
        url = f"{self.base_url}{path}"
        data = json.dumps(payload).encode("utf-8") if payload else None
        req = urllib.request.Request(url, data=data, method="POST" if payload else "GET")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                body = resp.read().decode("utf-8", errors="replace")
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

    def generate(
        self,
        prompt: str,
        model: str = "",
        system: str | None = None,
        options: dict[str, Any] | None = None,
    ) -> str:
        payload: dict[str, Any] = {"model": model, "prompt": prompt, "stream": False}
        if system:
            payload["system"] = system
        if options:
            payload["options"] = options
        data = self._request("/api/generate", payload)
        return data.get("response", "")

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
        data = self._request("/api/generate", payload)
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
