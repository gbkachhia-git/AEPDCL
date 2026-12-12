"""REST poller (with automatic fail-over when MQTT is down) and WebSocket client — alternative ingestion transports
that feed the same pipeline as MQTT."""
from __future__ import annotations

import json
import logging
import threading
import time
from typing import Any

from app.modules.ingestion.mqtt_hub import mqtt_hub
from app.modules.ingestion.pipeline import pipeline
from app.modules.ingestion.stats import stats
from app.modules.integration.connectors.base import ExternalSystemError, RestClient, touch_connector

log = logging.getLogger("integ.transport")


class _Worker:
    def __init__(self, name: str) -> None:
        self.name = name
        self._stop = threading.Event()
        self._t: threading.Thread | None = None

    def start(self) -> None:
        if self._t and self._t.is_alive():
            return
        self._stop.clear()
        self._t = threading.Thread(target=self._guard, name=self.name, daemon=True)
        self._t.start()

    def stop(self) -> None:
        self._stop.set()
        if self._t:
            self._t.join(timeout=5)
        self._t = None

    @property
    def running(self) -> bool:
        return bool(self._t and self._t.is_alive())

    def _guard(self) -> None:
        backoff = 1.0
        while not self._stop.is_set():
            try:
                self.run()
                backoff = 1.0
            except Exception as e:  # noqa: BLE001
                log.warning("%s failed: %s", self.name, e)
                self.on_error(e)
                if self._stop.wait(backoff):
                    return
                backoff = min(backoff * 2, 30)

    def run(self) -> None:  # pragma: no cover
        raise NotImplementedError

    def on_error(self, e: Exception) -> None:
        pass


class RestPoller(_Worker):
    """Polls `/telemetry/stream?after_seq=` incrementally. mode 'fallback' = only polls while MQTT is not healthy;
    mode 'always' polls regardless (duplicates are removed by the pipeline's msg_id/seq tracking)."""

    def __init__(self, connector_key: str, base_url: str, api_key: str | None, interval_s: float = 5.0,
                 mode: str = "fallback", batch: int = 5000) -> None:
        super().__init__(f"poller:{connector_key}")
        self.key, self.interval, self.mode, self.batch = connector_key, max(0.5, interval_s), mode, batch
        self.client = RestClient(base_url, api_key, 15.0)
        self.cursor: int | None = None
        self.polls = 0
        self.last_ok: float | None = None

    def run(self) -> None:
        while not self._stop.is_set():
            if self.mode == "fallback" and mqtt_hub.healthy:
                touch_connector(self.key, ok=True, detail="stand-by — the MQTT stream is healthy; this REST poller takes over automatically if it stops")
                if self._stop.wait(self.interval):
                    return
                continue
            t0 = time.perf_counter()
            if self.cursor is None:  # start at 'now' — history comes from the backfill, not from the ring buffer
                self.cursor = int(self.client.get_json("/sim/status").get("seq") or 0)
            data = self.client.get_json("/telemetry/stream", {"after_seq": self.cursor, "limit": self.batch})
            items = data.get("items", [])
            accepted = pipeline.submit_batch(items, "rest", self.key)
            self.cursor = int(data.get("next_seq") or self.cursor)
            self.polls += 1
            self.last_ok = time.time()
            touch_connector(self.key, ok=True, records_in=len(items), latency_ms=(time.perf_counter() - t0) * 1000,
                            detail=f"polling every {self.interval:g}s, cursor seq={self.cursor}, last batch {len(items)} ({accepted} accepted)")
            if data.get("truncated"):
                continue  # more available right now
            if self._stop.wait(self.interval):
                return

    def on_error(self, e: Exception) -> None:
        touch_connector(self.key, ok=False, error=str(e))


class WsClient(_Worker):
    """Streams envelopes from the simulator's `/ws/telemetry` (websockets sync client) into the pipeline."""

    def __init__(self, connector_key: str, ws_url: str, api_key: str | None) -> None:
        super().__init__(f"ws:{connector_key}")
        self.key, self.url, self.api_key = connector_key, ws_url, api_key
        self.frames = 0
        self._ws: Any = None

    def run(self) -> None:
        from websockets.sync.client import connect

        sep = "&" if "?" in self.url else "?"
        url = f"{self.url}{sep}api_key={self.api_key}" if self.api_key else self.url
        with connect(url, open_timeout=5, max_size=8 * 1024 * 1024) as ws:
            self._ws = ws
            touch_connector(self.key, ok=True, detail=f"streaming from {self.url}")
            while not self._stop.is_set():
                try:
                    raw = ws.recv(timeout=2.0)
                except TimeoutError:
                    continue
                self.frames += 1
                try:
                    msg = json.loads(raw)
                except Exception:  # noqa: BLE001
                    stats.inc("failed", 1, "ws")
                    continue
                t = msg.get("type")
                if t in ("event",):
                    pipeline.submit(msg.get("event") or msg, "ws", self.key, kind="event")
                elif t in ("alarm",):
                    pipeline.submit(msg.get("alarm") or msg, "ws", self.key, kind="alarm")
                elif t in ("status", "ping", "hello"):
                    continue
                elif "asset_id" in msg:
                    pipeline.submit(msg, "ws", self.key)
                touch = self.frames % 500 == 0
                if touch:
                    touch_connector(self.key, ok=True, records_in=500)

    def stop(self) -> None:
        super().stop()
        try:
            if self._ws:
                self._ws.close()
        except Exception:  # noqa: BLE001
            pass

    def on_error(self, e: Exception) -> None:
        touch_connector(self.key, ok=False, error=str(e))
