"""Deterministic user-intent parser (rule based, no AI in the motor path).

Contract: free-text -> `UserIntent` (structured, backend-independent).
An LLM may produce *text* that goes through this same parser; it can never
produce motor values directly. See app/ai/ollama_client.py for the LLM client.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field


@dataclass
class UserIntent:
    action: str
    target: str | None = None
    params: dict = field(default_factory=dict)
    text: str = ""

    @property
    def known(self) -> bool:
        return self.action not in {"", "unknown"}


_RULES = (
    ("estop", re.compile(r"\b(e[- ]?stop|emergency stop|abort|halt|panic)\b", re.I), "immediate"),
    ("stop", re.compile(r"\b(soft stop|ease off|brake)\b", re.I), "immediate"),
    ("stop", re.compile(r"\b(stop|freeze|hold still)\b", re.I), "general"),
    ("move", re.compile(r"\b(forward|ahead|advance|go straight)\b", re.I), "forward"),
    ("move", re.compile(r"\b(backward|reverse|back up)\b", re.I), "backward"),
    ("move", re.compile(r"\b(turn left|rotate left|go left)\b", re.I), "left"),
    ("move", re.compile(r"\b(turn right|rotate right|go right)\b", re.I), "right"),
    ("mission", re.compile(r"\b(patrol|sweep)\b", re.I), "patrol"),
    ("mission", re.compile(r"\b(security|guard)\b", re.I), "security"),
    ("mission", re.compile(r"\b(follow me|follow)\b", re.I), "follow"),
    ("mission", re.compile(r"\b(inventory|scan rows|row scan)\b", re.I), "row-inventory"),
    ("mission", re.compile(r"\b(search for|find)\b", re.I), "search"),
    ("query", re.compile(r"\b(status|battery|health|report)\b", re.I), "status"),
)


class IntentProcessor:
    """Rule-based text -> UserIntent. `estop` always wins by precedence."""

    def __init__(self, rules: tuple | None = None) -> None:
        self.rules = rules if rules is not None else _RULES

    def parse(self, text: str) -> UserIntent:
        cleaned = " ".join(text.split())
        for action, pattern, target in self.rules:
            if pattern.search(cleaned):
                return UserIntent(action=action, target=target, text=cleaned)
        return UserIntent(action="unknown", text=cleaned)

    def understand(self, text: str) -> bool:
        return self.parse(text).known


DEFAULT_INTENT_PROCESSOR = IntentProcessor()
