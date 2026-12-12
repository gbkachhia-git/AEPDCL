"""Thread-safe ingestion counters + a short in-memory history of 10-second samples."""
from __future__ import annotations

import threading
import time
from collections import defaultdict, deque
from typing import Any

COUNTERS = (
    "received", "stored_rows", "latest_upserts", "failed", "invalid", "duplicates", "gaps", "late", "dropped",
    "events", "alarms", "switch_updates", "historical_rows", "batches", "restarts",
)


class IngestStats:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.c: dict[str, int] = defaultdict(int)
        self.by_source: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
        self.by_type: dict[str, int] = defaultdict(int)
        self.started = time.time()
        self.last_message_at: float | None = None
        self.last_write_at: float | None = None
        self.last_error: str | None = None
        self.queue_depth_fn = lambda: 0
        self.samples: deque[dict[str, Any]] = deque(maxlen=720)  # 2 h of 10-s samples
        self._prev: dict[str, int] = {}
        self._prev_t = time.time()
        self.mqtt: dict[str, Any] = {"connected": False, "connects": 0, "disconnects": 0, "last_connect_at": None, "last_error": None}

    def inc(self, name: str, n: int = 1, source: str | None = None, asset_type: str | None = None) -> None:
        if not n:
            return
        with self._lock:
            self.c[name] += n
            if source:
                self.by_source[source][name] += n
            if asset_type and name == "received":
                self.by_type[asset_type] += n
            if name == "received":
                self.last_message_at = time.time()
            if name in ("stored_rows", "latest_upserts"):
                self.last_write_at = time.time()

    def set_error(self, err: str) -> None:
        with self._lock:
            self.last_error = err[:300]

    def reset(self) -> None:
        with self._lock:
            self.c.clear()
            self.by_source.clear()
            self.by_type.clear()
            self.samples.clear()
            self._prev = {}
            self._prev_t = time.time()
            self.last_message_at = self.last_write_at = None

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            c = {k: int(self.c.get(k, 0)) for k in COUNTERS}
            by_source = {s: dict(v) for s, v in self.by_source.items()}
            by_type = dict(self.by_type)
            last = self.last_message_at
            lastw = self.last_write_at
        recent = list(self.samples)[-6:]  # last minute
        rate = round(sum(s["rate_per_s"] for s in recent) / len(recent), 2) if recent else 0.0
        return {
            **c, "uptime_s": round(time.time() - self.started, 1), "queue_depth": int(self.queue_depth_fn()),
            "rate_per_s": rate, "last_message_age_s": None if last is None else round(time.time() - last, 1),
            "last_write_age_s": None if lastw is None else round(time.time() - lastw, 1),
            "by_source": by_source, "by_asset_type": by_type, "mqtt": dict(self.mqtt), "last_error": self.last_error,
        }

    def take_sample(self, p50: float | None = None, p95: float | None = None) -> dict[str, Any]:
        """Delta since the previous sample (called every 10 s by the scheduler)."""
        now = time.time()
        with self._lock:
            cur = {k: int(self.c.get(k, 0)) for k in COUNTERS}
        dt = max(now - self._prev_t, 1e-6)
        d = {k: cur[k] - self._prev.get(k, 0) for k in COUNTERS}
        self._prev, self._prev_t = cur, now
        s = {
            "ts": now, "received": d["received"], "stored_rows": d["stored_rows"], "latest_upserts": d["latest_upserts"],
            "failed": d["failed"], "invalid": d["invalid"], "duplicates": d["duplicates"], "gaps": d["gaps"],
            "queue_depth": int(self.queue_depth_fn()), "rate_per_s": round(d["received"] / dt, 2),
            "api_p50_ms": p50, "api_p95_ms": p95,
        }
        self.samples.append(s)
        return s


stats = IngestStats()
