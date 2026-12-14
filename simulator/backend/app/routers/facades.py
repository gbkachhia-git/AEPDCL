"""Read-only façades of the 'existing DISCOM systems' (GIS, SCADA, AMI/MDMS, OMS, Billing/CIS, ERP, Asset-Mgmt)."""
from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from .. import models as m
from ..db import get_db
from ..envelopes import iso_sec
from ..runtime import alarm_public, runtime as rt
from ..security import Principal, require

router = APIRouter()
LAYERS = [("substations", "substation", "Point"), ("power_transformers", "power_transformer", "Point"), ("busbars", "busbar", "Point"),
          ("feeders", "feeder", "LineString"), ("distribution_transformers", "distribution_transformer", "Point"), ("switches", "switch", "Point"),
          ("circuit_breakers", "circuit_breaker", "Point"), ("isolators", "isolator", "Point"), ("smart_meters", "smart_meter", "Point"),
          ("consumers", "consumer", "Point"), ("solar", "solar_pv", "Point"), ("bess", "bess", "Point"), ("capacitor_banks", "capacitor_bank", "Point")]
UNITS = {"v_r": "V", "v_y": "V", "v_b": "V", "v_ll_kv": "kV", "v_pu": "pu", "v_hv_kv": "kV", "i_r": "A", "i_y": "A", "i_b": "A", "i_avg_a": "A", "freq_hz": "Hz",
         "p_kw": "kW", "q_kvar": "kVAr", "s_kva": "kVA", "pf": "", "energy_kwh": "kWh", "energy_kvarh": "kvarh", "demand_kw": "kW", "thd_v_pct": "%", "thd_i_pct": "%",
         "loading_pct": "%", "temp_c": "degC", "winding_temp_c": "degC", "tap_pos": "", "soc_pct": "%", "irradiance_wm2": "W/m2", "module_temp_c": "degC",
         "ambient_temp_c": "degC", "availability_pct": "%"}
TAGS = {"substation": ["v_ll_kv", "v_pu", "freq_hz", "p_kw", "q_kvar", "s_kva", "pf", "energy_kwh", "loading_pct"],
        "power_transformer": ["v_ll_kv", "i_avg_a", "p_kw", "q_kvar", "s_kva", "pf", "loading_pct", "temp_c", "winding_temp_c", "tap_pos", "energy_kwh"],
        "feeder": ["v_ll_kv", "v_pu", "i_r", "i_y", "i_b", "i_avg_a", "freq_hz", "p_kw", "q_kvar", "s_kva", "pf", "loading_pct", "energy_kwh", "demand_kw", "thd_v_pct"],
        "distribution_transformer": ["v_hv_kv", "v_r", "v_y", "v_b", "i_avg_a", "p_kw", "q_kvar", "s_kva", "pf", "loading_pct", "temp_c", "energy_kwh"],
        "solar_pv": ["p_kw", "irradiance_wm2", "module_temp_c", "availability_pct", "energy_kwh"], "bess": ["p_kw", "soc_pct", "energy_kwh"]}
RATE = {"residential": 5.2, "commercial": 7.8, "industrial": 6.9, "agricultural": 2.2}


def _page(limit: int, offset: int) -> tuple[int, int]:
    return max(1, min(limit, 1000)), max(0, offset)


# ============================================================================================ GIS
@router.get("/gis/layers", tags=["gis"])
def gis_layers(db: Session = Depends(get_db), _: Principal = Depends(require("read"))):
    counts = dict(db.execute(select(m.Asset.asset_type, func.count()).group_by(m.Asset.asset_type)).all())
    return [{"id": lid, "asset_type": at, "geometry": gt, "count": counts.get(at, 0)} for lid, at, gt in LAYERS]


@router.get("/gis/features", tags=["gis"])
def gis_features(type: str | None = None, bbox: str | None = None, db: Session = Depends(get_db), _: Principal = Depends(require("read"))):
    stmt = select(m.Asset).where(m.Asset.geojson.is_not(None))
    if type:
        stmt = stmt.where(m.Asset.asset_type.in_([t.strip() for t in type.split(",")]))
    if bbox:
        try:
            x0, y0, x1, y1 = (float(v) for v in bbox.split(","))
        except ValueError:
            raise HTTPException(422, "bbox must be minLon,minLat,maxLon,maxLat")
        stmt = stmt.where(m.Asset.lon.between(x0, x1), m.Asset.lat.between(y0, y1))
    feats = []
    for a in db.execute(stmt.order_by(m.Asset.asset_id)).scalars():
        props = {"asset_id": a.asset_id, "asset_type": a.asset_type, "name": a.name, "voltage_kv": a.voltage_kv, "rated_kva": a.rated_kva, "rated_a": a.rated_a,
                 "substation_id": a.substation_id, "feeder_id": a.feeder_id, "parent_id": a.parent_id, "status": a.status, "synthetic": True}
        feats.append({"type": "Feature", "id": a.asset_id, "geometry": a.geojson, "properties": props})
    return {"type": "FeatureCollection", "features": feats, "metadata": {"count": len(feats), "synthetic": True,
                                                                          "disclaimer": "Generated sample coordinates around the configured synthetic centre (default: Pune); not real operational assets"}}


# ============================================================================================ SCADA
@router.get("/scada/points", tags=["scada"])
def scada_points(asset_type: str | None = None, limit: int = 200, offset: int = 0, db: Session = Depends(get_db), _: Principal = Depends(require("read"))):
    limit, offset = _page(limit, offset)
    types = [asset_type] if asset_type else list(TAGS)
    stmt = select(m.Asset).where(m.Asset.asset_type.in_(types))
    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
    rows = db.execute(stmt.order_by(m.Asset.asset_id).limit(limit).offset(offset)).scalars().all()
    items = [{"asset_id": a.asset_id, "asset_type": a.asset_type, "tags": [{"tag": f"{a.asset_id}.{k.upper()}", "measurement": k, "unit": UNITS.get(k, "")}
                                                                        for k in TAGS[a.asset_type]]} for a in rows]
    return {"items": items, "total": total, "limit": limit, "offset": offset}


@router.get("/scada/latest", tags=["scada"])
def scada_latest(asset_type: str | None = None, _: Principal = Depends(require("read"))):
    types = {asset_type} if asset_type else set(TAGS)
    return {"items": [e for e in rt.latest.values() if e["asset_type"] in types], "as_of_seq": rt.seq}


@router.get("/scada/alarms", tags=["scada"])
def scada_alarms(db: Session = Depends(get_db), limit: int = 500, _: Principal = Depends(require("read"))):
    rows = db.execute(select(m.Alarm).where(m.Alarm.state == "active").order_by(m.Alarm.alarm_id.desc()).limit(min(limit, 1000))).scalars().all()
    return {"items": [alarm_public(r) for r in rows]}


# ============================================================================================ AMI / MDMS
@router.get("/ami/meters", tags=["ami"])
def ami_meters(dt_id: str | None = None, feeder_id: str | None = None, limit: int = 100, offset: int = 0, db: Session = Depends(get_db), _: Principal = Depends(require("read"))):
    limit, offset = _page(limit, offset)
    stmt = select(m.Consumer)
    if dt_id:
        stmt = stmt.where(m.Consumer.dt_id == dt_id)
    if feeder_id:
        stmt = stmt.where(m.Consumer.feeder_id == feeder_id)
    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
    rows = db.execute(stmt.order_by(m.Consumer.meter_id).limit(limit).offset(offset)).scalars().all()
    return {"items": [{"meter_id": c.meter_id, "consumer_id": c.consumer_id, "category": c.category, "dt_id": c.dt_id, "feeder_id": c.feeder_id,
                       "substation_id": c.substation_id, "lat": c.lat, "lon": c.lon, "phases": 3, "interval_minutes": 60, "status": c.status} for c in rows],
            "total": total, "limit": limit, "offset": offset}


@router.get("/ami/readings", tags=["ami"])
def ami_readings(since: str | None = None, meter_id: str | None = None, limit: int = 1000, db: Session = Depends(get_db), _: Principal = Depends(require("read"))):
    limit = max(1, min(limit, 5000))
    mx = db.execute(text("SELECT max(ts) FROM telemetry_history WHERE asset_type='smart_meter'")).scalar()
    if mx is None:
        return {"items": [], "next_since": since}
    s = datetime.fromisoformat(since.replace("Z", "+00:00")) if since else mx - timedelta(hours=24)
    q = text("""WITH r AS (SELECT asset_id, ts, energy_kwh, energy_kvarh, p_kw, v_ll_kv, pf,
                  energy_kwh - LAG(energy_kwh) OVER (PARTITION BY asset_id ORDER BY ts) AS interval_kwh,
                  energy_kvarh - LAG(energy_kvarh) OVER (PARTITION BY asset_id ORDER BY ts) AS interval_kvarh
                FROM telemetry_history WHERE asset_type='smart_meter' AND ts > :s - interval '2 days' AND (CAST(:m AS text) IS NULL OR asset_id = :m))
              SELECT * FROM r WHERE ts > :s ORDER BY ts, asset_id LIMIT :l""")
    rows = db.execute(q, {"s": s, "m": meter_id, "l": limit}).mappings().all()
    items = [{"meter_id": r["asset_id"], "ts": iso_sec(r["ts"].timestamp()), "register_kwh": r["energy_kwh"], "register_kvarh": r["energy_kvarh"],
              "interval_kwh": None if r["interval_kwh"] is None else round(r["interval_kwh"], 3),
              "interval_kvarh": None if r["interval_kvarh"] is None else round(r["interval_kvarh"], 3), "demand_kw": r["p_kw"], "voltage_ll_kv": r["v_ll_kv"], "pf": r["pf"]}
             for r in rows]
    return {"items": items, "next_since": items[-1]["ts"] if items else (since or iso_sec(s.timestamp()))}


@router.get("/ami/meters/{meter_id}/intervals", tags=["ami"])
def ami_intervals(meter_id: str, from_: str | None = Query(None, alias="from"), to: str | None = None, interval: str = "1h", db: Session = Depends(get_db),
                  _: Principal = Depends(require("read"))):
    if interval not in ("15m", "1h", "1d"):
        raise HTTPException(422, "interval must be 15m|1h|1d")
    if not db.get(m.Asset, meter_id):
        raise HTTPException(404, "meter not found")
    mx = db.execute(text("SELECT max(ts) FROM telemetry_history WHERE asset_id=:a"), {"a": meter_id}).scalar()
    if mx is None:
        return {"meter_id": meter_id, "interval": interval, "intervals": []}
    t1 = datetime.fromisoformat(to.replace("Z", "+00:00")) if to else mx
    t0 = datetime.fromisoformat(from_.replace("Z", "+00:00")) if from_ else t1 - timedelta(days=2)
    actual = "1d" if interval == "1d" else "1h"
    iv, origin = ("1 day", "2000-01-01 00:00:00+05:30") if actual == "1d" else ("1 hour", "2000-01-01 00:00:00+00")
    q = text(f"""WITH b AS (SELECT date_bin(CAST(:iv AS interval), ts, TIMESTAMPTZ '{origin}') AS bts, max(energy_kwh) AS e, max(energy_kvarh) AS ek, avg(p_kw) AS pavg,
                   max(p_kw) AS pmax, avg(v_pu) AS v, avg(pf) AS pf FROM telemetry_history WHERE asset_id=:a AND ts>=:f AND ts<=:t GROUP BY 1)
               SELECT bts, e, ek, pavg, pmax, v, pf, e - LAG(e) OVER (ORDER BY bts) AS dk, ek - LAG(ek) OVER (ORDER BY bts) AS dkv FROM b ORDER BY bts""")
    rows = db.execute(q, {"iv": iv, "a": meter_id, "f": t0 - timedelta(days=1 if actual == "1d" else 0, hours=0 if actual == "1d" else 1), "t": t1}).mappings().all()
    items = [{"ts": iso_sec(r["bts"].timestamp()), "kwh": None if r["dk"] is None else round(r["dk"], 3), "kvarh": None if r["dkv"] is None else round(r["dkv"], 3),
              "avg_kw": round(r["pavg"], 3) if r["pavg"] is not None else None, "max_kw": r["pmax"], "avg_v_pu": r["v"], "pf": r["pf"], "register_kwh": r["e"]}
             for r in rows if r["bts"] >= t0 - timedelta(seconds=1)]
    return {"meter_id": meter_id, "interval": actual, "requested_interval": interval, "intervals": items}


@router.get("/ami/events", tags=["ami"])
def ami_events(since_id: int | None = None, meter_id: str | None = None, type: str | None = None, limit: int = 500, db: Session = Depends(get_db),
               _: Principal = Depends(require("read"))):
    stmt = select(m.AmiEvent)
    if since_id is not None:
        stmt = stmt.where(m.AmiEvent.id > since_id)
    if meter_id:
        stmt = stmt.where(m.AmiEvent.meter_id == meter_id)
    if type:
        stmt = stmt.where(m.AmiEvent.type == type)
    rows = db.execute(stmt.order_by(m.AmiEvent.id.asc() if since_id is not None else m.AmiEvent.id.desc()).limit(max(1, min(limit, 5000)))).scalars().all()
    items = [{"id": r.id, "ts": iso_sec(r.ts.timestamp()), "meter_id": r.meter_id, "dt_id": r.dt_id, "type": r.type, "details": r.details} for r in rows]
    return {"items": items, "next_since_id": max([i["id"] for i in items], default=since_id or 0)}


# ============================================================================================ OMS
def _outage_pub(r: m.Outage, detail: bool = False) -> dict:
    end = r.end_ts
    dur = ((end or datetime.now(timezone.utc)) - r.start_ts).total_seconds() if True else None
    d = {"outage_id": r.outage_id, "asset_id": r.asset_id, "asset_type": r.asset_type, "feeder_id": r.feeder_id, "substation_id": r.substation_id,
         "scope_asset_id": r.scope_asset_id, "start_ts": iso_sec(r.start_ts.timestamp()), "end_ts": iso_sec(end.timestamp()) if end else None, "state": r.state,
         "cause": r.cause, "restoration_method": r.restoration_method, "affected_consumers": r.affected_consumers, "crew_status": r.crew_status,
         "duration_s": round(max(0.0, (rt.sim_time - r.start_ts.timestamp()) if (not end and r.start_ts.timestamp() < rt.sim_time + 1) else dur), 0)}
    if detail:
        d["consumer_ids"] = r.consumer_ids
    return d


@router.get("/oms/outages", tags=["oms"])
def oms_outages(state: str = "all", since: str | None = None, feeder_id: str | None = None, limit: int = 500, offset: int = 0, db: Session = Depends(get_db),
                _: Principal = Depends(require("read"))):
    if state not in ("open", "restored", "all"):
        raise HTTPException(422, "state must be open|restored|all")
    limit, offset = _page(limit, offset)
    stmt = select(m.Outage)
    if state != "all":
        stmt = stmt.where(m.Outage.state == state)
    if since:
        stmt = stmt.where(m.Outage.start_ts >= datetime.fromisoformat(since.replace("Z", "+00:00")))
    if feeder_id:
        stmt = stmt.where(m.Outage.feeder_id == feeder_id)
    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
    rows = db.execute(stmt.order_by(m.Outage.start_ts.desc()).limit(limit).offset(offset)).scalars().all()
    return {"items": [_outage_pub(r) for r in rows], "total": total, "limit": limit, "offset": offset}


@router.get("/oms/outages/{outage_id}", tags=["oms"])
def oms_outage(outage_id: str, db: Session = Depends(get_db), _: Principal = Depends(require("read"))):
    r = db.get(m.Outage, outage_id)
    if not r:
        raise HTTPException(404, "outage not found")
    d = _outage_pub(r, True)
    grp = db.execute(select(m.Outage).where(m.Outage.scope_asset_id == r.scope_asset_id, m.Outage.start_ts == r.start_ts)).scalars().all()
    d["affected_dts"] = [x.asset_id for x in grp]
    d["group_affected_consumers"] = sum(x.affected_consumers for x in grp)
    return d


# ============================================================================================ Billing / CIS
@router.get("/billing/consumers", tags=["billing"])
def billing_consumers(feeder_id: str | None = None, dt_id: str | None = None, limit: int = 200, offset: int = 0, db: Session = Depends(get_db),
                      _: Principal = Depends(require("read"))):
    limit, offset = _page(limit, offset)
    stmt = select(m.Consumer)
    if feeder_id:
        stmt = stmt.where(m.Consumer.feeder_id == feeder_id)
    if dt_id:
        stmt = stmt.where(m.Consumer.dt_id == dt_id)
    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
    rows = db.execute(stmt.order_by(m.Consumer.consumer_id).limit(limit).offset(offset)).scalars().all()
    return {"items": [{"consumer_id": c.consumer_id, "name": c.name, "category": c.category, "tariff": c.tariff, "connected_load_kw": c.connected_load_kw, "dt_id": c.dt_id,
                       "feeder_id": c.feeder_id, "substation_id": c.substation_id, "meter_id": c.meter_id, "status": c.status} for c in rows],
            "total": total, "limit": limit, "offset": offset}


_METERED_CACHE: dict[tuple, dict[str, float]] = {}


def _metered_kwh(db: Session, lo: datetime, hi: datetime, cov_max: datetime) -> dict[str, float]:
    """Metered energy per meter over [lo, hi) — one aggregate over the meter history, cached per (period, newest history timestamp)
    so paging through the bills (and repeat calls) never re-scans the history; the cache key changes when new history is written."""
    key = (lo, hi, cov_max)
    hit = _METERED_CACHE.get(key)
    if hit is None:
        rows = db.execute(text("SELECT asset_id, max(energy_kwh) - min(energy_kwh) FROM telemetry_history WHERE asset_type='smart_meter' AND ts >= :a AND ts < :b "
                               "GROUP BY asset_id"), {"a": lo, "b": hi}).all()
        hit = {a: float(v) for a, v in rows if v is not None}
        if len(_METERED_CACHE) > 6:
            _METERED_CACHE.clear()
        _METERED_CACHE[key] = hit
    return hit


@router.get("/billing/bills", tags=["billing"])
def billing_bills(month: str | None = None, feeder_id: str | None = None, limit: int = 500, offset: int = 0, db: Session = Depends(get_db),
                  _: Principal = Depends(require("read"))):
    limit, offset = _page(limit, offset)
    cov = db.execute(text("SELECT min(ts), max(ts) FROM telemetry_history WHERE asset_type='smart_meter'")).one()
    if cov[0] is None:
        return {"month": month, "items": [], "total": 0, "coverage": None, "note": "no AMI history available"}
    if month:
        try:
            y, mo = (int(x) for x in month.split("-"))
            a = datetime(y, mo, 1, tzinfo=timezone.utc)
            b = datetime(y + (mo == 12), (mo % 12) + 1, 1, tzinfo=timezone.utc)
        except Exception:
            raise HTTPException(422, "month must be YYYY-MM")
    else:
        a, b = cov[0], cov[1] + timedelta(seconds=1)
        month = cov[1].strftime("%Y-%m")
    lo, hi = max(a, cov[0]), min(b, cov[1] + timedelta(seconds=1))
    if hi <= lo:
        return {"month": month, "items": [], "total": 0, "coverage": None, "note": "month outside AMI history coverage"}
    metered = _metered_kwh(db, lo, hi, cov[1])
    cstmt = select(m.Consumer)
    if feeder_id:
        cstmt = cstmt.where(m.Consumer.feeder_id == feeder_id)
    total = db.execute(select(func.count()).select_from(cstmt.subquery())).scalar_one()
    crow = db.execute(cstmt.order_by(m.Consumer.consumer_id).limit(limit).offset(offset)).scalars().all()
    items = []
    for c in crow:
        mk = metered.get(c.meter_id)
        if mk is None:
            continue
        billed = mk * float(c.billing_eff)
        items.append({"consumer_id": c.consumer_id, "meter_id": c.meter_id, "category": c.category, "tariff": c.tariff, "feeder_id": c.feeder_id,
                      "dt_id": c.dt_id, "metered_kwh": round(mk, 2), "billed_kwh": round(billed, 2),
                      "amount": round(billed * RATE.get(c.category, 5.0), 2), "currency": "INR (synthetic tariff)"})
    return {"month": month, "items": items, "total": total, "limit": limit, "offset": offset,
            "coverage": {"from": iso_sec(lo.timestamp()), "to": iso_sec(hi.timestamp()), "partial": bool(lo > a or hi < b)}}


# ============================================================================================ ERP
@router.get("/erp/work-orders", tags=["erp"])
def erp_work_orders(status: str | None = None, asset_id: str | None = None, limit: int = 200, offset: int = 0, db: Session = Depends(get_db), _: Principal = Depends(require("read"))):
    limit, offset = _page(limit, offset)
    stmt = select(m.WorkOrder)
    if status:
        stmt = stmt.where(m.WorkOrder.status == status)
    if asset_id:
        stmt = stmt.where(m.WorkOrder.asset_id == asset_id)
    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
    rows = db.execute(stmt.order_by(m.WorkOrder.created_at.desc()).limit(limit).offset(offset)).scalars().all()
    return {"items": [{"wo_id": r.wo_id, "asset_id": r.asset_id, "kind": r.kind, "description": r.description, "status": r.status, "priority": r.priority,
                       "created_at": iso_sec(r.created_at.timestamp()), "closed_at": iso_sec(r.closed_at.timestamp()) if r.closed_at else None, "est_cost": r.est_cost}
                      for r in rows], "total": total, "limit": limit, "offset": offset}


@router.get("/erp/materials", tags=["erp"])
def erp_materials(_: Principal = Depends(require("read"))):
    items = [("MAT-001", "ACSR Rabbit conductor", "km", 38, 98000), ("MAT-002", "ACSR Dog conductor", "km", 21, 165000), ("MAT-003", "11 kV pin insulator", "nos", 1240, 310),
             ("MAT-004", "11 kV disc insulator", "nos", 480, 640), ("MAT-005", "DT 200 kVA 11/0.433 kV (spare)", "nos", 6, 420000), ("MAT-006", "DT 315 kVA 11/0.433 kV (spare)", "nos", 3, 560000),
             ("MAT-007", "LT AB cable 3x95", "km", 9, 210000), ("MAT-008", "Smart meter 3-phase", "nos", 160, 5200), ("MAT-009", "Load break switch 11 kV", "nos", 14, 78000),
             ("MAT-010", "Transformer oil (BDV tested)", "litre", 5200, 160)]
    return {"items": [{"material_id": a, "description": b, "uom": c, "stock": d, "unit_cost": e, "synthetic": True} for a, b, c, d, e in items]}


# ============================================================================================ Asset management
def _oem(asset_id: str) -> tuple[str, str, str]:
    h = int(hashlib.sha1(asset_id.encode()).hexdigest(), 16)
    return ["Generic OEM-A", "Generic OEM-B", "Generic OEM-C"][h % 3], f"SN-{h % 10**7:07d}", f"{2008 + (h // 7) % 17}-{1 + (h // 13) % 12:02d}-{1 + (h // 17) % 28:02d}"


@router.get("/assetmgmt/assets", tags=["assetmgmt"])
def assetmgmt_assets(type: str | None = None, limit: int = 200, offset: int = 0, db: Session = Depends(get_db), _: Principal = Depends(require("read"))):
    limit, offset = _page(limit, offset)
    types = [t.strip() for t in type.split(",")] if type else ["power_transformer", "distribution_transformer", "circuit_breaker", "feeder", "capacitor_banks", "solar_pv", "bess"]
    stmt = select(m.Asset).where(m.Asset.asset_type.in_(types))
    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
    rows = db.execute(stmt.order_by(m.Asset.asset_id).limit(limit).offset(offset)).scalars().all()
    items = []
    for a in rows:
        mf, sn, inst = _oem(a.asset_id)
        at = a.attrs or {}
        items.append({"asset_id": a.asset_id, "asset_type": a.asset_type, "name": a.name, "manufacturer": mf, "serial_no": sn, "install_date": inst, "rated_kva": a.rated_kva,
                      "rated_a": a.rated_a, "voltage_kv": a.voltage_kv, "impedance_pct": at.get("z_pct"), "no_load_loss_kw": at.get("pfe_kw"), "load_loss_kw": at.get("pcu_kw"),
                      "conductor": at.get("conductor"), "substation_id": a.substation_id, "feeder_id": a.feeder_id, "status": a.status, "synthetic": True})
    return {"items": items, "total": total, "limit": limit, "offset": offset}


@router.get("/assetmgmt/maintenance", tags=["assetmgmt"])
def assetmgmt_maintenance(asset_id: str | None = None, limit: int = 200, offset: int = 0, db: Session = Depends(get_db), _: Principal = Depends(require("read"))):
    limit, offset = _page(limit, offset)
    stmt = select(m.MaintenanceRecord)
    if asset_id:
        stmt = stmt.where(m.MaintenanceRecord.asset_id == asset_id)
    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
    rows = db.execute(stmt.order_by(m.MaintenanceRecord.ts.desc()).limit(limit).offset(offset)).scalars().all()
    return {"items": [{"id": r.id, "asset_id": r.asset_id, "ts": iso_sec(r.ts.timestamp()), "kind": r.kind, "description": r.description, "status": r.status,
                       "performed_by": r.performed_by} for r in rows], "total": total, "limit": limit, "offset": offset}
