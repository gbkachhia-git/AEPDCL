"""Telemetry / event / alarm ingestion pipeline (docs/04 envelope → `telemetry`, `telemetry_latest`, bus, WebSocket).

Producers (MQTT subscriber, REST poller, WS client, generic ingest API, backfill) call `pipeline.submit(...)`
(fast, non-blocking: validation of the envelope, duplicate detection by msg_id + sequence tracking, bounded queue).
One writer thread drains the queue in batches → mapping → validation → decimation → DB → bus → WebSocket.

Guarantees
  * duplicates (same msg_id, or an already-seen global `seq`) are dropped and counted;
  * gaps in the global `seq` are detected (after a reorder-tolerance lag) and counted;
  * `telemetry_latest` is upserted for EVERY accepted message; history rows in `telemetry` follow the store-interval
    policy (`ingest.store_interval_s.ht` / `.meter`, docs/05 §5) unless the message is historical (backfill: store all);
  * a bad record never stops the stream: it is counted and (rate-limited) written to the dead-letter table.
"""
from __future__ import annotations

import logging
import math
import queue
import threading
import time
from collections import OrderedDict, deque
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import or_, select

from app.core import settings_service as ss
from app.core.bus import bus
from app.core.db import session_scope
from app.core.ws_hub import hub
from app.models.assets import Asset, AssetConnection
from app.modules.ingestion.stats import stats
from app.modules.integration import mapping
from app.modules.integration.models import ExternalAlarm, ExternalEvent, IntegrationDeadLetter
from app.modules.telemetry import repository as repo

log = logging.getLogger("integ.pipeline")

SWITCH_TYPES = {"circuit_breaker", "isolator", "switch"}
# plausibility ranges: outside → quality 'suspect' + `invalid` counter (value is kept, flagged in extra.validation)
RANGES: dict[str, tuple[float, float]] = {
    "v_pu": (0.0, 2.0), "v_ll_kv": (0.0, 500.0), "v_hv_kv": (0.0, 500.0), "freq_hz": (0.0, 70.0), "pf": (-1.0001, 1.0001),
    "loading_pct": (0.0, 1000.0), "soc_pct": (-0.01, 100.01), "availability_pct": (-0.01, 100.01),
    "temp_c": (-60.0, 300.0), "winding_temp_c": (-60.0, 400.0), "thd_v_pct": (0.0, 100.0), "thd_i_pct": (0.0, 400.0),
    "irradiance_wm2": (0.0, 1600.0), "i_avg_a": (0.0, 1e6), "v_r": (0.0, 1e6), "v_y": (0.0, 1e6), "v_b": (0.0, 1e6),
}
DL_PER_MINUTE = 120  # dead-letter write cap (the counters still count everything)


# ---------------------------------------------------------------- sequence tracking
class SeqTracker:
    """Gap / duplicate / late detection on the simulator's GLOBAL monotonically increasing `seq`.

    MQTT delivers different topics over independent flows, so seq can arrive slightly out of order; a gap is only
    declared once `lag` newer sequence numbers have been seen. All seq <= `base` are resolved."""

    def __init__(self, lag: int = 3000, restart_jump: int = 20000, on_gap=None, on_restart=None) -> None:
        self.lag, self.restart_jump = lag, restart_jump
        self.on_gap = on_gap or (lambda n: None)
        self.on_restart = on_restart or (lambda: None)
        self.recent_max = 50_000  # remembered sequence numbers (so a re-delivered seq is a duplicate even after compaction)
        self._recent: set[int] = set()
        self._order: deque[int] = deque()
        self.base: int | None = None
        self.max_seq: int = 0
        self.seen: set[int] = set()
        self.gaps = 0
        self.restarts = 0
        self.lock = threading.Lock()

    def _remember(self, seq: int) -> None:
        self._recent.add(seq)
        self._order.append(seq)
        if len(self._order) > self.recent_max:
            self._recent.discard(self._order.popleft())

    def observe(self, seq: int, retained: bool = False) -> str:
        with self.lock:
            if self.base is None:
                if retained:
                    return "late"  # a retained status message carries an OLD seq: never start tracking from it (would fake a huge gap)
                self.base, self.max_seq = seq - 1, seq
            if seq in self._recent:
                return "duplicate"
            self._remember(seq)
            if seq <= self.base:
                if retained or seq >= self.base - self.restart_jump:
                    return "late"
                self.restarts += 1  # sequence went far backwards: simulator regenerated / restarted
                self.on_restart()
                self.base, self.max_seq = seq - 1, seq
                self.seen.clear()
                self._recent.clear()
                self._order.clear()
                self._remember(seq)
            elif seq in self.seen:
                return "duplicate"
            self.seen.add(seq)
            self.max_seq = max(self.max_seq, seq)
            self._advance()
            return "new"

    def _advance(self) -> None:
        assert self.base is not None
        while self.base + 1 in self.seen:
            self.base += 1
            self.seen.discard(self.base)
        target = self.max_seq - self.lag
        if target > self.base:
            declared = 0
            for s in range(self.base + 1, target + 1):
                if s in self.seen:
                    self.seen.discard(s)
                else:
                    declared += 1
            self.gaps += declared
            if declared:
                self.on_gap(declared)
            self.base = target
            while self.base + 1 in self.seen:
                self.base += 1
                self.seen.discard(self.base)

    def finalize(self) -> int:
        """Declare every still-missing seq below max_seq as a gap (tests / shutdown)."""
        with self.lock:
            if self.base is None:
                return self.gaps
            declared = 0
            for s in range(self.base + 1, self.max_seq + 1):
                if s in self.seen:
                    self.seen.discard(s)
                else:
                    declared += 1
            self.gaps += declared
            if declared:
                self.on_gap(declared)
            self.base = self.max_seq
            return self.gaps


# ---------------------------------------------------------------- helpers
def _parse_dt(v: Any) -> datetime:
    return repo.parse_ts(v)


def _clean_values(values: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Drop NaN/inf/non-numeric in numeric columns; return flags for implausible ranges."""
    flags: list[str] = []
    out: dict[str, Any] = {}
    for k, v in values.items():
        if k in repo.FLOAT_VALUE_COLUMNS or k in repo.INT_VALUE_COLUMNS:
            if v is None:
                out[k] = None
                continue
            try:
                f = float(v)
            except (TypeError, ValueError):
                flags.append(f"{k}:non_numeric")
                out[k] = None
                continue
            if math.isnan(f) or math.isinf(f):
                flags.append(f"{k}:nan")
                out[k] = None
                continue
            rng = RANGES.get(k)
            if rng and not (rng[0] <= f <= rng[1]):
                flags.append(f"{k}:out_of_range")
            out[k] = v
        else:
            out[k] = v
    return out, flags


class IngestPipeline:
    def __init__(self, queue_max: int = 100_000, seq_lag: int = 3000) -> None:
        self.q: queue.Queue = queue.Queue(maxsize=queue_max)
        self.seq = SeqTracker(lag=seq_lag, on_gap=lambda n: stats.inc("gaps", n), on_restart=lambda: stats.inc("restarts", 1))
        self._ids: OrderedDict[str, None] = OrderedDict()
        self._ids_max = 100_000
        self._id_lock = threading.Lock()
        # messages received per streaming connector since the last flush (the MQTT hub does not touch the connector row per message;
        # the integration scheduler drains this every 10 s so the dashboard shows the live feed's real records_in / last_success)
        self._conn_in: dict[str, int] = {}
        self._conn_lock = threading.Lock()
        self._last_stored: dict[str, datetime] = {}
        self._dl_window: list[float] = []
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self.ws_enabled = True
        self.store_ht_s = 60.0
        self.store_meter_s = 900.0
        self._cfg_at = 0.0
        stats.queue_depth_fn = self.q.qsize

    # ---- config
    def _refresh_cfg(self) -> None:
        if time.monotonic() - self._cfg_at < 5:
            return
        self._cfg_at = time.monotonic()
        try:
            self.store_ht_s = float(ss.get_setting("ingest.store_interval_s.ht", 60))
            self.store_meter_s = float(ss.get_setting("ingest.store_interval_s.meter", 900))
        except Exception:  # noqa: BLE001
            pass

    # ---- producer side
    def drain_connector_counts(self) -> dict[str, int]:
        """Return and reset the per-connector received counts of streaming (MQTT) sources."""
        with self._conn_lock:
            out, self._conn_in = self._conn_in, {}
        return out

    def submit(self, msg: Any, source: str = "mqtt", connector_key: str | None = None, kind: str = "telemetry") -> bool:
        """Fast path. Returns True when accepted into the queue."""
        stats.inc("received", 1, source, (msg or {}).get("asset_type") if isinstance(msg, dict) and kind == "telemetry" else None)
        if source == "mqtt" and connector_key:  # REST pollers count their own batches; MQTT is counted here
            with self._conn_lock:
                self._conn_in[connector_key] = self._conn_in.get(connector_key, 0) + 1
        if not isinstance(msg, dict) or (kind == "telemetry" and (not msg.get("asset_id") or msg.get("ts") is None or not isinstance(msg.get("values", {}), dict))):
            stats.inc("failed", 1, source)
            self._dead_letter(connector_key, "scada", kind, "malformed message: requires asset_id, ts, values{}", msg)
            return False
        if kind == "telemetry":
            mid = msg.get("msg_id")
            if mid:
                with self._id_lock:
                    if mid in self._ids:
                        stats.inc("duplicates", 1, source)
                        return False
                    self._ids[mid] = None
                    if len(self._ids) > self._ids_max:
                        self._ids.popitem(last=False)
            seq = msg.get("seq")
            if isinstance(seq, int) and seq > 0 and not msg.get("historical"):
                verdict = self.seq.observe(seq, bool(msg.get("retained")))
                if verdict == "duplicate":
                    stats.inc("duplicates", 1, source)
                    return False
                if verdict == "late":
                    stats.inc("late", 1, source)
        try:
            self.q.put_nowait((kind, msg, connector_key, source))
        except queue.Full:
            stats.inc("dropped", 1, source)
            return False
        return True

    def submit_batch(self, msgs: list[dict], source: str, connector_key: str | None = None) -> int:
        return sum(1 for m in msgs if self.submit(m, source, connector_key))

    # ---- lifecycle
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="ingest-writer", daemon=True)
        self._thread.start()

    def stop(self, drain_s: float = 3.0) -> None:
        end = time.time() + drain_s
        while not self.q.empty() and time.time() < end:
            time.sleep(0.05)
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)

    def flush(self, timeout_s: float = 10.0) -> bool:
        """Wait until the queue is drained AND the in-flight batch is written (tests)."""
        end = time.time() + timeout_s
        while time.time() < end:
            if self.q.empty() and not self._busy:
                return True
            time.sleep(0.02)
        return False

    _busy = False

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                first = self.q.get(timeout=0.5)
            except queue.Empty:
                continue
            self._busy = True
            batch = [first]
            t_end = time.monotonic() + 0.25  # micro-batching window
            while len(batch) < 4000 and time.monotonic() < t_end:
                try:
                    batch.append(self.q.get(timeout=max(0.0, t_end - time.monotonic())))
                except queue.Empty:
                    break
            try:
                self.process(batch)
            except Exception as e:  # noqa: BLE001 — the writer must survive anything
                log.exception("ingest batch failed")
                stats.inc("failed", len(batch))
                stats.set_error(f"{type(e).__name__}: {e}")
            finally:
                self._busy = False

    # ---- consumer side
    def process(self, items: list[tuple[str, dict, str | None, str]], *, store_all: bool = False, apply_mapping: bool = True) -> dict[str, int]:
        """Synchronous processing of a batch of queue items. Used by the writer thread and directly by the generic ingest
        API / backfill (store_all=True persists every row regardless of the decimation policy). `apply_mapping=False` for
        records that were already mapped by the caller (generic ingest API, CSV import)."""
        self._refresh_cfg()
        tel: list[tuple[dict, str | None, str]] = []
        switches: list[dict] = []
        events: list[dict] = []
        alarms: list[dict] = []
        for kind, msg, ck, src in items:
            if kind == "event":
                events.append(msg)
            elif kind == "alarm":
                alarms.append(msg)
            elif msg.get("asset_type") in SWITCH_TYPES and "state" in (msg.get("values") or {}):
                switches.append(msg)
            else:
                tel.append((msg, ck, src))
        res = {"rows": 0, "latest": 0, "failed": 0, "invalid": 0}
        rows_latest: list[dict] = []
        rows_store: list[dict] = []
        for msg, ck, src in tel:
            try:
                rules = mapping.rule_cache.get("telemetry", ck) if (ck and apply_mapping) else []
                if rules:
                    msg, errs = mapping.apply_rules(rules, msg)
                    if errs:
                        raise ValueError("; ".join(errs[:3]))
                vals, flags = _clean_values(msg.get("values") or {})
                m2 = {**msg, "values": vals}
                row = repo.normalize_message(m2)
                if flags:
                    row["quality"] = "suspect" if (row.get("quality") or "good") == "good" else row["quality"]
                    row["extra"] = {**(row.get("extra") or {}), "validation": flags}
                    stats.inc("invalid", 1, src)
                    res["invalid"] += 1
                row["_historical"] = bool(msg.get("historical"))
                rows_latest.append(row)
                if store_all or row["_historical"] or self._should_store(row):
                    rows_store.append(row)
            except Exception as e:  # noqa: BLE001 — per-record failure
                stats.inc("failed", 1, src)
                res["failed"] += 1
                self._dead_letter(ck, "scada", "telemetry", f"{type(e).__name__}: {e}", msg)
        if rows_latest or switches or events or alarms:
            try:
                with session_scope() as db:
                    if rows_store:
                        res["rows"] = repo.bulk_insert(db, rows_store, commit=False)
                    live = [r for r in rows_latest if not r["_historical"]]
                    if live:
                        res["latest"] = repo.upsert_latest(db, live, commit=False)
                    sw = self._apply_switches(db, switches) if switches else []
                    ev_out = self._store_events(db, events) if events else []
                    al_out = self._store_alarms(db, alarms) if alarms else []
            except Exception as e:  # noqa: BLE001
                stats.inc("failed", len(rows_latest) + len(switches) + len(events) + len(alarms))
                stats.set_error(f"{type(e).__name__}: {e}")
                self._dead_letter(None, "scada", "batch", f"database write failed: {type(e).__name__}: {e}", {"sample": [m for _, m, _, _ in items[:3]]})
                raise
            stats.inc("stored_rows", res["rows"])
            stats.inc("historical_rows", sum(1 for r in rows_store if r["_historical"]))
            stats.inc("latest_upserts", res["latest"])
            stats.inc("batches", 1)
            live_rows = [r for r in rows_latest if not r.get("_historical")]
            for r in rows_latest:  # rows_store holds the same dict objects
                r.pop("_historical", None)
            if live_rows:
                bus.publish("telemetry.batch", live_rows)
                if self.ws_enabled:
                    self._ws(live_rows)
            for s in sw:
                bus.publish("topology.changed", {"reason": "switch_state", "asset_ids": [s["asset_id"]], "state": s["state"]})
                hub.publish("topology", {"type": "switch_state", "asset_id": s["asset_id"], "state": s["state"], "source": "scada"})
            for e in ev_out:
                bus.publish("source.event", e)
                hub.publish("events", {"type": "event", "event": e})
            for a in al_out:
                bus.publish("source.alarm", a)
                hub.publish("events", {"type": "alarm", "alarm": a})
        return res

    # ---- policy / helpers
    def _should_store(self, row: dict) -> bool:
        aid, ts = row["asset_id"], row["ts"]
        interval = self.store_meter_s if row.get("asset_type") == "smart_meter" else self.store_ht_s
        last = self._last_stored.get(aid)
        if last is None or (ts - last).total_seconds() >= interval or ts < last:
            self._last_stored[aid] = ts
            return True
        return False

    def reset_decimation(self) -> None:
        self._last_stored.clear()

    @staticmethod
    def _ws(rows: list[dict]) -> None:
        for r in rows:
            vals = {k: v for k, v in r.items() if k in repo.VALUE_COLUMNS and v is not None}
            if r.get("extra"):
                vals["_extra"] = r["extra"]
            hub.publish("telemetry", {"asset_id": r["asset_id"], "asset_type": r.get("asset_type"), "ts": r["ts"].isoformat(),
                                      "values": vals, "quality": r.get("quality"), "origin": r.get("origin")})

    def _apply_switches(self, db, msgs: list[dict]) -> list[dict]:
        """Mirror live switch status into the network model (assets.switch_state + incident edge states)."""
        changed: list[dict] = []
        latest: dict[str, dict] = {}
        for m in msgs:  # keep only the newest per switch
            cur = latest.get(m["asset_id"])
            if cur is None or _parse_dt(m["ts"]) >= _parse_dt(cur["ts"]):
                latest[m["asset_id"]] = m
        for aid, m in latest.items():
            st = (m["values"].get("state") or "").lower()
            if st not in ("open", "closed"):
                continue
            a = db.scalar(select(Asset).where(Asset.asset_id == aid, Asset.deleted_at.is_(None)))
            if a is None:
                continue
            attrs = dict(a.attrs or {})
            trip = bool(m["values"].get("trip"))
            if a.switch_state == st and bool(attrs.get("trip")) == trip:
                continue
            a.switch_state = st
            if trip != bool(attrs.get("trip")):
                attrs["trip"] = trip
                a.attrs = attrs
            for e in db.scalars(select(AssetConnection).where(or_(AssetConnection.from_asset_id == aid, AssetConnection.to_asset_id == aid))):
                if e.connection_type in ("switch", "tie"):
                    e.state = st
            changed.append({"asset_id": aid, "state": st, "trip": trip})
        stats.inc("switch_updates", len(changed))
        return changed

    def _store_events(self, db, msgs: list[dict]) -> list[dict]:
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        out = []
        for m in msgs:
            eid = m.get("event_id")
            if eid is None:
                continue
            src = m.get("source") or "SCADA"
            vals = dict(source=src, event_id=int(eid), ts=_parse_dt(m.get("ts")), type=str(m.get("type") or "event"), severity=m.get("severity"),
                        asset_id=m.get("asset_id"), asset_type=m.get("asset_type"), title=(m.get("title") or "")[:300], details=m.get("details"))
            # ON CONFLICT DO NOTHING: identical events inside one batch / re-delivered by a second transport are stored once
            inserted = db.execute(pg_insert(ExternalEvent).values(**vals).on_conflict_do_nothing(index_elements=["source", "event_id"])
                                  .returning(ExternalEvent.id)).first()
            if inserted is None:
                continue
            out.append({"source": src, "event_id": int(eid), "ts": vals["ts"].isoformat(), "type": vals["type"], "severity": vals["severity"],
                        "asset_id": vals["asset_id"], "asset_type": vals["asset_type"], "title": vals["title"], "details": vals["details"]})
        stats.inc("events", len(out))
        return out

    def _store_alarms(self, db, msgs: list[dict]) -> list[dict]:
        out = []
        for m in msgs:
            aid = m.get("alarm_id")
            if aid is None:
                continue
            src = m.get("source") or "SCADA"
            row = db.scalar(select(ExternalAlarm).where(ExternalAlarm.source == src, ExternalAlarm.alarm_id == int(aid)))
            raised = _parse_dt(m.get("raised_at") or m.get("ts"))
            cleared = _parse_dt(m["cleared_at"]) if m.get("cleared_at") else None
            if row is None:
                row = ExternalAlarm(source=src, alarm_id=int(aid), raised_at=raised, state=m.get("state") or "active", type=str(m.get("type") or "alarm"))
                db.add(row)
                db.flush()  # autoflush is off: make a raise+clear for the same alarm inside one batch find the row
            row.cleared_at, row.state = cleared, m.get("state") or ("cleared" if cleared else "active")
            row.asset_id, row.asset_type, row.severity = m.get("asset_id"), m.get("asset_type"), m.get("severity")
            row.value, row.threshold, row.unit, row.message = m.get("value"), m.get("threshold"), m.get("unit"), m.get("message")
            row.acked = bool(m.get("acked"))
            out.append({"source": src, "alarm_id": int(aid), "raised_at": raised.isoformat(), "cleared_at": cleared.isoformat() if cleared else None,
                        "state": row.state, "asset_id": row.asset_id, "asset_type": row.asset_type, "type": row.type,
                        "severity": row.severity, "value": row.value, "threshold": row.threshold, "unit": row.unit,
                        "message": row.message, "acked": row.acked})
        stats.inc("alarms", len(out))
        return out

    def _dead_letter(self, connector_key: str | None, system: str | None, entity: str, reason: str, payload: Any) -> None:
        now = time.time()
        self._dl_window = [t for t in self._dl_window if now - t < 60]
        if len(self._dl_window) >= DL_PER_MINUTE:
            return
        self._dl_window.append(now)
        try:
            with session_scope() as db:
                db.add(IntegrationDeadLetter(connector_key=connector_key, system=system, entity=entity, reason=reason[:2000],
                                             payload=_jsonable(payload)))
        except Exception:  # noqa: BLE001
            log.exception("dead-letter write failed")


def _jsonable(o: Any) -> Any:
    import json

    try:
        return json.loads(json.dumps(o, default=str))
    except Exception:  # noqa: BLE001
        return {"repr": repr(o)[:2000]}


pipeline = IngestPipeline()
