"""Telemetry storage layer (storage only — the ingestion pipeline lives in the Integration Hub).

Public API for other modules:
    normalize_message(envelope)       contract envelope  -> flat row dict
    bulk_insert(db, rows)             idempotent insert into `telemetry` (ON CONFLICT DO NOTHING) -> inserted count
    upsert_latest(db, rows)           latest-wins upsert into `telemetry_latest` (partial messages are merged)
    latest(db, ...)                   latest values (+ staleness computed against `telemetry.stale_after_s`)
    series(db, asset_id, fields, frm, to, bucket)   bucketed time series
    compare(db, asset_ids, field, frm, to, bucket)  one field across assets
    rollup(db, 'hourly'|'daily', frm, to)           maintain telemetry_hourly / telemetry_daily
    mark_stale(db)                    refresh the persisted `stale` flag
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Sequence

from sqlalchemy import and_, func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.core import settings_service as ss
from app.core.errors import unprocessable
from app.models.assets import Asset
from app.models.telemetry import (
    BOOL_VALUE_COLUMNS, CUMULATIVE_COLUMNS, FLOAT_VALUE_COLUMNS, INT_VALUE_COLUMNS, VALUE_COLUMNS, Telemetry, TelemetryLatest,
)

RANGES = {"15m": 900, "1h": 3600, "6h": 21600, "12h": 43200, "24h": 86400, "7d": 604800, "30d": 2592000, "90d": 7776000}
BUCKETS = {"1m": 60, "5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "6h": 21600, "1d": 86400}
_INSERT_CHUNK = 1000  # rows x ~42 bound params per row must stay < 65535 (psycopg3 limit); 2000 overflowed on wide telemetry rows


# ------------------------------------------------------------------ normalisation
def parse_ts(v: Any) -> datetime:
    if isinstance(v, datetime):
        dt = v
    elif isinstance(v, (int, float)):
        dt = datetime.fromtimestamp(v, tz=timezone.utc)
    else:
        s = str(v).replace("Z", "+00:00")
        dt = datetime.fromisoformat(s)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def normalize_message(msg: dict[str, Any]) -> dict[str, Any]:
    """Envelope (docs/04 §2) → flat row. Unknown value keys go to `extra`. Raises ValueError on bad input."""
    if not msg.get("asset_id") or msg.get("ts") is None:
        raise ValueError("message requires asset_id and ts")
    values = msg.get("values") or {}
    row: dict[str, Any] = {c: None for c in VALUE_COLUMNS}
    extra: dict[str, Any] = {}
    for k, v in values.items():
        if k in FLOAT_VALUE_COLUMNS:
            row[k] = None if v is None else float(v)
        elif k in INT_VALUE_COLUMNS:
            row[k] = None if v is None else int(v)
        elif k in BOOL_VALUE_COLUMNS:
            row[k] = None if v is None else bool(v)
        else:
            extra[k] = v
    row.update(
        asset_id=str(msg["asset_id"]), ts=parse_ts(msg["ts"]), asset_type=msg.get("asset_type"),
        quality=msg.get("quality") or "good", origin=msg.get("origin") or msg.get("source") or "simulator",
        seq=msg.get("seq"), extra=extra or None,
    )
    return row


# ------------------------------------------------------------------ writes
def _row_for_insert(r: dict[str, Any], received_at: datetime) -> dict[str, Any]:
    out = {c: r.get(c) for c in VALUE_COLUMNS}
    out.update(asset_id=r["asset_id"], ts=r["ts"], asset_type=r.get("asset_type"), quality=r.get("quality"),
               origin=r.get("origin"), seq=r.get("seq"), received_at=received_at, extra=r.get("extra"))
    return out


def bulk_insert(db: Session, rows: Sequence[dict[str, Any]], commit: bool = True) -> int:
    """Idempotent: duplicates of (asset_id, ts) are ignored. Returns number of rows actually inserted."""
    if not rows:
        return 0
    now = datetime.now(timezone.utc)
    inserted = 0
    for i in range(0, len(rows), _INSERT_CHUNK):
        chunk = [_row_for_insert(r, now) for r in rows[i:i + _INSERT_CHUNK]]
        stmt = pg_insert(Telemetry).values(chunk).on_conflict_do_nothing(index_elements=["asset_id", "ts"]).returning(Telemetry.asset_id)
        inserted += len(db.execute(stmt).all())  # RETURNING → exact count (driver rowcount is unreliable for multi-row inserts)
    if commit:
        db.commit()
    return inserted


def upsert_latest(db: Session, rows: Sequence[dict[str, Any]], commit: bool = True) -> int:
    """Latest-wins by `ts`; None values in a partial message never overwrite stored values."""
    if not rows:
        return 0
    now = datetime.now(timezone.utc)
    best: dict[str, dict[str, Any]] = {}
    for r in rows:  # one row per asset per statement (ON CONFLICT cannot touch a row twice)
        cur = best.get(r["asset_id"])
        if cur is None or r["ts"] >= cur["ts"]:
            best[r["asset_id"]] = r
    data = []
    for r in best.values():
        d = _row_for_insert(r, now)
        d.pop("received_at")
        d.update(received_at=now, last_seen_at=now, stale=False)
        data.append(d)
    n = 0
    for i in range(0, len(data), _INSERT_CHUNK):
        stmt = pg_insert(TelemetryLatest).values(data[i:i + _INSERT_CHUNK])
        t, ex = TelemetryLatest.__table__.c, stmt.excluded
        set_ = {c: func.coalesce(ex[c], t[c]) for c in (*VALUE_COLUMNS, "extra", "asset_type", "quality", "origin", "seq")}
        set_.update(ts=ex.ts, received_at=ex.received_at, last_seen_at=ex.last_seen_at, stale=False)
        stmt = stmt.on_conflict_do_update(index_elements=["asset_id"], set_=set_, where=t.ts <= ex.ts).returning(TelemetryLatest.asset_id)
        n += len(db.execute(stmt).all())
    if commit:
        db.commit()
    return n


def mark_stale(db: Session, commit: bool = True) -> int:
    cutoff = datetime.now(timezone.utc) - timedelta(seconds=float(ss.get_setting("telemetry.stale_after_s", 120)))
    n = db.execute(update(TelemetryLatest).where(TelemetryLatest.last_seen_at < cutoff, TelemetryLatest.stale.is_(False)).values(stale=True)).rowcount or 0
    if commit:
        db.commit()
    return n


# ------------------------------------------------------------------ reads
def time_anchor(db: Session) -> datetime:
    """'Now' for relative ranges: the later of wall-clock and the newest telemetry timestamp (the simulator may run
    faster than real time, so its timestamps can be ahead of the wall clock)."""
    wall = datetime.now(timezone.utc)
    newest = db.scalar(select(func.max(TelemetryLatest.ts)))
    return max(wall, newest) if newest else wall


def resolve_range(db: Session, rng: str | None, frm: datetime | None, to: datetime | None, default: str = "24h") -> tuple[datetime, datetime]:
    if frm is not None:
        frm = parse_ts(frm)
        to = parse_ts(to) if to else time_anchor(db)
    else:
        rng = rng or default
        if rng not in RANGES:
            raise unprocessable(f"range must be one of {sorted(RANGES)} or provide from/to", "invalid_range")
        to = parse_ts(to) if to else time_anchor(db)
        frm = to - timedelta(seconds=RANGES[rng])
    if frm >= to:
        raise unprocessable("'from' must be earlier than 'to'", "invalid_range")
    return frm, to


def auto_bucket(frm: datetime, to: datetime) -> str:
    s = (to - frm).total_seconds()
    for limit, b in ((900, "raw"), (3600, "1m"), (21600, "5m"), (86400, "15m"), (604800, "1h"), (2764800, "6h")):
        if s <= limit:
            return b
    return "1d"


def _values(row, only_nonnull: bool = True) -> dict[str, Any]:
    out = {c: getattr(row, c) for c in VALUE_COLUMNS}
    if only_nonnull:
        out = {k: v for k, v in out.items() if v is not None}
    if getattr(row, "extra", None):
        out["extra"] = row.extra
    return out


def _item(row: TelemetryLatest, name: str | None, now: datetime, stale_after: float) -> dict[str, Any]:
    age = (now - row.last_seen_at).total_seconds() if row.last_seen_at else None
    return {
        "asset_id": row.asset_id, "asset_type": row.asset_type, "name": name, "ts": row.ts, "last_seen_at": row.last_seen_at,
        "age_s": round(age, 1) if age is not None else None, "stale": bool(row.stale or (age is not None and age > stale_after)),
        "quality": row.quality, "origin": row.origin, "seq": row.seq, "values": _values(row),
    }


def latest_for_asset(db: Session, asset_id: str) -> dict[str, Any] | None:
    row = db.get(TelemetryLatest, asset_id)
    if row is None:
        return None
    item = _item(row, None, datetime.now(timezone.utc), float(ss.get_setting("telemetry.stale_after_s", 120)))
    item.update(data_class="measured")
    return item


def latest(db: Session, *, asset_ids: Iterable[str] | None = None, asset_type: str | None = None, substation_id: str | None = None,
           feeder_id: str | None = None, scope_cond=None, limit: int = 1000) -> list[dict[str, Any]]:
    stmt = select(TelemetryLatest, Asset.name).outerjoin(Asset, and_(Asset.asset_id == TelemetryLatest.asset_id, Asset.deleted_at.is_(None)))
    if asset_ids:
        stmt = stmt.where(TelemetryLatest.asset_id.in_(list(asset_ids)))
    if asset_type:
        stmt = stmt.where(TelemetryLatest.asset_type.in_(asset_type.split(",")))
    if substation_id:
        stmt = stmt.where(Asset.substation_id == substation_id)
    if feeder_id:
        stmt = stmt.where(Asset.feeder_id == feeder_id)
    if scope_cond is not None:
        stmt = stmt.where(scope_cond)
    now = datetime.now(timezone.utc)
    stale_after = float(ss.get_setting("telemetry.stale_after_s", 120))
    rows = db.execute(stmt.order_by(TelemetryLatest.asset_id).limit(limit)).all()
    return [_item(r, name, now, stale_after) for r, name in rows]


def _bucket_expr(seconds: int):
    return func.to_timestamp(func.floor(func.extract("epoch", Telemetry.ts) / seconds) * seconds)


def _agg(col_name: str, how: str):
    col = getattr(Telemetry, col_name)
    if col_name in BOOL_VALUE_COLUMNS:
        return func.bool_and(col)
    if col_name in CUMULATIVE_COLUMNS and how == "avg":
        how = "max"
    if how == "avg":
        return func.avg(col)
    if how in ("min", "max", "sum"):
        return getattr(func, how)(col)
    raise unprocessable("agg must be one of avg,min,max,sum", "invalid_agg")


def _check_fields(fields: Sequence[str]) -> list[str]:
    bad = [f for f in fields if f not in VALUE_COLUMNS]
    if bad:
        raise unprocessable(f"Unknown telemetry field(s): {', '.join(bad)}", "unknown_field", {"allowed": list(VALUE_COLUMNS)})
    if not fields:
        raise unprocessable("fields is required", "unknown_field")
    return list(fields)


def series(db: Session, asset_id: str, fields: Sequence[str], frm: datetime, to: datetime, bucket: str = "auto",
           agg: str = "avg", minmax: bool = False, limit: int = 20000) -> dict[str, Any]:
    fields = _check_fields(fields)
    if bucket == "auto":
        bucket = auto_bucket(frm, to)
    if bucket != "raw" and bucket not in BUCKETS:
        raise unprocessable(f"bucket must be raw, auto or one of {sorted(BUCKETS)}", "invalid_bucket")
    if bucket == "raw":
        cols = [getattr(Telemetry, f) for f in fields]
        rows = db.execute(select(Telemetry.ts, *cols).where(Telemetry.asset_id == asset_id, Telemetry.ts >= frm, Telemetry.ts <= to)
                          .order_by(Telemetry.ts).limit(limit)).all()
        points = [{"ts": r[0], **{f: r[i + 1] for i, f in enumerate(fields)}} for r in rows]
    else:
        b = _bucket_expr(BUCKETS[bucket]).label("bucket")
        sel = [b]
        for f in fields:
            sel.append(_agg(f, agg).label(f))
            if minmax and f not in BOOL_VALUE_COLUMNS:
                sel += [func.min(getattr(Telemetry, f)).label(f"{f}_min"), func.max(getattr(Telemetry, f)).label(f"{f}_max")]
        rows = db.execute(select(*sel).where(Telemetry.asset_id == asset_id, Telemetry.ts >= frm, Telemetry.ts <= to)
                          .group_by(b).order_by(b).limit(limit)).mappings().all()
        def _num(v):
            return v if isinstance(v, bool) or v is None else (float(v) if isinstance(v, (int, float)) or hasattr(v, "as_tuple") else v)

        points = [{"ts": r["bucket"], **{k: _num(v) for k, v in r.items() if k != "bucket"}} for r in rows]
    return {"asset_id": asset_id, "fields": fields, "bucket": bucket, "agg": agg, "from": frm, "to": to, "count": len(points),
            "points": points, "data_class": "measured", "source": "telemetry"}


def compare(db: Session, asset_ids: Sequence[str], field: str, frm: datetime, to: datetime, bucket: str = "auto") -> dict[str, Any]:
    _check_fields([field])
    if bucket == "auto":
        bucket = auto_bucket(frm, to)
    secs = BUCKETS.get(bucket, 60) if bucket != "raw" else 60
    b = _bucket_expr(secs).label("bucket")
    agg = _agg(field, "avg").label("v")
    rows = db.execute(select(Telemetry.asset_id, b, agg).where(Telemetry.asset_id.in_(list(asset_ids)), Telemetry.ts >= frm, Telemetry.ts <= to)
                      .group_by(Telemetry.asset_id, b).order_by(Telemetry.asset_id, b)).all()
    names = dict(db.execute(select(Asset.asset_id, Asset.name).where(Asset.asset_id.in_(list(asset_ids)))).all())
    by: dict[str, list] = {a: [] for a in asset_ids}
    for aid, bt, v in rows:
        by[aid].append([bt, float(v) if v is not None else None])
    return {"field": field, "bucket": bucket if bucket != "raw" else "1m", "from": frm, "to": to,
            "series": [{"asset_id": a, "name": names.get(a), "points": by[a]} for a in asset_ids], "data_class": "measured", "source": "telemetry"}


def coverage(db: Session) -> dict[str, Any]:
    lo, hi, n = db.execute(select(func.min(Telemetry.ts), func.max(Telemetry.ts), func.count()).select_from(Telemetry)).one()
    return {"from": lo, "to": hi, "rows": n, "assets_reporting": db.scalar(select(func.count()).select_from(TelemetryLatest)) or 0}


# ------------------------------------------------------------------ rollups
_ROLLUP_TABLES = {"hourly": ("telemetry_hourly", "hour", timedelta(hours=1)), "daily": ("telemetry_daily", "day", timedelta(days=1))}
_ROLLUP_COLS = ["asset_type", "n_samples", "avg_p_kw", "max_p_kw", "min_p_kw", "avg_q_kvar", "avg_s_kva", "max_s_kva", "avg_v_pu", "min_v_pu",
                "max_v_pu", "avg_pf", "avg_i_avg_a", "max_i_avg_a", "avg_loading_pct", "max_loading_pct", "avg_temp_c", "max_temp_c",
                "avg_freq_hz", "energy_kwh_delta"]


def rollup(db: Session, unit: str, frm: datetime, to: datetime, commit: bool = True) -> int:
    """(Re)compute hourly/daily aggregates for buckets in [frm, to). Idempotent. energy_kwh_delta is the increase of the
    cumulative register across the bucket (uses the previous bucket's last value when available)."""
    if unit not in _ROLLUP_TABLES:
        raise unprocessable("unit must be hourly or daily", "invalid_unit")
    table, trunc, step = _ROLLUP_TABLES[unit]
    sql = f"""
    INSERT INTO {table} (asset_id, bucket, {', '.join(_ROLLUP_COLS)})
    SELECT asset_id, bucket, asset_type, n, avg_p, max_p, min_p, avg_q, avg_s, max_s, avg_v, min_v, max_v, avg_pf, avg_i, max_i,
           avg_l, max_l, avg_t, max_t, avg_f,
           CASE WHEN prev_max_e IS NULL THEN max_e - min_e ELSE GREATEST(max_e - prev_max_e, 0) END
    FROM (
      SELECT g.*, LAG(max_e) OVER (PARTITION BY asset_id ORDER BY bucket) AS prev_max_e FROM (
        SELECT asset_id, date_trunc('{trunc}', ts, 'UTC') AS bucket, max(asset_type) AS asset_type, count(*) AS n,
               avg(p_kw) avg_p, max(p_kw) max_p, min(p_kw) min_p, avg(q_kvar) avg_q, avg(s_kva) avg_s, max(s_kva) max_s,
               avg(v_pu) avg_v, min(v_pu) min_v, max(v_pu) max_v, avg(pf) avg_pf, avg(i_avg_a) avg_i, max(i_avg_a) max_i,
               avg(loading_pct) avg_l, max(loading_pct) max_l, avg(temp_c) avg_t, max(temp_c) max_t, avg(freq_hz) avg_f,
               max(energy_kwh) max_e, min(energy_kwh) min_e
        FROM telemetry WHERE ts >= :frm_ext AND ts < :to GROUP BY asset_id, date_trunc('{trunc}', ts, 'UTC')
      ) g
    ) w WHERE bucket >= date_trunc('{trunc}', CAST(:frm AS timestamptz), 'UTC')
    ON CONFLICT (asset_id, bucket) DO UPDATE SET {', '.join(f'{c}=EXCLUDED.{c}' for c in _ROLLUP_COLS)}
    """
    res = db.execute(text(sql), {"frm": frm, "frm_ext": frm - step, "to": to})
    if commit:
        db.commit()
    return res.rowcount or 0
