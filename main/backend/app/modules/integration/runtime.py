"""Integration runtime: starts/stops the transports per connector row, schedules pulls & syncs, persists ingestion samples,
marks stale assets, maintains rollups and performs the first-start master sync + history backfill.

The application MUST start even when the simulator / broker are unreachable: everything here runs in daemon threads
and retries with back-off. Env switches (all default true):  INTEG_AUTOSTART, INTEG_AUTOSYNC, INTEG_BACKFILL."""
from __future__ import annotations

import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, select

from app.core import settings_service as ss
from app.core.db import session_scope
from app.core.ws_hub import hub
from app.models.assets import Asset
from app.models.telemetry import Telemetry
from app.modules.ingestion import backfill as bf
from app.modules.ingestion.mqtt_hub import mqtt_hub
from app.modules.ingestion.pipeline import pipeline
from app.modules.ingestion.stats import stats
from app.modules.ingestion.transports import RestPoller, WsClient
from app.modules.integration import sync
from app.modules.integration.connectors import sim as adapters
from app.modules.integration.connectors.base import ExternalSystemError, RestClient, connector_config, global_sim_settings, latency_percentiles, touch_connector
from app.modules.integration.models import IngestionSample, IntegrationConnector
from app.modules.telemetry import repository as repo

log = logging.getLogger("integ.runtime")


def _flag(name: str, default: bool = True) -> bool:
    return os.environ.get(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


class Runtime:
    def __init__(self) -> None:
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="integ-job")
        self._inflight: set[str] = set()
        self._last: dict[str, float] = {}
        self._pollers: dict[str, RestPoller] = {}
        self._ws: dict[str, WsClient] = {}
        self.started = False
        self.backfill_stop = threading.Event()

    # ------------------------------------------------------------ lifecycle
    def start(self) -> None:
        if self.started:
            return
        self.started = True
        self._stop.clear()
        pipeline.start()
        for name, fn in (("integ-supervisor", self._supervisor), ("integ-scheduler", self._scheduler), ("integ-startup", self._startup)):
            t = threading.Thread(target=fn, name=name, daemon=True)
            t.start()
            self._threads.append(t)
        log.info("integration runtime started")

    def stop(self) -> None:
        self._stop.set()
        self.backfill_stop.set()
        for p in self._pollers.values():
            p.stop()
        for w in self._ws.values():
            w.stop()
        mqtt_hub.stop()
        pipeline.stop()
        self._pool.shutdown(wait=False, cancel_futures=True)
        self.started = False

    # ------------------------------------------------------------ helpers
    def sim_client(self, row: IntegrationConnector | None = None) -> RestClient:
        if row is not None:
            cfg = connector_config(row)
            return RestClient(cfg["base_url"], cfg.get("api_key"), float(cfg.get("timeout_s", 60)))
        g = global_sim_settings()
        return RestClient(g["base_url"], g["api_key"], 60)

    def _due(self, key: str, every_s: float | None) -> bool:
        if not every_s:
            return False
        now = time.monotonic()
        if key not in self._last:  # first sight: the initial sync/backfill belongs to the startup worker — schedule from now
            self._last[key] = now
            return False
        if now - self._last[key] >= every_s:
            self._last[key] = now
            return True
        return False

    def _submit_job(self, job_key: str, fn, *args) -> None:
        if job_key in self._inflight:
            return
        self._inflight.add(job_key)

        def run() -> None:
            try:
                fn(*args)
            except Exception:  # noqa: BLE001
                log.exception("job %s failed", job_key)
            finally:
                self._inflight.discard(job_key)

        self._pool.submit(run)

    def run_now(self, key: str, kind: str, actor=None) -> dict[str, Any]:  # noqa: ANN001
        """Synchronous manual trigger used by the API (kind: sync_master|pull)."""
        with session_scope() as db:
            row = db.scalar(select(IntegrationConnector).where(IntegrationConnector.key == key))
            if row is None:
                raise KeyError(key)
            db.expunge(row)
        conn = adapters.build(row)
        try:
            with session_scope() as db:
                res = conn.sync_master(db, actor) if kind == "sync_master" else conn.pull(db)
            return {"status": res.status, "read": res.read, "ok": res.ok, "failed": res.failed, "detail": res.detail, "error": res.error}
        except NotImplementedError:
            return {"status": "failed", "error": f"connector '{key}' does not support '{kind}'"}
        finally:
            conn.close()

    # ------------------------------------------------------------ supervisor
    def _supervisor(self) -> None:
        while not self._stop.wait(2.0):
            try:
                self._tick()
            except Exception:  # noqa: BLE001
                log.exception("supervisor tick failed")

    def _tick(self) -> None:
        with session_scope() as db:
            rows = list(db.scalars(select(IntegrationConnector)))
            for r in rows:
                db.expunge(r)
        g = global_sim_settings()
        mqtt_wanted = False
        for r in rows:
            cfg = connector_config(r)
            if not r.enabled:
                self._stop_worker(r.key)
                if r.status != "disabled":
                    touch_connector(r.key, status="disabled", detail="disabled by an administrator")
                continue
            if r.protocol == "mqtt":
                mqtt_wanted = True
                mqtt_hub.configure(host=cfg.get("host") or g["mqtt_host"], port=int(cfg.get("port") or g["mqtt_port"]), user=cfg.get("user") or g["mqtt_user"],
                                   password=cfg.get("password") or g["mqtt_password"], prefix=cfg.get("topic_prefix", "discom"), connector_key=r.key)
                if mqtt_hub.client is None:
                    mqtt_hub.start()
                elif mqtt_hub.connected and time.time() - mqtt_hub._last_msg_at > 30 and r.status == "connected":  # noqa: SLF001
                    touch_connector(r.key, ok=True, status="degraded", detail="connected to broker but no telemetry for 30 s")
            elif r.protocol == "ws":
                w = self._ws.get(r.key)
                if w is None or not w.running:
                    w = WsClient(r.key, cfg.get("ws_url", "ws://127.0.0.1:8001/ws/telemetry"), cfg.get("api_key"))
                    self._ws[r.key] = w
                    w.start()
            elif r.protocol == "rest":
                adapter = cfg.get("adapter")
                if adapter == "sim_scada":
                    p = self._pollers.get(r.key)
                    if p is None or not p.running:
                        p = RestPoller(r.key, cfg["base_url"], cfg.get("api_key"), float(cfg.get("poll_interval_s", 5)), cfg.get("mode", "fallback"))
                        self._pollers[r.key] = p
                        p.start()
                    if not mqtt_hub.healthy and self._due(f"{r.key}:events", float(cfg.get("events_poll_interval_s", 10))):
                        self._submit_job(f"{r.key}:events", self._pull, r)
                elif cfg.get("poll_interval_s") and self._due(f"{r.key}:pull", float(cfg["poll_interval_s"])):
                    self._submit_job(f"{r.key}:pull", self._pull, r)
                if cfg.get("sync_interval_s") and self._due(f"{r.key}:sync", float(cfg["sync_interval_s"])):
                    self._submit_job(f"{r.key}:sync", self._sync, r)
        if not mqtt_wanted and mqtt_hub.client is not None:
            mqtt_hub.stop()

    def _stop_worker(self, key: str) -> None:
        p = self._pollers.pop(key, None)
        if p:
            p.stop()
        w = self._ws.pop(key, None)
        if w:
            w.stop()
        if key == mqtt_hub.connector_key and mqtt_hub.client is not None:
            mqtt_hub.stop()

    def _pull(self, row: IntegrationConnector) -> None:
        conn = adapters.build(row)
        try:
            with session_scope() as db:
                conn.pull(db)
        except NotImplementedError:
            pass
        finally:
            conn.close()

    def _sync(self, row: IntegrationConnector) -> None:
        conn = adapters.build(row)
        try:
            with session_scope() as db:
                conn.sync_master(db, None)
        except NotImplementedError:
            pass
        finally:
            conn.close()

    # ------------------------------------------------------------ scheduler (samples, stale, rollups)
    def _scheduler(self) -> None:
        tick = 0
        while not self._stop.wait(10.0):
            tick += 1
            try:
                lat = latency_percentiles(300)
                s = stats.take_sample(lat["p50"], lat["p95"])
                for ckey, n_in in pipeline.drain_connector_counts().items():  # live MQTT feed -> connector row (records_in / last_success)
                    touch_connector(ckey, ok=True, records_in=n_in, detail=f"live MQTT stream · {n_in / 10.0:.0f} msg/s in the last 10 s")
                with session_scope() as db:
                    db.add(IngestionSample(received=s["received"], stored_rows=s["stored_rows"], latest_upserts=s["latest_upserts"], failed=s["failed"],
                                           invalid=s["invalid"], duplicates=s["duplicates"], gaps=s["gaps"], queue_depth=s["queue_depth"],
                                           rate_per_s=s["rate_per_s"], api_p50_ms=lat["p50"], api_p95_ms=lat["p95"]))
                    n_stale = repo.mark_stale(db, commit=False)
                    if tick % 60 == 0:  # ~10 min: prune samples older than 7 days
                        from sqlalchemy import delete

                        db.execute(delete(IngestionSample).where(IngestionSample.ts < datetime.now(timezone.utc) - timedelta(days=7)))
                hub.publish("integration", {"type": "ingest_stats", "sample": {**s, "ts": datetime.now(timezone.utc).isoformat()}, "stale_marked": n_stale,
                                            "mqtt_connected": mqtt_hub.connected})
                stats.queue_depth_fn = pipeline.q.qsize
                if tick % 6 == 0 and stats.c["stored_rows"]:  # every minute keep the current hour/day rollups fresh
                    now = datetime.now(timezone.utc)
                    with session_scope() as db:
                        repo.rollup(db, "hourly", now - timedelta(hours=3), now + timedelta(hours=1), commit=False)
                        if tick % 36 == 0:
                            repo.rollup(db, "daily", now - timedelta(days=2), now + timedelta(days=1), commit=False)
            except Exception:  # noqa: BLE001
                log.exception("scheduler tick failed")

    # ------------------------------------------------------------ first-start sync + backfill
    def _startup(self) -> None:
        if not _flag("INTEG_AUTOSYNC"):
            return
        client = self.sim_client()
        backoff = 2.0
        while not self._stop.is_set():
            try:
                client.get_json("/sim/status")
                break
            except ExternalSystemError as e:
                touch_connector("sim-gis", ok=False, error=f"waiting for the simulator: {e}")
                if self._stop.wait(backoff):
                    return
                backoff = min(backoff * 1.5, 30)
        else:
            return
        try:
            with session_scope() as db:
                n_assets = db.scalar(select(func.count()).select_from(Asset).where(Asset.deleted_at.is_(None))) or 0
            if n_assets == 0:
                log.info("asset registry empty → running initial master-data sync")
                with session_scope() as db:
                    out = sync.run_master_sync(db, client, by="system")
                log.info("initial sync done: %s", out)
            if _flag("INTEG_BACKFILL"):
                # always (re)start: complete day-chunks are skipped, so an interrupted backfill resumes where it stopped
                days = float(ss.get_setting("integration.backfill_days", 14))
                mh = float(ss.get_setting("integration.backfill_meter_hours", 72))
                log.info("history backfill (%s d HT, %s h meters; complete chunks are skipped)", days, mh)
                bf.run_backfill(client, days=days, meter_hours=mh, by="system", stop=self.backfill_stop)
        except Exception:  # noqa: BLE001
            log.exception("startup sync/backfill failed")
        finally:
            client.close()


runtime = Runtime()
