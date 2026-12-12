"""`/ws/live` — see docs/05 §4."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query, WebSocket
from fastapi.concurrency import run_in_threadpool

from app.core import settings_service as ss
from app.core.db import SessionLocal
from app.core.deps import principal_from_token, require
from app.core.principal import Principal
from app.core.ws_hub import ClientConn, hub

ws_router = APIRouter()
router = APIRouter(prefix="/ws", tags=["websocket"])


def _auth(token: str | None) -> Principal | None:
    if not token:
        return None
    db = SessionLocal()
    try:
        return principal_from_token(db, token)
    finally:
        db.close()


@ws_router.websocket("/ws/live")
async def live(ws: WebSocket, token: str | None = Query(None)):
    await ws.accept()
    principal = await run_in_threadpool(_auth, token)
    if principal is None:
        await ws.close(code=4401)  # docs/05 §4: invalid/missing token
        return
    hz = float(ss.get_setting("ingest.ws_throttle_hz", 2) or 2)
    conn = ClientConn(ws, principal, hz)
    await ws.send_json({"type": "hello", "user": principal.username, "throttle_hz": hz, "channels": sorted(
        {c for c in ("telemetry", "alerts", "events", "integration", "agents", "topology", "sim") if hub.allowed(principal, c)})})
    await hub.serve(conn)


@router.get("/stats")
def ws_stats(user: Principal = Depends(require("admin:config"))):
    return hub.stats()
