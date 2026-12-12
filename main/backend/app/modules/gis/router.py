"""GIS module API (all under /api/v1; permission `gis:read` or `assets:read`)."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.deps import require_any
from app.core.principal import Principal
from app.models.assets import Asset
from app.modules.assets.service import asset_filters
from app.modules.gis import analysis, external, features, layers, panel as panel_svc, search as search_svc, topology as topology_svc, trace as trace_svc
from app.modules.gis import status as st

router = APIRouter(prefix="/gis", tags=["gis"])
_read = require_any("gis:read", "assets:read")


def _availability(db: Session) -> dict[str, dict]:
    outs, o_av = external.active_outage_records(db, limit=1)
    _, f_av = external.fault_records(db, limit=1)
    return {
        "outages": {"available": True, "note": None if (o_av["outages"] or o_av["external_outages"]) else "derived from telemetry supply state only (no OMS/alert outage tables yet)"},
        "faults": {"available": True, "note": None if any(f_av.values()) else "no SCADA alarm/event/alert tables yet — only tripped breakers on de-energised feeders are shown"},
    }


@router.get("/layers")
def get_layers(user: Principal = Depends(_read), db: Session = Depends(get_db)):
    """Catalog of the 15 map layers (+ colour-by options) with live feature counts and legends built from the configured thresholds."""
    conds = asset_filters(db, user)
    counts = dict(db.execute(select(Asset.asset_type, func.count()).where(*conds).group_by(Asset.asset_type)).all())
    if not counts.get("consumer"):
        # consumers live in their own table (master sync); count those whose meter is in the user's scope
        from app.models.assets import Consumer
        n_cons = db.scalar(select(func.count()).select_from(Asset).join(Consumer, Consumer.meter_id == Asset.asset_id)
                           .where(*asset_filters(db, user, types="smart_meter"))) or 0
        if n_cons:
            counts["consumer"] = n_cons
    return {"layers": layers.catalog(counts, _availability(db)), "colour_by": layers.colour_by_options(), "metrics": list(st.METRICS),
            "colors": {**{k: st.color_for(k) for k in ("normal", "warning", "high", "critical", "no_comms", "de_energised")}, "static": st.STATIC_COLOR},
            "stale_after_s": st.stale_after_s(), "total_assets": sum(counts.values())}


@router.get("/features")
def get_features(layer: str = Query(..., description="layer key from /gis/layers"), bbox: str | None = Query(None, description="minLon,minLat,maxLon,maxLat"),
                 zoom: float | None = Query(None, ge=0, le=22), metric: str | None = Query(None, description="status|loading|voltage|comms|losses|outage"),
                 limit: int | None = Query(None, ge=1, le=features.HARD_CAP), substation_id: str | None = None, feeder_id: str | None = None,
                 user: Principal = Depends(_read), db: Session = Depends(get_db)):
    """GeoJSON for one layer: bbox-filtered, zoom level-of-detail + grid clustering, live status class/colour per feature."""
    return features.layer_features(db, user, layer, bbox, zoom, metric, limit, substation_id, feeder_id)


@router.get("/status")
def get_status(metric: str = "status", types: str | None = Query(None, description="comma separated asset types"), bbox: str | None = None,
               user: Principal = Depends(_read), db: Session = Depends(get_db)):
    """Compact live status of every asset (class, value, comm, loading, voltage…) for in-place map style refresh."""
    return features.status_map(db, user, metric, [t.strip() for t in types.split(",")] if types else None, bbox)


@router.get("/attention")
def get_attention(include_meters: bool = False, limit: int = Query(300, ge=1, le=2000),
                  user: Principal = Depends(_read), db: Session = Depends(get_db)):
    """Assets that need attention (overloaded / out-of-band voltage / silent / de-energised), worst first, with reason + coordinates, and class counts."""
    return features.attention(db, user, include_meters, limit)


@router.get("/search")
def search(q: str = Query(..., min_length=1), limit: int = Query(15, ge=1, le=50), type: str | None = None,
           user: Principal = Depends(_read), db: Session = Depends(get_db)):
    return search_svc.search(db, user, q, limit, type)


@router.get("/extent")
def get_extent(user: Principal = Depends(_read), db: Session = Depends(get_db)):
    return search_svc.extent(db, user)


@router.get("/trace/{asset_id}")
def get_trace(asset_id: str, depth: int = Query(50, ge=1, le=200), include_meters: bool = False,
              user: Principal = Depends(_read), db: Session = Depends(get_db)):
    """Upstream + downstream network of an asset with coordinates (for highlighting the supply path on the map)."""
    return trace_svc.trace(db, user, asset_id, depth, include_meters)


@router.get("/feeder/{feeder_id}/path")
def get_feeder_path(feeder_id: str, user: Principal = Depends(_read), db: Session = Depends(get_db)):
    return trace_svc.feeder_path(db, user, feeder_id)


@router.get("/topology")
def get_topology(scope: str = Query(..., description="substation or feeder asset id"), include_meters: bool = False,
                 user: Principal = Depends(_read), db: Session = Depends(get_db)):
    """Connectivity graph (nodes, edges, tie ghosts) with live node status and a deterministic tidy-tree layout."""
    return topology_svc.topology(db, user, scope, include_meters)


@router.get("/asset/{asset_id}/panel")
def get_panel(asset_id: str, user: Principal = Depends(_read), db: Session = Depends(get_db)):
    """Everything the asset detail panel displays, in one call."""
    return panel_svc.panel(db, user, asset_id)


@router.get("/outages")
def get_outages(user: Principal = Depends(_read), db: Session = Depends(get_db)):
    """Active outages: derived from telemetry supply state, merged with OMS / alert records when those tables exist."""
    fc = analysis.outages_overlay(db, user, None, features.DEFAULT_LIMIT)
    return {"outages": fc["meta"]["outages"], "sources": fc["meta"]["sources"], "active": fc["meta"]["active"], "as_of": fc["as_of"]}


@router.get("/faults")
def get_faults(user: Principal = Depends(_read), db: Session = Depends(get_db)):
    fc = analysis.faults_overlay(db, user, None, 100)
    return {"faults": [f["properties"] for f in fc["features"]], "sources": fc["meta"]["sources"], "as_of": fc["as_of"]}


@router.get("/losses")
def get_losses(user: Principal = Depends(_read), db: Session = Depends(get_db)):
    """Per-feeder / per-substation calculated losses (input − Σ downstream demand) — `data_class: calculated`."""
    return panel_svc.list_losses(db, user)
