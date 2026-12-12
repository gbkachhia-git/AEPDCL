"""In-memory ring buffer of published messages, addressable by global `seq` (docs/04 §5 /telemetry/stream)."""
from __future__ import annotations

import threading
import time

try:  # orjson is faster, but optional
    import orjson

    def dumps(o) -> str:
        return orjson.dumps(o).decode()

    loads = orjson.loads
except Exception:  # pragma: no cover
    import json

    def dumps(o) -> str:
        return json.dumps(o, separators=(",", ":"))

    loads = json.loads


class Ring:
    def __init__(self, maxlen: int = 100_000):
        self.maxlen = maxlen
        self._items: list[tuple[int, str, str, str]] = []  # (seq, asset_type, asset_id, json)
        self._base = 1  # seq of _items[0]
        self._lock = threading.Lock()
        self.last_seq = 0

    def push_many(self, envs: list[dict]) -> list[str]:
        """Serialise + append; returns the JSON strings (same order)."""
        out = []
        with self._lock:
            for e in envs:
                s = dumps(e)
                out.append(s)
                if not self._items:
                    self._base = e["seq"]
                self._items.append((e["seq"], e["asset_type"], e["asset_id"], s))
                self.last_seq = e["seq"]
            if len(self._items) > self.maxlen * 1.25:
                drop = len(self._items) - self.maxlen
                del self._items[:drop]
                self._base = self._items[0][0]
        return out

    def after(self, seq: int, limit: int = 1000, asset_type: str | None = None):
        """Messages with seq > `seq` in order. Returns (items, next_seq, truncated)."""
        with self._lock:
            if not self._items:
                return [], seq, False
            start = max(0, seq + 1 - self._base)
            first_seq_held = self._items[0][0]
            truncated = seq + 1 < first_seq_held and seq > 0
            res = []
            nxt = seq
            for idx in range(start, len(self._items)):
                sq, at, _aid, js = self._items[idx]
                nxt = sq
                if asset_type and at != asset_type:
                    continue
                res.append(loads(js))
                if len(res) >= limit:
                    break
            return res, nxt, truncated

    def for_asset(self, asset_id: str, limit: int = 2000) -> list[dict]:
        """Most recent buffered messages of one asset (oldest first)."""
        out: list[str] = []
        with self._lock:
            for sq, _at, aid, js in reversed(self._items):
                if aid == asset_id:
                    out.append(js)
                    if len(out) >= limit:
                        break
        return [loads(js) for js in reversed(out)]

    def __len__(self) -> int:
        return len(self._items)
