"""DEV-ONLY live telemetry feeder for the GRID-LF dev server (stands in for the Integration Hub's ingestion while developing).

Polls the simulator's REST ``/telemetry/latest`` every few seconds and does what the real pipeline does with each message:
normalise -> ``upsert_latest`` (always) -> ``bulk_insert`` (history, decimated) -> ``hub.publish('telemetry', ...)`` (WebSocket).
Not mounted in the production app; started only by ``tests.loadflow.lf_dev_app`` when ``LF_DEV_FEED`` is not "0".
"""
from __future__ import annotations

import logging
import os
import threading
import time
from typing import Optional

from app.core.db import SessionLocal
from app.core.ws_hub import hub
from app.modules.telemetry import repository as repo
from tests.loadflow.sim_loader import sim_get

log = logging.getLogger("lf.devfeed")
TYPES = ("distribution_transformer", "power_transformer", "feeder", "substation", "solar_pv", "bess", "smart_meter")


class DevFeed(threading.Thread):
    def __init__(self, period_s: float = 3.0, store_every_s: float = 60.0):
        super().__init__(daemon=True, name="lf-dev-feed")
        self.period_s, self.store_every_s = period_s, store_every_s
        self._stop = threading.Event()
        self._last_store = 0.0
        self.messages = 0
        self.errors = 0

    def stop(self) -> None:
        self._stop.set()

    def run(self) -> None:
        while not self._stop.is_set():
            t0 = time.monotonic()
            try:
                self.once()
            except Exception as e:  # noqa: BLE001 - dev feeder must never die
                self.errors += 1
                if self.errors in (1, 10, 100):
                    log.warning("dev feed error #%d: %s", self.errors, e)
            self._stop.wait(max(0.2, self.period_s - (time.monotonic() - t0)))

    def once(self) -> None:
        items = sim_get("/telemetry/latest", limit=5000).get("items", [])
        rows = []
        for env in items:
            if env.get("asset_type") not in TYPES:
                continue
            try:
                rows.append(repo.normalize_message(env))
            except ValueError:
                continue
        if not rows:
            return
        db = SessionLocal()
        try:
            repo.upsert_latest(db, rows)
            now = time.monotonic()
            if now - self._last_store >= self.store_every_s:
                repo.bulk_insert(db, [r for r in rows if r.get("asset_type") != "smart_meter"])
                self._last_store = now
        finally:
            db.close()
        for env in items:
            if env.get("asset_type") in TYPES and env.get("asset_type") != "smart_meter":
                hub.publish("telemetry", {"asset_id": env["asset_id"], "asset_type": env["asset_type"], "ts": env["ts"], "values": env.get("values"),
                                          "quality": env.get("quality", "good"), "origin": "simulator"})
        self.messages += len(rows)


_feed: Optional[DevFeed] = None


def start(period_s: Optional[float] = None) -> DevFeed:
    global _feed
    if _feed is None or not _feed.is_alive():
        _feed = DevFeed(period_s or float(os.environ.get("LF_FEED_S", "3")))
        _feed.start()
    return _feed


def stop() -> None:
    if _feed is not None:
        _feed.stop()
