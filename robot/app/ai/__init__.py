"""Phase 6 AI agent (local Ollama). Advisory only - no motor access."""

from app.ai.agent import AgentReply, AIAgent, RobotStateView
from app.ai.conversation import ConversationLog, ConversationMemory, redact
from app.ai.ollama_client import OllamaClient, OllamaClientError, ollama_available
from app.ai.tools import (
    MOTION_TOOLS,
    TOOL_SPECS,
    ToolNotFoundError,
    ToolRegistry,
    ToolResult,
    ToolSpec,
    ToolValidationError,
)

__all__ = [
    "AIAgent",
    "AgentReply",
    "ConversationLog",
    "ConversationMemory",
    "MOTION_TOOLS",
    "OllamaClient",
    "OllamaClientError",
    "RobotStateView",
    "TOOL_SPECS",
    "ToolNotFoundError",
    "ToolRegistry",
    "ToolResult",
    "ToolSpec",
    "ToolValidationError",
    "ollama_available",
    "redact",
]
