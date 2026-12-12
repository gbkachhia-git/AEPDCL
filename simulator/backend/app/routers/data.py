"""Telemetry (latest / stream / history / export), events and alarms."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from .. import models as m
from ..db import get_db, get_engine
from ..envelopes import SOURCE, iso_ms, iso_sec
from ..models import BOOL_COLS, VALUE_COLS
from ..publishers.ring import dumps
from ..runtime import alarm_public, event_public, runtime as rt
from ..security import Principal, require

router = APIRouter()
ALLOWED = set(VALUE_COLS) | set(BOOL_COLS)
REG_COLS = {"energy_kwh", "energy_kvarh", "energy_export_kwh", "energy_charged_kwh"}
SWITCH_TYPES = {"circuit_breaker", "isolator", "switch", "capacitor_bank"}
IST = "+05:30"


def _parse_ts(s: str | None, default: datetime | None = None) -> datetime | None:
    if not s:
        return default
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(422, f"invalid timestamp '{s}' (ISO-8601 expected)")
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


# ---------------------------------------------------------------------------------------- latest / stream
@router.get("/telemetry/latest", tags=["telemetry"])
def telemetry_latest(asset_type: str | None = None, asset_id: str | None = None, substation_id: str | None = None, feeder_id: str | None = None,
                     _: Principal = Depends(require("read"))):
    g = rt.grid
    items = []
    types = {t.strip() for t in asset_type.split(",")} if asset_type else None
    for aid, env in rt.latest.items():
        at = env["asset_type"]
        if types and at not in types:
            continue
        if not types and at in SWITCH_TYPES:
            continue
        if asset_id and aid != asset_id:
            continue
        if g and (substation_id or feeder_id):
            meta = g.asset_meta.get(aid)
            if not meta:
                continue
            if substation_id and meta[1] != substation_id and aid != substation_id:
                continue
            if feeder_id and meta[2] != feeder_id and aid != feeder_id:
                continue
        items.append(env)
    return {"items": items, "as_of_seq": rt.seq}


@router.get("/telemetry/stream", tags=["telemetry"])
def telemetry_stream(after_seq: int = 0, limit: int = Query(1000, ge=1, le=5000), asset_type: str | None = None, _: Principal = Depends(require("read"))):
    items, nxt, trunc = rt.ring.after(after_seq, limit, asset_type)
    return {"items": items, "next_seq": nxt, "truncated": trunc}


# ---------------------------------------------------------------------------------------- history
def _base_res(asset_type: str | None) -> str:
    return "1h" if asset_type == "smart_meter" else "15m"


@router.get("/telemetry/history", tags=["telemetry"])
def telemetry_history(asset_id: str = Query(...), from_: str | None = Query(None, alias="from"), to: str | None = None, resolution: str = "15m",
                      fields: str | None = None, limit: int = Query(20000, ge=1, le=100000), db: Session = Depends(get_db),
                      _: Principal = Depends(require("read"))):
    if resolution not in ("raw", "5m", "15m", "1h", "1d"):
        raise HTTPException(422, "resolution must be raw|5m|15m|1h|1d")
    a = db.get(m.Asset, asset_id)
    if not a:
        raise HTTPException(404, f"asset {asset_id} not found")
    cols = [c.strip() for c in fields.split(",")] if fields else None
    if cols:
        bad = [c for c in cols if c not in ALLOWED]
        if bad:
            raise HTTPException(422, f"unknown field(s): {', '.join(bad)}")
    max_ts = db.execute(text("SELECT max(ts) FROM telemetry_history WHERE asset_id=:a"), {"a": asset_id}).scalar()
    t_to = _parse_ts(to, max_ts or datetime.now(timezone.utc))
    t_from = _parse_ts(from_, t_to - timedelta(hours=24))
    base = _base_res(a.asset_type)
    actual = resolution
    if resolution in ("raw", "5m", "15m"):
        actual = base if resolution != "raw" else "raw"
    sel_cols = cols or [c for c in VALUE_COLS + BOOL_COLS]
    if actual in ("raw", "15m") or (actual == "1h" and base == "1h"):
        q = text(f"SELECT ts, {', '.join(sel_cols)} FROM telemetry_history WHERE asset_id=:a AND ts>=:f AND ts<=:t ORDER BY ts LIMIT :l")
        rows = db.execute(q, {"a": asset_id, "f": t_from, "t": t_to, "l": limit}).mappings().all()
        points = [{"ts": iso_sec(r["ts"].timestamp()), **{k: v for k, v in r.items() if k != "ts" and v is not None}} for r in rows]
        if actual == "raw":  # extend with buffered live ticks newer than the stored history
            last = rows[-1]["ts"].timestamp() if rows else 0
            for e in rt.ring.for_asset(asset_id, 3000):
                ts = datetime.fromisoformat(e["ts"].replace("Z", "+00:00")).timestamp()
                if ts > last and t_from.timestamp() <= ts <= t_to.timestamp():
                    pts = {"ts": e["ts"], **{k: v for k, v in e["values"].items() if (not cols or k in cols) and isinstance(v, (int, float, bool))}}
                    points.append(pts)
    else:
        interval, origin = ("1 hour", "2000-01-01 00:00:00+00") if actual == "1h" else ("1 day", f"2000-01-01 00:00:00{IST}")
        aggs = ", ".join(f"{'max' if c in REG_COLS else 'avg'}({c}) AS {c}" for c in sel_cols if c not in BOOL_COLS)
        q = text(f"SELECT date_bin(CAST(:iv AS interval), ts, TIMESTAMPTZ '{origin}') AS ts, {aggs} FROM telemetry_history "
                 "WHERE asset_id=:a AND ts>=:f AND ts<=:t GROUP BY 1 ORDER BY 1 LIMIT :l")
        rows = db.execute(q, {"iv": interval, "a": asset_id, "f": t_from, "t": t_to, "l": limit}).mappings().all()
        points = [{"ts": iso_sec(r["ts"].timestamp()), **{k: (round(v, 5) if isinstance(v, float) else v) for k, v in r.items() if k != "ts" and v is not None}} for r in rows]
    return {"asset_id": asset_id, "asset_type": a.asset_type, "resolution": actual, "requested_resolution": resolution, "from": iso_sec(t_from.timestamp()),
            "to": iso_sec(t_to.timestamp()), "count": len(points), "points": points}


@router.get("/telemetry/history/export", tags=["telemetry"])
def telemetry_export(asset_types: str = "feeder,transformer,substation", from_: str | None = Query(None, alias="from"), to: str | None = None,
                     resolution: str = "15m", format: str = "ndjson", _: Principal = Depends(require("read"))):
    if format != "ndjson":
        raise HTTPException(422, "only format=ndjson is supported")
    if resolution not in ("15m", "1h", "1d"):
        raise HTTPException(422, "resolution must be 15m|1h|1d")
    alias = {"transformer": ["power_transformer", "distribution_transformer"], "meter": ["smart_meter"], "solar": ["solar_pv"], "der": ["solar_pv", "bess"]}
    types: list[str] = []
    for t in (x.strip() for x in asset_types.split(",") if x.strip()):
        types += alias.get(t, [t])
    with get_engine().connect() as c:
        mx = c.execute(text("SELECT max(ts), min(ts) FROM telemetry_history")).one()
    if mx[0] is None:
        raise HTTPException(404, "no history available (POST /history/generate)")
    t_to = _parse_ts(to, mx[0])
    t_from = _parse_ts(from_, max(mx[1], t_to - timedelta(days=1)))

    # Performance: the `values` JSON object, the ISO timestamp and the deterministic msg_id are all built INSIDE PostgreSQL (to_jsonb / to_char / md5),
    # rows are streamed through a server-side cursor in large batches and the NDJSON lines are assembled by plain string formatting — no per-row
    # dict/ORM mapping, no JSON encoding in Python.
    ts_sql = "to_char({c} AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS\"Z\"')"

    def gen():
        raw = get_engine().raw_connection()
        try:
            conn = raw.driver_connection
            meters = "smart_meter" in types
            ht = [t for t in types if t != "smart_meter"]
            parts = []
            if ht:
                parts.append((ht, resolution if resolution != "15m" else "raw"))
            if meters:
                parts.append((["smart_meter"], "raw" if resolution in ("15m", "1h") else "1d"))
            now = iso_ms(datetime.now(timezone.utc).timestamp())
            for tlist, res in parts:
                if res == "raw":
                    sql = (f"SELECT h.asset_id, h.asset_type, {ts_sql.format(c='h.ts')}, md5(h.asset_id || '|' || h.ts::text)::uuid::text, "
                           "jsonb_strip_nulls(to_jsonb(h) - ARRAY['asset_id','ts','asset_type','quality','extra'])::text "
                           "FROM telemetry_history h WHERE h.asset_type = ANY(%(ty)s) AND h.ts >= %(f)s AND h.ts <= %(t)s ORDER BY h.ts, h.asset_id")
                    params = {"ty": tlist, "f": t_from, "t": t_to}
                else:
                    interval = "1 hour" if res == "1h" else "1 day"
                    origin = "2000-01-01 00:00:00+00" if res == "1h" else f"2000-01-01 00:00:00{IST}"
                    aggs = ", ".join(f"round({'max' if col in REG_COLS else 'avg'}({col})::numeric, {3 if col in REG_COLS else 5}) AS {col}" for col in VALUE_COLS)
                    sql = (f"SELECT g.asset_id, g.asset_type, {ts_sql.format(c='g.ts')}, md5(g.asset_id || '|' || g.ts::text)::uuid::text, "
                           "jsonb_strip_nulls(to_jsonb(g) - ARRAY['asset_id','ts','asset_type'])::text FROM ("
                           f"SELECT asset_id, asset_type, date_bin(%(iv)s::interval, ts, TIMESTAMPTZ '{origin}') AS ts, {aggs} FROM telemetry_history "
                           "WHERE asset_type = ANY(%(ty)s) AND ts >= %(f)s AND ts <= %(t)s GROUP BY asset_id, asset_type, 3) g ORDER BY g.ts, g.asset_id")
                    params = {"iv": interval, "ty": tlist, "f": t_from, "t": t_to}
                with conn.cursor(name=f"exp_{uuid.uuid4().hex[:10]}") as cur:
                    cur.itersize = 20000
                    cur.execute(sql, params)
                    buf: list[str] = []
                    for aid, atype, ts, mid, vals in cur:
                        buf.append(f'{{"msg_id":"{mid}","seq":0,"ts":"{ts}","emitted_at":"{now}","source":"{SOURCE.get(atype, "SIM-SCADA")}","asset_id":"{aid}",'
                                   f'"asset_type":"{atype}","quality":"good","retained":false,"historical":true,"values":{vals}}}\n')
                        if len(buf) >= 5000:
                            yield "".join(buf)
                            buf = []
                    if buf:
                        yield "".join(buf)
        finally:
            raw.close()

    return StreamingResponse(gen(), media_type="application/x-ndjson")


# ---------------------------------------------------------------------------------------- events & alarms
@router.get("/events", tags=["events"])
def events(since_id: int | None = None, type: str | None = None, asset_id: str | None = None, severity: str | None = None,
           limit: int = Query(100, ge=1, le=1000), order: str | None = None, db: Session = Depends(get_db), _: Principal = Depends(require("read"))):
    stmt = select(m.SimEvent)
    if type:
        stmt = stmt.where(m.SimEvent.type.in_([t.strip() for t in type.split(",")]))
    if asset_id:
        stmt = stmt.where(m.SimEvent.asset_id == asset_id)
    if severity:
        stmt = stmt.where(m.SimEvent.severity == severity)
    asc = (order == "asc") or (since_id is not None and order != "desc")
    if since_id is not None:
        stmt = stmt.where(m.SimEvent.event_id > since_id)
    stmt = stmt.order_by(m.SimEvent.event_id.asc() if asc else m.SimEvent.event_id.desc()).limit(limit)
    rows = db.execute(stmt).scalars().all()
    items = [event_public(r) for r in rows]
    nxt = max([i["event_id"] for i in items], default=since_id or 0)
    return {"items": items, "next_since_id": nxt}


@router.get("/alarms", tags=["events"])
def alarms(state: str = "active", severity: str | None = None, asset_id: str | None = None, type: str | None = None, since_id: int | None = None,
           limit: int = Query(200, ge=1, le=1000), db: Session = Depends(get_db), _: Principal = Depends(require("read"))):
    if state not in ("active", "cleared", "all"):
        raise HTTPException(422, "state must be active|cleared|all")
    stmt = select(m.Alarm)
    if state != "all":
        stmt = stmt.where(m.Alarm.state == state)
    if severity:
        stmt = stmt.where(m.Alarm.severity == severity)
    if asset_id:
        stmt = stmt.where(m.Alarm.asset_id == asset_id)
    if type:
        stmt = stmt.where(m.Alarm.type == type)
    if since_id is not None:
        stmt = stmt.where(m.Alarm.alarm_id > since_id)
    rows = db.execute(stmt.order_by(m.Alarm.alarm_id.desc()).limit(limit)).scalars().all()
    return {"items": [alarm_public(r) for r in rows], "next_since_id": max([r.alarm_id for r in rows], default=since_id or 0)}


@router.post("/alarms/{alarm_id}/ack", tags=["events"])
def alarm_ack(alarm_id: int, db: Session = Depends(get_db), p: Principal = Depends(require("control"))):
    r = db.get(m.Alarm, alarm_id)
    if not r:
        raise HTTPException(404, "alarm not found")
    r.acked, r.acked_by, r.acked_at = True, p.name, datetime.now(timezone.utc)
    db.commit()
    return alarm_public(r)
