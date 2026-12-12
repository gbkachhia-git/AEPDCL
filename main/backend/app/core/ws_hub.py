"""Live WebSocket hub (docs/05 §4).

Other modules publish with the thread-safe `hub.publish(channel, payload)`:

    hub.publish("telemetry", {"asset_id": "FDR-SS01-01", "asset_type": "feeder", "ts": "...", "values": {...}})
    hub.publish("alerts",    {"type": "alert_new", "alert": {...}})

Subscription keys derived from a publish:
    telemetry -> "telemetry", "telemetry:<asset_id>", "telemetry:type:<asset_type>"
    others    -> the channel name itself.
Telemetry frames are coalesced per client/asset and flushed at <= `ingest.ws_throttle_hz`; all other frames are
delivered in order (bounded queue, oldest dropped on overflow).
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Callable

from fastapi import WebSocket

from app.core.principal import Principal

log = logging.getLogger("app.ws")

CHANNEL_PERMS: dict[str, tuple[str, ...]] = {  # any-of
    "telemetry": ("telemetry:read", "dashboard:read"),
    "alerts": ("alerts:read",),
    "events": ("alerts:read", "dashboard:read"),
    "integration": ("integration:read",),
    "agents": ("ai:agents:read",),
    "topology": ("assets:read",),
    "sim": ("dashboard:read",),
}


class ClientConn:
    def __init__(self, ws: WebSocket, principal: Principal, hz: float):
        self.ws = ws
        self.principal = principal
        self.hz = max(0.1, float(hz))
        self.subs: set[str] = set()
        self.queue: asyncio.Queue[dict] = asyncio.Queue(maxsize=2000)
        self.pending: dict[str, dict] = {}
        self.dropped = 0
        self.sent = 0
        self.closed = False


class Hub:
    def __init__(self) -> None:
        self.clients: set[ClientConn] = set()
        self.loop: asyncio.AbstractEventLoop | None = None
        self.published = 0
        # Optional per-channel audience filters (added by ALERTS for org-scope / per-user delivery):
        #   hub.add_filter("alerts", lambda principal, payload: bool)
        # The filter sees the full payload; payload keys that start with "_" are routing hints and are never sent to clients.
        self.filters: dict[str, Callable[[Principal, dict], bool]] = {}

    def add_filter(self, channel: str, fn: Callable[[Principal, dict], bool]) -> None:
        self.filters[channel] = fn

    # ---- lifecycle
    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self.loop = loop

    # ---- publishing (thread-safe)
    def publish(self, channel: str, payload: dict[str, Any]) -> None:
        loop = self.loop
        if loop is None or loop.is_closed():
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            self._publish(channel, payload)
        else:
            loop.call_soon_threadsafe(self._publish, channel, payload)

    def publish_many(self, channel: str, payloads: list[dict[str, Any]]) -> None:
        for p in payloads:
            self.publish(channel, p)

    def _keys_for(self, channel: str, payload: dict) -> tuple[str, ...]:
        if channel == "telemetry":
            keys = ["telemetry"]
            if payload.get("asset_id"):
                keys.append(f"telemetry:{payload['asset_id']}")
            if payload.get("asset_type"):
                keys.append(f"telemetry:type:{payload['asset_type']}")
            return tuple(keys)
        return (channel,)

    def _publish(self, channel: str, payload: dict[str, Any]) -> None:
        self.published += 1
        frame = {"channel": channel, **{k: v for k, v in payload.items() if not str(k).startswith("_")}}
        frame.setdefault("type", channel)
        keys = self._keys_for(channel, payload)
        flt = self.filters.get(channel)
        for c in list(self.clients):
            if c.closed or not any(k in c.subs for k in keys):
                continue
            if flt is not None:
                try:
                    if not flt(c.principal, payload):
                        continue
                except Exception:  # a broken filter must never leak frames
                    log.exception("ws filter for channel %s failed", channel)
                    continue
            if channel == "telemetry" and frame.get("type") == "telemetry":
                c.pending[str(payload.get("asset_id"))] = frame  # coalesce: latest per asset wins
                continue
            self._enqueue(c, frame)

    @staticmethod
    def _enqueue(c: ClientConn, frame: dict) -> None:
        try:
            c.queue.put_nowait(frame)
        except asyncio.QueueFull:
            try:
                c.queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
            c.dropped += 1
            try:
                c.queue.put_nowait(frame)
            except asyncio.QueueFull:
                pass

    # ---- client management
    def allowed(self, principal: Principal, key: str) -> bool:
        base = key.split(":", 1)[0]
        perms = CHANNEL_PERMS.get(base)
        return bool(perms) and principal.has_any(*perms)

    async def serve(self, conn: ClientConn) -> None:
        """Run sender tasks + receive loop until the socket closes."""
        self.clients.add(conn)
        sender = asyncio.create_task(self._sender(conn))
        flusher = asyncio.create_task(self._flusher(conn))
        try:
            while True:
                msg = await conn.ws.receive_json()
                await self._handle(conn, msg)
        except Exception:  # WebSocketDisconnect, bad JSON, etc. -> terminate
            pass
        finally:
            conn.closed = True
            self.clients.discard(conn)
            sender.cancel()
            flusher.cancel()

    async def _handle(self, conn: ClientConn, msg: Any) -> None:
        if not isinstance(msg, dict):
            self._enqueue(conn, {"type": "error", "message": "expected a JSON object"})
            return
        action = msg.get("action")
        if action == "ping":
            self._enqueue(conn, {"type": "pong", "ts": time.time()})
        elif action in ("subscribe", "unsubscribe"):
            channels = msg.get("channels") or []
            if not isinstance(channels, list):
                self._enqueue(conn, {"type": "error", "message": "channels must be a list"})
                return
            ok, denied = [], []
            for ch in channels:
                ch = str(ch)
                if action == "unsubscribe":
                    conn.subs.discard(ch)
                    ok.append(ch)
                elif self.allowed(conn.principal, ch):
                    conn.subs.add(ch)
                    ok.append(ch)
                else:
                    denied.append(ch)
            self._enqueue(conn, {"type": f"{action}d", "channels": ok, "denied": denied, "subscriptions": sorted(conn.subs)})
        else:
            self._enqueue(conn, {"type": "error", "message": f"unknown action '{action}'"})

    async def _sender(self, conn: ClientConn) -> None:
        try:
            while True:
                frame = await conn.queue.get()
                await conn.ws.send_json(frame)
                conn.sent += 1
        except Exception:
            conn.closed = True

    async def _flusher(self, conn: ClientConn) -> None:
        interval = 1.0 / conn.hz
        try:
            while True:
                await asyncio.sleep(interval)
                if not conn.pending:
                    continue
                items, conn.pending = list(conn.pending.values()), {}
                if len(items) == 1:
                    await conn.ws.send_json(items[0])
                else:
                    await conn.ws.send_json({"channel": "telemetry", "type": "telemetry_batch", "items": items})
                conn.sent += len(items)
        except Exception:
            conn.closed = True

    def stats(self) -> dict:
        return {
            "clients": len(self.clients),
            "published": self.published,
            "subscriptions": sum(len(c.subs) for c in self.clients),
            "dropped": sum(c.dropped for c in self.clients),
        }


hub = Hub()
