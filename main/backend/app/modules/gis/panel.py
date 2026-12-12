"""One-call data for the asset detail panel / page (BRIEF M2 'clicking an asset must open a detailed information panel')."""
from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.errors import not_found
from app.core.principal import Principal
from app.models.assets import Asset, Consumer, MaintenanceRecord
from app.models.telemetry import TelemetryLatest
from app.modules.assets import connectivity
from app.modules.assets import service as asvc
from app.modules.gis import external
from app.modules.gis import features as F
from app.modules.gis import status as st

DOWNSTREAM_LIST_CAP = 40


def _ref(db: Session, asset_id: str | None) -> dict[str, Any] | None:
    if not asset_id:
        return None
    a = db.scalar(select(Asset).where(Asset.asset_id == asset_id, Asset.deleted_at.is_(None)))
    return {"asset_id": asset_id, "asset_type": a.asset_type, "name": a.name} if a else {"asset_id": asset_id, "asset_type": None, "name": None}


def panel(db: Session, user: Principal, asset_id: str) -> dict[str, Any]:
    """Panel for an asset id; a consumer id (consumers table, no asset row) resolves to its meter's panel + the consumer record."""
    if db.scalar(select(Asset.asset_id).where(Asset.asset_id == asset_id, Asset.deleted_at.is_(None))) is None:
        c = db.scalar(select(Consumer).where(Consumer.consumer_id == asset_id))
        if c is not None and c.meter_id:
            out = _panel_for_asset(db, user, c.meter_id)
            out.update({"asset_id": c.consumer_id, "name": c.name or c.consumer_id, "asset_type": "consumer",
                        "consumer": {"consumer_id": c.consumer_id, "name": c.name, "category": c.category, "tariff": c.tariff,
                                     "connected_load_kw": c.connected_load_kw, "meter_id": c.meter_id, "dt_id": c.dt_id, "status": c.status},
                        "links": {**out["links"], "gis": f"/gis?select={c.consumer_id}", "asset": f"/assets/{c.meter_id}"}})
            return out
    return _panel_for_asset(db, user, asset_id)


def _panel_for_asset(db: Session, user: Principal, asset_id: str) -> dict[str, Any]:
    """Everything the panel shows for `asset_id`. Consumers resolve to their consumer record + the telemetry of their meter."""
    a = asvc.get_active(db, asset_id, user)
    detail = asvc.asset_detail(db, user, asset_id)
    now, stale_after = st.utcnow(), st.stale_after_s()

    # ---- which telemetry row represents this asset (consumers → their meter)
    tel_asset_id = a.parent_asset_id if a.asset_type == "consumer" and a.parent_asset_id else asset_id
    t: TelemetryLatest | None = db.get(TelemetryLatest, tel_asset_id)
    ties = F.tie_switch_ids(db) if a.asset_type in st.SWITCH_TYPES else set()
    snap = st.derive(a.asset_type if a.asset_type != "consumer" else "smart_meter", a.status, a.switch_state, F.is_normally_open(a, ties), t, now, stale_after)
    live: dict[str, Any] | None = None
    if t is not None:
        from app.modules.telemetry.repository import latest_for_asset
        live = latest_for_asset(db, tel_asset_id)
        if live is not None:
            live["values"] = {k: v for k, v in (live.get("values") or {}).items() if v is not None}
            live["source_asset_id"] = tel_asset_id

    # ---- downstream summary (immediate list + totals)
    down = connectivity.traverse(db, asset_id, "down", 50)
    down.pop("_has_parent", None)
    downstream = [{"asset_id": n["asset_id"], "asset_type": n["asset_type"], "name": n["name"], "depth": n["depth"]}
                  for n in down["nodes"] if n["depth"] == 1][:DOWNSTREAM_LIST_CAP]

    # ---- alarms / outage (guarded: ALERTS / INTEG may not be deployed)
    alerts, alerts_ok = external.active_alerts(db, asset_id=asset_id, limit=20)
    outages, out_avail = external.active_outage_records(db)
    chain = {asset_id, a.feeder_id, a.parent_asset_id} - {None}
    outage = next((o for o in outages if o.get("asset_id") in chain), None)
    if outage is None and snap.de_energised:
        outage = {"outage_id": f"DERIVED-{asset_id}", "asset_id": asset_id, "source": "telemetry (supply state)", "since": snap.ts}

    out: dict[str, Any] = {
        "asset_id": a.asset_id, "name": a.name, "asset_type": a.asset_type, "status": a.status, "synthetic": bool((a.attrs or {}).get("synthetic")),
        "substation": _ref(db, a.substation_id) if a.asset_type != "substation" else None, "feeder": _ref(db, a.feeder_id) if a.asset_type != "feeder" else None,
        "org_path": detail.get("org_path"), "voltage_kv": a.voltage_kv, "rated_kva": a.rated_kva, "rated_a": a.rated_a, "rated_kw": a.rated_kw,
        "phases": a.phases, "lat": a.lat, "lon": a.lon, "health_score": a.health_score, "commissioned_on": a.commissioned_on, "attrs": a.attrs or {},
        "upstream": detail.get("upstream", []), "downstream": downstream, "downstream_counts": down["count_by_type"],
        "downstream_total": sum(down["count_by_type"].values()), "consumer_count": detail.get("consumer_count"),
        "live": live, "status_snapshot": snap.as_dict() | {"color": st.color_for(snap.cls), "switch_state": a.switch_state},
        "alarms": alerts, "alarms_available": alerts_ok, "outage": outage,
        "open_maintenance": detail.get("open_maintenance"),
        "links": {"gis": f"/gis?select={asset_id}", "sld": f"/sld?asset={asset_id}", "loadflow": f"/loadflow?asset={asset_id}", "rms": f"/rms?asset={asset_id}",
                  "asset": f"/assets/{asset_id}"},
        "data_class": "measured", "as_of": now,
    }
    if a.asset_type == "consumer":
        c = db.scalar(select(Consumer).where(or_consumer(asset_id, a.parent_asset_id)))
        out["consumer"] = None if c is None else {"consumer_id": c.consumer_id, "name": c.name, "category": c.category, "tariff": c.tariff,
                                                  "connected_load_kw": c.connected_load_kw, "meter_id": c.meter_id, "dt_id": c.dt_id, "status": c.status}
    nm = db.scalar(select(func.min(MaintenanceRecord.due_date)).where(MaintenanceRecord.asset_id == asset_id, MaintenanceRecord.status.in_(("planned", "in_progress"))))
    out["next_maintenance_due"] = nm
    return out


def or_consumer(consumer_id: str, meter_id: str | None):
    from sqlalchemy import or_
    return or_(Consumer.consumer_id == consumer_id, Consumer.meter_id == meter_id) if meter_id else (Consumer.consumer_id == consumer_id)


def list_losses(db: Session, user: Principal) -> dict[str, Any]:
    from app.modules.gis.analysis import feeder_losses
    loss = feeder_losses(db, user)
    names = {a.asset_id: (a.name, a.asset_type, a.substation_id) for a in db.scalars(select(Asset).where(Asset.asset_id.in_(list(loss) or [""])))}
    rows = [{"asset_id": k, "name": names.get(k, ("", "", ""))[0], "asset_type": names.get(k, ("", "", ""))[1], "substation_id": names.get(k, ("", "", ""))[2], **v}
            for k, v in loss.items()]
    rows.sort(key=lambda r: (r["loss_pct"] is None, -(r["loss_pct"] or 0)))
    return {"items": rows, "data_class": "calculated", "as_of": st.utcnow()}
