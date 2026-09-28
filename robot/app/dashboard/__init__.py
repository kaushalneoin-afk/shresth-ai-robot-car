"""Web dashboard (FastAPI). Import-safe: fastapi is optional on the dev host.

The dashboard is a VIEW only. `/api/command` returns the *parsed intent* and
explicitly refuses to execute it — the only path to motors is the mission
planner + MotorService in hardware-test mode.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from app.ai.intent import DEFAULT_INTENT_PROCESSOR, IntentProcessor
from app.version import __version__


def create_app(
    *,
    telemetry: Callable[[], dict[str, Any]] | None = None,
    intent: IntentProcessor | None = None,
) -> Any:
    """Build the FastAPI app (returns None if fastapi is not installed)."""
    try:
        from fastapi import FastAPI, HTTPException
    except ImportError:
        return None

    telemetry = telemetry or (lambda: {"ok": True, "source": "no-provider"})
    intent = intent or DEFAULT_INTENT_PROCESSOR

    app = FastAPI(title="PieBot Dashboard", version=__version__)

    @app.get("/")
    async def index() -> dict[str, str]:
        return {"service": "piebot-dashboard", "hello": "see /docs", "version": __version__}

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {"ok": True, "service": "piebot-dashboard", "version": __version__, **telemetry()}

    @app.post("/api/command")
    async def command(payload: dict[str, Any] | None = None) -> dict[str, Any]:
        raw = (payload or {}).get("text", "") if payload else ""
        result = intent.parse(raw)
        if not result.known:
            raise HTTPException(status_code=422, detail={"intent": "unknown", "text": raw})
        return {
            "ok": True,
            "intent": result.action,
            "params": result.params,
            "executed": False,
            "note": (
                "intent parsed only; execution is the mission planner's job "
                "and requires hardware-test mode"
            ),
        }

    return app


__all__ = ["create_app"]
