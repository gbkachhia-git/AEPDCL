"""Asset-registry view with LIVE state: all `/assets` filters plus live-telemetry filters used by dashboard drill-downs
(`loading_gt`, `voltage_lt`, `voltage_gt`, `comm`, `de_energised`, `health`). Self-contained (the core `/assets` API is untouched)."""
from __future__ import annotations

import csv
import io
from datetime import timedelta
from typing import Any, Iterator

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app.core import settings_service as ss
from app.core.principal import Principal
from app.models.assets import Asset, Consumer
from app.models.telemetry import TelemetryLatest as TL
from app.modules.assets import service as svc
from app.modules.dashboard.common import DE_ENERGISED_PU, REPORTING_TYPES, TRANSFORMER_TYPES, VOLTAGE_LOCATION_TYPES, now_utc

LIVE_SORTS = {"loading_pct": TL.loading_pct, "v_pu": TL.v_pu, "p_kw": TL.p_kw, "last_seen_at": TL.last_seen_at}
VOLTAGE_FILTER_TYPES = (*VOLTAGE_LOCATION_TYPES, "smart_meter")


def _fresh_cut():
    return now_utc() - timedelta(seconds=float(ss.get_setting("telemetry.stale_after_s", 120) or 120))


def _health_cond(cls: str):
    h = ss.thresholds()["health"]
    s = Asset.health_score
    return {
        "good": s >= h["good_min"], "fair": and_(s >= h["fair_min"], s < h["good_min"]), "poor": and_(s >= h["poor_min"], s < h["fair_min"]),
        "critical": s < h["poor_min"], "unknown": s.is_(None),
    }.get(cls)


def build_query(db: Session, user: Principal, f: dict[str, Any]):
    base = {k: f.get(k) for k in ("substation_id", "feeder_id", "org_unit", "status", "q", "parent", "container", "health_below", "source_system")}
    conds = svc.asset_filters(db, user, types=f.get("type"), **base)
    cut = _fresh_cut()
    fresh = and_(TL.asset_id.isnot(None), TL.last_seen_at >= cut)
    alive = or_(TL.supply_ok.isnot(False), TL.supply_ok.is_(None))
    energised = and_(alive, or_(TL.v_pu.is_(None), TL.v_pu >= DE_ENERGISED_PU))
    if f.get("loading_gt") is not None:
        conds += [fresh, energised, TL.loading_pct > f["loading_gt"]]
        if not f.get("type"):
            conds.append(Asset.asset_type.in_(TRANSFORMER_TYPES))
    if f.get("loading_lt") is not None:
        conds += [fresh, energised, TL.loading_pct < f["loading_lt"]]
    if f.get("voltage_lt") is not None:
        conds += [fresh, alive, TL.v_pu >= DE_ENERGISED_PU, TL.v_pu < f["voltage_lt"], Asset.asset_type.in_(VOLTAGE_FILTER_TYPES)]
    if f.get("voltage_gt") is not None:
        conds += [fresh, alive, TL.v_pu > f["voltage_gt"], Asset.asset_type.in_(VOLTAGE_FILTER_TYPES)]
    if f.get("de_energised") in (True, "true", "1", 1):
        conds += [fresh, or_(TL.supply_ok.is_(False), TL.v_pu < DE_ENERGISED_PU)]
    comm = f.get("comm")
    if comm == "stale":
        conds += [TL.asset_id.isnot(None), or_(TL.last_seen_at < cut, TL.comm_ok.is_(False))]
    elif comm == "never":
        conds += [TL.asset_id.is_(None), Asset.asset_type.in_(REPORTING_TYPES)]
    elif comm == "ok":
        conds += [fresh, TL.comm_ok.isnot(False)]
    if f.get("health"):
        c = _health_cond(f["health"])
        if c is not None:
            conds.append(c)
    return conds


def live_block(tl: TL | None, th: dict, cut) -> dict[str, Any] | None:
    if tl is None:
        return None
    age = (now_utc() - tl.last_seen_at).total_seconds() if tl.last_seen_at else None
    stale = tl.last_seen_at is None or tl.last_seen_at < cut
    dead = tl.supply_ok is False or (tl.v_pu is not None and tl.v_pu < DE_ENERGISED_PU)
    return {
        "ts": tl.ts, "age_s": round(age, 1) if age is not None else None, "stale": stale, "de_energised": bool(dead), "loading_pct": tl.loading_pct, "v_pu": tl.v_pu,
        "p_kw": tl.p_kw, "q_kvar": tl.q_kvar, "pf": tl.pf, "temp_c": tl.temp_c, "comm_ok": tl.comm_ok, "supply_ok": tl.supply_ok,
        "loading_class": ss.classify_loading(tl.loading_pct) if tl.loading_pct is not None and not stale and not dead else None,
        "voltage_class": ss.classify_voltage(tl.v_pu) if tl.v_pu is not None and not stale and not dead else None,
    }


def list_assets(db: Session, user: Principal, filters: dict[str, Any], offset: int, limit: int, sort: str) -> tuple[list[dict], int]:
    conds = build_query(db, user, filters)
    base = select(Asset, TL).outerjoin(TL, TL.asset_id == Asset.asset_id).where(*conds)
    total = db.scalar(select(func.count()).select_from(Asset).outerjoin(TL, TL.asset_id == Asset.asset_id).where(*conds)) or 0
    desc = sort.startswith("-")
    key = sort.lstrip("-")
    col = LIVE_SORTS.get(key) or svc.SORTS.get(key, Asset.asset_id)
    order = col.desc().nulls_last() if desc else col.asc().nulls_last()
    rows = db.execute(base.order_by(order, Asset.id).offset(offset).limit(limit)).all()
    orgs = svc.org_map(db)
    th = ss.thresholds()
    cut = _fresh_cut()
    items = []
    for a, tl in rows:
        d = svc.asset_out(a, orgs)
        d.pop("geojson", None)  # polylines are heavy and not needed in a table
        d["live"] = live_block(tl, th, cut)
        d["health_class"] = d["health_status"]
        d["comm"] = ("never" if (tl is None and a.asset_type in REPORTING_TYPES) else ("n/a" if tl is None else ("stale" if d["live"]["stale"] else "ok")))
        items.append(d)
    return items, total


def consumer_counts(db: Session, ids: list[str]) -> dict[str, int]:
    if not ids:
        return {}
    out: dict[str, int] = {}
    for col in (Consumer.dt_id, Consumer.feeder_id, Consumer.substation_id):
        for k, n in db.execute(select(col, func.count()).where(col.in_(ids), Consumer.status == "active").group_by(col)).all():
            out[k] = max(out.get(k, 0), int(n))
    return out


def export_csv(db: Session, user: Principal, filters: dict[str, Any], sort: str, limit: int = 50000) -> Iterator[str]:
    items, _ = list_assets(db, user, filters, 0, limit, sort)
    cols = ["asset_id", "asset_type", "name", "status", "substation_id", "feeder_id", "org_path", "voltage_kv", "rated_kva", "rated_a", "health_score", "health_class",
            "lat", "lon", "comm", "loading_pct", "v_pu", "p_kw", "q_kvar", "last_seen_ts"]
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(cols)
    yield buf.getvalue()
    for d in items:
        buf.seek(0)
        buf.truncate(0)
        lv = d.get("live") or {}
        org = d.get("org_unit_name") or d.get("org_unit") or ""
        w.writerow([d.get("asset_id"), d.get("asset_type"), d.get("name"), d.get("status"), d.get("substation_id"), d.get("feeder_id"), org, d.get("voltage_kv"),
                    d.get("rated_kva"), d.get("rated_a"), d.get("health_score"), d.get("health_class"), d.get("lat"), d.get("lon"), d.get("comm"),
                    lv.get("loading_pct"), lv.get("v_pu"), lv.get("p_kw"), lv.get("q_kvar"), lv.get("ts")])
        yield buf.getvalue()
