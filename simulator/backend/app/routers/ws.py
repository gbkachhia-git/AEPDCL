"""WebSocket stream /ws/telemetry (docs/04 §7)."""
from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from ..db import SessionFactory
from ..publishers.ws import Client, WSManager
from ..security import ws_principal

router = APIRouter()
manager = WSManager()


@router.websocket("/ws/telemetry")
async def ws_telemetry(ws: WebSocket):
    with SessionFactory()() as db:
        p = ws_principal(ws, db)
    if not p or "read" not in p.scopes:
        await ws.close(code=4401)
        return
    await ws.accept()
    c = Client(ws, name=p.name)
    await manager.add(c)
    try:
        await ws.send_text(json.dumps({"type": "hello", "client": p.name, "filter": {"asset_types": [], "asset_ids": []}}))
        while True:
            try:
                msg = await asyncio.wait_for(ws.receive_text(), timeout=20.0)
            except asyncio.TimeoutError:
                await ws.send_text('{"type":"ping"}')
                continue
            try:
                data = json.loads(msg)
            except Exception:
                continue
            if data.get("action") == "subscribe":
                c.types = set(data.get("asset_types") or [])
                c.ids = set(data.get("asset_ids") or [])
                await ws.send_text(json.dumps({"type": "subscribed", "asset_types": sorted(c.types), "asset_ids": sorted(c.ids)}))
            elif data.get("action") == "ping":
                await ws.send_text('{"type":"pong"}')
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        manager.remove(c)
