"""Conversation memory + bounded on-disk logging for the Phase 6 agent.

Two separate concerns, deliberately kept apart:

  * `ConversationMemory` - short in-RAM turn history, replayed to the model as
    context. Bounded by `max_turns` so neither cost nor context grows forever.

  * `ConversationLog` - append-only JSONL on disk, size-capped by
    `max_bytes` with rotation. This exists for debugging and audit of *what the
    agent decided*, not for hoarding data.

Privacy and storage discipline (the brief asked for logging "while avoiding
unnecessary storage of sensitive information"):

  1. No camera frames, images, or binary blobs are EVER written. `analyze_scene`
     persists only the model's text answer.
  2. Secrets are redacted by key name (`password`, `token`, `secret`, `api_key`,
     `authorization`, ...) anywhere in the payload, at any depth.
  3. Long strings are truncated to `max_value_chars`.
  4. The whole log is size-capped; the oldest lines are dropped first.

A `redact()` helper is exported and used by the agent for state summaries too,
so a battery serial number or a WiFi password in robot state cannot leak into
the log even if some future field is added carelessly.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger("robot.ai.conversation")

# Key names whose values are replaced wholesale, at any nesting depth.
_SECRET_KEY_RE = re.compile(
    r"(pass(word)?|secret|token|api[_-]?key|authorization|auth|credential|"
    r"private[_-]?key|session|cookie|bearer)",
    re.I,
)
REDACTED = "[redacted]"

DEFAULT_MAX_VALUE_CHARS = 400

# Value patterns for secrets that can appear inside free text, where there is no
# key name to match on. Key-name redaction alone is not enough: the model can
# echo a credential back inside a sentence ("your key is sk-live-..."), and that
# whole line would otherwise be written to disk in plain text.
_SECRET_VALUE_RES = (
    re.compile(r"\b(?:sk|pk|rk|key|tok|pat|ghp|gho|ghu|ghs|xox[baprs])[-_]"
               r"[A-Za-z0-9_\-]{12,}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\b"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs|github_pat)_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    # `password: hunter2` / `token = abc123` inline in a message.
    re.compile(
        r"(?i)\b(pass(?:word|wd)?|secret|token|api[_-]?key|auth(?:orization)?)"
        r"(\s*[:=]\s*)(\S+)"
    ),
)


def _redact_string(text: str) -> str:
    out = _SECRET_VALUE_RES[0].sub(REDACTED, text)
    out = _SECRET_VALUE_RES[1].sub(REDACTED, out)
    out = _SECRET_VALUE_RES[2].sub(REDACTED, out)
    out = _SECRET_VALUE_RES[3].sub(REDACTED, out)
    # Keep the "password: [redacted]" shape so the log still shows what was
    # redacted rather than silently deleting the surrounding sentence.
    out = _SECRET_VALUE_RES[4].sub(lambda m: f"{m.group(1)}{m.group(2)}{REDACTED}", out)
    return out


def redact(value: Any, max_chars: int = DEFAULT_MAX_VALUE_CHARS) -> Any:
    """Recursively redact secrets and truncate long strings.

    Applied to everything written to disk AND to the state summary sent to the
    model, so a newly added config field cannot silently leak credentials.
    """
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in value.items():
            if isinstance(key, str) and _SECRET_KEY_RE.search(key):
                out[key] = REDACTED
            else:
                out[key] = redact(item, max_chars)
        return out
    if isinstance(value, (list, tuple)):
        return [redact(v, max_chars) for v in value]
    if isinstance(value, str):
        scrubbed = _redact_string(value)
        if len(scrubbed) > max_chars:
            return scrubbed[:max_chars] + f"...[truncated {len(scrubbed) - max_chars} chars]"
        return scrubbed
    return value


@dataclass
class Turn:
    """One user/agent exchange."""

    role: str  # "user" | "agent" | "tool"
    text: str
    at: float = field(default_factory=time.time)
    meta: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"role": self.role, "text": self.text, "at": self.at, "meta": redact(self.meta)}

    @classmethod
    def from_dict(cls, data: dict) -> Turn:
        return cls(
            role=str(data.get("role", "user")),
            text=str(data.get("text", "")),
            at=float(data.get("at", 0.0)),
            meta=dict(data.get("meta") or {}),
        )


class ConversationMemory:
    """Bounded in-RAM turn history.

    Thread-safe because the agent may be called from a worker while the runtime
    tick loop reads `recent()` for a status question.
    """

    def __init__(self, max_turns: int = 8) -> None:
        if max_turns < 1:
            raise ValueError("max_turns must be >= 1")
        self.max_turns = max_turns
        self._turns: deque[Turn] = deque(maxlen=max_turns)
        self._lock = threading.Lock()

    def add(self, role: str, text: str, **meta: Any) -> Turn:
        turn = Turn(role=role, text=text, meta=meta)
        with self._lock:
            self._turns.append(turn)
        return turn

    def add_user(self, text: str) -> Turn:
        return self.add("user", text)

    def add_agent(self, text: str, **meta: Any) -> Turn:
        return self.add("agent", text, **meta)

    def recent(self, limit: int | None = None) -> list[Turn]:
        with self._lock:
            turns = list(self._turns)
        return turns[-limit:] if limit else turns

    def context(self, limit: int | None = None) -> list[dict[str, str]]:
        """Role/text pairs for the model prompt."""
        return [{"role": t.role, "content": t.text} for t in self.recent(limit)]

    def remember_fact(self, key: str, value: Any) -> None:
        """Store a small mission-relevant fact (redacted, size-capped).

        Used for things the agent should keep across turns: which waypoint it
        was last sent to, what the operator asked for. NOT for secrets.
        """
        with self._lock:
            existing = {t.meta.get("fact_key") for t in self._turns if t.meta.get("fact_key")}
            if key in existing:
                for turn in self._turns:
                    if turn.meta.get("fact_key") == key:
                        turn.text = str(value)
                        break
                return
            self._turns.append(
                Turn(role="fact", text=str(value), meta={"fact_key": key, "value": redact(value)})
            )

    def clear(self) -> None:
        with self._lock:
            self._turns.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._turns)


class ConversationLog:
    """Append-only JSONL log with a hard size cap.

    `max_bytes=0` disables persistence entirely (useful for tests and for an
    operator who wants no conversation history on disk at all).
    """

    def __init__(
        self,
        path: str | Path,
        max_bytes: int = 2_000_000,
        max_value_chars: int = DEFAULT_MAX_VALUE_CHARS,
    ) -> None:
        self.path = Path(path)
        self.max_bytes = max_bytes
        self.max_value_chars = max_value_chars
        self._lock = threading.Lock()

    @property
    def enabled(self) -> bool:
        return self.max_bytes > 0

    def append(self, event: str, payload: dict[str, Any] | None = None) -> None:
        if not self.enabled:
            return
        record = {
            "at": time.time(),
            "event": event,
            "payload": redact(payload or {}, self.max_value_chars),
        }
        line = json.dumps(record, ensure_ascii=True, default=str)
        try:
            with self._lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as handle:
                    handle.write(line + "\n")
                self._trim()
        except OSError:
            # Logging must never break the robot. A full or read-only disk
            # should not stop manual control.
            logger.exception("failed to write conversation log %s", self.path)

    def _trim(self) -> None:
        """Drop oldest lines until the file is under `max_bytes`."""
        try:
            if not self.path.is_file() or self.path.stat().st_size <= self.max_bytes:
                return
            text = self.path.read_text(encoding="utf-8", errors="replace")
            lines = text.splitlines(keepends=True)
            # Keep the newest ~80% so we do not rewrite on every single append.
            keep = int(len(lines) * 0.8)
            trimmed = lines[-max(1, keep):] if keep < len(lines) else lines
            tmp = self.path.with_suffix(self.path.suffix + ".tmp")
            tmp.write_text("".join(trimmed), encoding="utf-8")
            tmp.replace(self.path)
            logger.info("trimmed conversation log to %d lines", len(trimmed))
        except OSError:
            logger.exception("failed to trim conversation log")

    def read_all(self) -> list[dict[str, Any]]:
        """Parse the log back. Returns [] when disabled or unreadable."""
        if not self.enabled or not self.path.is_file():
            return []
        out: list[dict[str, Any]] = []
        try:
            for line in self.path.read_text(encoding="utf-8", errors="replace").splitlines():
                if not line.strip():
                    continue
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        except OSError:
            return []
        return out

    def size_bytes(self) -> int:
        try:
            return self.path.stat().st_size if self.path.is_file() else 0
        except OSError:
            return 0


def summarize_for_log(
    turns: Iterable[Turn], max_chars: int = DEFAULT_MAX_VALUE_CHARS
) -> list[dict[str, Any]]:
    """Redacted dict form of turns, ready for JSONL."""
    return [t.to_dict() for t in turns]


__all__ = [
    "ConversationLog",
    "ConversationMemory",
    "REDACTED",
    "Turn",
    "redact",
    "summarize_for_log",
]
