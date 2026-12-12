"""GeoJSON feature collections for the GIS module (optionally enriched with live telemetry + status class)."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import settings_service as ss
from app.core.principal import Principal
from app.models.assets import Asset
from app.models.telemetry import TelemetryLatest
from app.modules.assets.service import asset_filters

DEAD_V_PU = 0.2  # fresh voltage below this (pu) = no supply; keep equal to alerts `dead_v_pu` / dashboard DE_ENERGISED_PU
DEAD_V_TYPES = frozenset({"substation", "power_transformer", "feeder", "distribution_transformer", "smart_meter"})  # DER report no V at night

_LIVE_FIELDS = ("p_kw", "q_kvar", "s_kva", "pf", "v_pu", "v_ll_kv", "i_avg_a", "loading_pct", "temp_c", "freq_hz", "soc_pct", "supply_ok", "comm_ok")


def status_class(row: TelemetryLatest | None, stale: bool, asset_status: str, switch_state: str | None) -> str:
    """normal | warning | high | critical | no_comms | de_energised | unknown (colour semantics: docs/05 §5)."""
    if asset_status == "out_of_service":
        return "de_energised"
    if switch_state == "open":
        return "de_energised"
    if row is None:
        return "unknown"
    if row.supply_ok is False:
        return "de_energised"
    if stale or row.comm_ok is False:
        return "no_comms"
    # The simulator (like most SCADA feeds) reports a dead feeder/DT as V≈0, I≈0 WITHOUT a supply flag (`supply_ok` exists only on meters).
    # Same criterion as the ALERTS feeder-outage rule (`dead_v_pu`=0.2) and the dashboard (DE_ENERGISED_PU): a FRESH reading below it = no supply.
    if row.v_pu is not None and row.v_pu < DEAD_V_PU and getattr(row, "asset_type", None) in DEAD_V_TYPES:
        return "de_energised"
    order = {"unknown": 0, "normal": 1, "warning": 2, "high": 3, "critical": 4}
    classes = [ss.classify_loading(row.loading_pct), ss.classify_voltage(row.v_pu)]
    return max(classes, key=lambda c: order[c]) if any(c != "unknown" for c in classes) else "unknown"


def feature_collection(db: Session, user: Principal, *, types: str | None, bbox: str | None, substation_id: str | None,
                       feeder_id: str | None, include_telemetry: bool, limit: int) -> dict[str, Any]:
    conds = asset_filters(db, user, types=types, bbox=bbox, substation_id=substation_id, feeder_id=feeder_id)
    stale_after = float(ss.get_setting("telemetry.stale_after_s", 120))
    now = datetime.now(timezone.utc)
    if include_telemetry:
        stmt = select(Asset, TelemetryLatest).outerjoin(TelemetryLatest, TelemetryLatest.asset_id == Asset.asset_id)
    else:
        stmt = select(Asset)
    rows = db.execute(stmt.where(*conds).order_by(Asset.asset_type, Asset.asset_id).limit(limit + 1)).all()
    truncated = len(rows) > limit
    features, no_geom = [], 0
    for row in rows[:limit]:
        a = row[0]
        t = row[1] if include_telemetry else None
        geom = a.geojson if isinstance(a.geojson, dict) and a.geojson.get("type") else (
            {"type": "Point", "coordinates": [a.lon, a.lat]} if a.lat is not None and a.lon is not None else None)
        if geom is None:
            no_geom += 1
            continue
        props: dict[str, Any] = {
            "asset_id": a.asset_id, "asset_type": a.asset_type, "name": a.name, "status": a.status, "switch_state": a.switch_state,
            "substation_id": a.substation_id, "feeder_id": a.feeder_id, "voltage_kv": a.voltage_kv, "rated_kva": a.rated_kva,
            "health_score": a.health_score, "health_status": ss.classify_health(a.health_score),
        }
        if include_telemetry:
            stale = bool(t and (t.stale or (now - t.last_seen_at).total_seconds() > stale_after))
            props["status_class"] = status_class(t, stale, a.status, a.switch_state)
            props["color"] = ss.COLORS.get(props["status_class"], ss.COLORS["no_comms"])
            props["stale"] = stale
            props["live"] = {f: getattr(t, f) for f in _LIVE_FIELDS if t is not None and getattr(t, f) is not None} if t else None
            props["live_ts"] = t.ts if t else None
            props["loading_class"] = ss.classify_loading(t.loading_pct) if t else "unknown"
            props["voltage_class"] = ss.classify_voltage(t.v_pu) if t else "unknown"
        features.append({"type": "Feature", "id": a.asset_id, "geometry": geom, "properties": props})
    return {"type": "FeatureCollection", "features": features, "returned": len(features), "truncated": truncated,
            "without_geometry": no_geom, "as_of": now, "data_class": "measured" if include_telemetry else "registry"}
