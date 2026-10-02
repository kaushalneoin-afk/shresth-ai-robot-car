from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any

from app.ai.intent import DEFAULT_INTENT_PROCESSOR, IntentProcessor
from app.version import __version__


def create_app(
    *,
    telemetry: Callable[[], dict[str, Any]] | None = None,
    intent: IntentProcessor | None = None,
    auth_enabled: bool = True,
    auth_token: str | None = None,
    rate_limit_per_min: int = 60,
) -> Any:
    """Build the FastAPI app with authentication, rate limiting, WebSocket telemetry."""
    try:
        from fastapi import (
            Depends,
            FastAPI,
            HTTPException,
            Request,
            WebSocket,
            WebSocketDisconnect,
            status,
        )
        from fastapi.responses import HTMLResponse
        from fastapi.security import APIKeyHeader
        from fastapi.staticfiles import StaticFiles
        from fastapi.templating import Jinja2Templates
    except ImportError:
        return None

    telemetry = telemetry or (lambda: {"ok": True, "source": "no-provider"})
    intent = intent or DEFAULT_INTENT_PROCESSOR

    auth_token = auth_token or os.environ.get("PIEBOT_DASHBOARD_TOKEN", "piebot-default-token")
    api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)

    app = FastAPI(title="PieBot Dashboard", version=__version__)

    # Rate limiting storage (simple in-memory)
    from collections import defaultdict, deque
    from time import time

    request_times: dict[str, deque] = defaultdict(deque)

    async def rate_limiter(request: Request):
        client_ip = request.client.host if request.client else "unknown"
        now = time()
        window = 60  # 1 minute
        req_q = request_times[client_ip]
        # Clean old requests
        while req_q and req_q[0] < now - window:
            req_q.popleft()
        if len(req_q) >= rate_limit_per_min:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Rate limit exceeded",
            )
        req_q.append(now)

    async def verify_api_key(api_key: str | None = Depends(api_key_header)):
        if not auth_enabled:
            return True
        if api_key == auth_token:
            return True
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid API key",
        )

    # Mount static files and templates
    import pathlib

    base_path = pathlib.Path(__file__).parent
    static_path = base_path / "static"
    templates_path = base_path / "templates"
    static_path.mkdir(exist_ok=True)
    templates_path.mkdir(exist_ok=True)

    if static_path.exists():
        app.mount("/static", StaticFiles(directory=str(static_path)), name="static")
    templates = Jinja2Templates(directory=str(templates_path)) if templates_path.exists() else None

    @app.get("/", response_class=HTMLResponse)
    async def index(request: Request):
        if templates:
            return templates.TemplateResponse("index.html", {"request": request})
        return HTMLResponse("<html><body><h1>PieBot Dashboard</h1></body></html>")

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {
            "ok": True,
            "service": "piebot-dashboard",
            "version": __version__,
            **telemetry(),
        }

    @app.post("/api/command")
    async def command(
        payload: dict[str, Any] | None = None,
        _: bool = Depends(verify_api_key),
        __: None = Depends(rate_limiter),
    ) -> dict[str, Any]:
        raw = (payload or {}).get("text", "") if payload else ""
        try:
            result = intent.parse(raw)
        except Exception as err:
            raise HTTPException(status_code=422, detail={"intent": "unknown", "text": raw}) from err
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

    @app.post("/api/estop")
    async def estop(
        _: bool = Depends(verify_api_key),
        __: None = Depends(rate_limiter),
    ) -> dict[str, Any]:
        return {
            "ok": True,
            "action": "estop",
            "executed": False,
            "note": "Emergency stop requested - safety gate controls actual stop",
        }

    @app.get("/api/telemetry")
    async def get_telemetry(
        _: bool = Depends(verify_api_key),
        __: None = Depends(rate_limiter),
    ) -> dict[str, Any]:
        try:
            return telemetry()
        except Exception as e:
            return {"ok": False, "error": str(e)}

    # WebSocket for live telemetry
    @app.websocket("/ws/telemetry")
    async def ws_telemetry(websocket: WebSocket):
        await websocket.accept()
        try:
            while True:
                try:
                    data = telemetry()
                except Exception:
                    data = {"ok": False}
                await websocket.send_json(data)
                import asyncio

                await asyncio.sleep(0.5)  # 2Hz updates
        except WebSocketDisconnect:
            pass
        except Exception:
            pass

    return app


__all__ = ["create_app"]
