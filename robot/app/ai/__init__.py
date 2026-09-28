"""AI package exports (deterministic intent + text-only LLM client).

The AI layer NEVER produces motor values. Any velocity the LLM mentions must
be re-parsed through `IntentProcessor` and flow through the safety stack.
"""

from __future__ import annotations

from app.ai.intent import DEFAULT_INTENT_PROCESSOR, IntentProcessor, UserIntent
from app.ai.ollama_client import OllamaClient, OllamaClientError, ollama_available

__all__ = [
    "DEFAULT_INTENT_PROCESSOR",
    "IntentProcessor",
    "OllamaClient",
    "OllamaClientError",
    "UserIntent",
    "ollama_available",
]
