"""History backfill from the SCADA/historian export (`/telemetry/history/export`, NDJSON) into `telemetry`.

Newest-first in day-sized chunks: the most recent data is usable within seconds, older days keep filling in behind it
(the simulator's export runs ≈500 lines/s, so a full week of HT data takes minutes — never block startup on it).
Inserts are idempotent (ON CONFLICT DO NOTHING on (asset_id, ts)), so a repeated/partial backfill is harmless."""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, select

from app.core.db import session_scope
from app.models.assets import Asset
from app.models.telemetry import Telemetry
from app.modules.ingestion.pipeline import pipeline
from app.modules.integration import sync
from app.modules.integration.connectors.base import ExternalSystemError, RestClient, RunResult
from app.modules.telemetry import repository as repo

log = logging.getLogger("integ.backfill")
HT_TYPES = "substation,transformer,feeder,solar_pv,bess"
_lock = threading.Lock()
state: dict[str, Any] = {"running": False, "started_at": None, "finished_at": None, "chunks_total": 0, "chunks_done": 0, "chunks_skipped": 0, "rows": 0,
                         "lines": 0, "error": None, "range": None, "last_chunk": None}


def _chunks(frm: datetime, to: datetime, step: timedelta) -> list[tuple[datetime, datetime]]:
    out, end = [], to
    while end > frm:
        start = max(frm, end - step)
        out.append((start, end))
        end = start
    return out  # newest first


HT_ASSET_TYPES = ("substation", "power_transformer", "feeder", "distribution_transformer", "solar_pv", "bess")


def chunk_complete(db, asset_types: tuple[str, ...], a: datetime, b: datetime, n_assets: int, step_min: int, ratio: float = 0.95) -> bool:
    """True when [a, b) already holds ≥ `ratio` of the rows a complete chunk would contain (n_assets × slots) → resume support."""
    if n_assets <= 0:
        return False
    expected = n_assets * max(1, int((b - a).total_seconds() // (step_min * 60)))
    have = db.scalar(select(func.count()).select_from(Telemetry).where(Telemetry.asset_type.in_(asset_types), Telemetry.ts >= a, Telemetry.ts < b)) or 0
    return have >= ratio * expected


def _iso(d: datetime) -> str:
    return d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def run_backfill(client: RestClient, *, days: float = 3, meter_hours: float = 24, connector_key: str = "sim-scada-rest", by: str | None = "system",
                 chunk_hours: float = 24, batch: int = 4000, stop: threading.Event | None = None) -> RunResult:
    if not _lock.acquire(blocking=False):
        return RunResult(error="a backfill is already running")
    t0 = time.perf_counter()
    try:
        with session_scope() as db:
            run = sync.begin_run(db, connector_key, "backfill", by)
            run_id = run.id
        state.update(running=True, started_at=time.time(), finished_at=None, chunks_done=0, chunks_skipped=0, rows=0, lines=0, error=None, last_chunk=None)
        cov = client.get_json("/history/coverage")
        to = datetime.fromisoformat(cov["to"].replace("Z", "+00:00"))
        frm = max(datetime.fromisoformat(cov["from"].replace("Z", "+00:00")), to - timedelta(days=days))
        jobs: list[tuple[str, str, datetime, datetime]] = [(HT_TYPES, "15m", a, b) for a, b in _chunks(frm, to, timedelta(hours=chunk_hours))]
        if meter_hours > 0:
            mfrm = max(frm, to - timedelta(hours=meter_hours))
            jobs += [("smart_meter", "1h", a, b) for a, b in _chunks(mfrm, to, timedelta(hours=max(6, chunk_hours)))]
        state.update(chunks_total=len(jobs), range=[_iso(frm), _iso(to)])
        lines = rows = 0
        pipeline.reset_decimation()
        with session_scope() as db:
            n_ht = db.scalar(select(func.count()).select_from(Asset).where(Asset.asset_type.in_(HT_ASSET_TYPES), Asset.deleted_at.is_(None))) or 0
            n_meters = db.scalar(select(func.count()).select_from(Asset).where(Asset.asset_type == "smart_meter", Asset.deleted_at.is_(None))) or 0
        for types, res, a, b in jobs:
            if stop is not None and stop.is_set():
                break
            is_meter = types == "smart_meter"
            with session_scope() as db:
                done = chunk_complete(db, ("smart_meter",) if is_meter else HT_ASSET_TYPES, a, b, n_meters if is_meter else n_ht, 60 if is_meter else 15)
            if done:  # resumable: this window is already stored
                state.update(chunks_done=state["chunks_done"] + 1, chunks_skipped=state["chunks_skipped"] + 1, last_chunk=[_iso(a), _iso(b), types, 0])
                continue
            buf: list[tuple] = []
            n_chunk = 0
            for env in client.stream_ndjson("/telemetry/history/export", {"asset_types": types, "from": _iso(a), "to": _iso(b), "resolution": res, "format": "ndjson"}):
                env["historical"] = True
                buf.append(("telemetry", env, connector_key, "backfill"))
                n_chunk += 1
                if len(buf) >= batch:
                    rows += pipeline.process(buf, store_all=True)["rows"]
                    buf = []
                    state.update(rows=rows, lines=lines + n_chunk)
            if buf:
                rows += pipeline.process(buf, store_all=True)["rows"]
            lines += n_chunk
            state.update(chunks_done=state["chunks_done"] + 1, rows=rows, lines=lines, last_chunk=[_iso(a), _iso(b), types, n_chunk])
        with session_scope() as db:  # rollups so hourly/daily analytics work immediately
            repo.rollup(db, "hourly", frm, to, commit=False)
            repo.rollup(db, "daily", frm, to, commit=False)
        res = RunResult(read=lines, ok=rows, detail={"range": [_iso(frm), _iso(to)], "lines": lines, "rows_inserted": rows, "chunks": len(jobs),
                                                      "duplicates_skipped": lines - rows})
        state.update(running=False, finished_at=time.time())
        with session_scope() as db:
            from app.modules.integration.models import IntegrationRun

            r = db.get(IntegrationRun, run_id)
            sync.end_run(db, r, res, t0)
        return res
    except Exception as e:  # noqa: BLE001
        log.exception("backfill failed")
        state.update(running=False, finished_at=time.time(), error=f"{type(e).__name__}: {e}")
        try:
            with session_scope() as db:
                from app.modules.integration.models import IntegrationRun

                r = db.get(IntegrationRun, run_id)
                sync.end_run(db, r, RunResult(read=state["lines"], ok=state["rows"], error=state["error"]), t0)
        except Exception:  # noqa: BLE001
            pass
        return RunResult(error=state["error"])
    finally:
        state["running"] = False
        _lock.release()
