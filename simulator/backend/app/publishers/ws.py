"""WebSocket fan-out for /ws/telemetry (docs/04 §7)."""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field

from fastapi import WebSocket

log = logging.getLogger("sim.ws")


@dataclass
class Client:
    ws: WebSocket
    types: set[str] = field(default_factory=set)
    ids: set[str] = field(default_factory=set)
    name: str = ""

    def wants(self, atype: str, aid: str) -> bool:
        if atype.startswith("__status__"):          # heartbeat frames always delivered
            return True
        if atype.startswith("__"):                  # "__event__|<asset_type>" / "__alarm__|<asset_type>": same filter as telemetry
            atype = atype.partition("|")[2]         # (asset-less events — e.g. system alarms — only reach unfiltered clients)
        if self.types and atype not in self.types:
            return False
        if self.ids and aid not in self.ids:
            return False
        return True


class WSManager:
    def __init__(self):
        self.clients: list[Client] = []
        self._lock = asyncio.Lock()
        self.sent_total = 0

    async def add(self, c: Client) -> None:
        self.clients.append(c)

    def remove(self, c: Client) -> None:
        if c in self.clients:
            self.clients.remove(c)

    @property
    def count(self) -> int:
        return len(self.clients)

    async def broadcast(self, items: list[tuple[str, str, str]]) -> None:
        """items: (asset_type, asset_id, json_string)."""
        if not self.clients or not items:
            return
        dead = []
        for c in list(self.clients):
            try:
                for atype, aid, js in items:
                    if c.wants(atype, aid):
                        await c.ws.send_text(js)
                        self.sent_total += 1
            except Exception:
                dead.append(c)
        for c in dead:
            self.remove(c)

    async def broadcast_json(self, kind: str, js: str) -> None:
        await self.broadcast([(kind, "", js)])
