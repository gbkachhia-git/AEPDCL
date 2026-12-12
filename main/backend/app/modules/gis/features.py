"""GeoJSON builders for the asset layers: bbox + zoom level-of-detail, grid clustering, live status joined from telemetry."""
from __future__ import annotations

import math
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.errors import not_found, unprocessable
from app.core.principal import Principal
from app.models.assets import Asset, AssetConnection, Consumer
from app.models.telemetry import TelemetryLatest
from app.modules.assets.service import asset_filters
from app.modules.gis import status as st
from app.modules.gis.layers import LAYER_BY_KEY, Layer

HARD_CAP = 10000
DEFAULT_LIMIT = 4000


# ------------------------------------------------------------------ geometry helpers
def parse_bbox_tuple(bbox: str | None) -> tuple[float, float, float, float] | None:
    from app.modules.assets.service import parse_bbox
    return parse_bbox(bbox)


def geometry_of(a: Asset) -> dict | None:
    if isinstance(a.geojson, dict) and a.geojson.get("type"):
        return a.geojson
    if a.lat is not None and a.lon is not None:
        return {"type": "Point", "coordinates": [a.lon, a.lat]}
    return None


def anchor_of(a: Asset) -> list[float] | None:
    """A single [lon, lat] for any asset (first vertex for lines)."""
    g = geometry_of(a)
    if not g:
        return None
    c = g["coordinates"]
    return list(c) if g["type"] == "Point" else list(c[0])


# ------------------------------------------------------------------ loading
def load_rows(db: Session, user: Principal, types: list[str], bbox: str | None, *, substation_id: str | None = None, feeder_id: str | None = None,
              limit: int = DEFAULT_LIMIT, via_parent: bool = False) -> tuple[list[tuple[Asset, TelemetryLatest | None]], bool]:
    """(asset, latest-telemetry) rows. `via_parent` joins the telemetry of the parent asset (consumers inherit their meter's status)."""
    conds = asset_filters(db, user, types=",".join(types), bbox=bbox, substation_id=substation_id, feeder_id=feeder_id)
    key = Asset.parent_asset_id if via_parent else Asset.asset_id
    stmt = (select(Asset, TelemetryLatest).outerjoin(TelemetryLatest, TelemetryLatest.asset_id == key)
            .where(*conds).order_by(Asset.asset_type, Asset.asset_id).limit(min(limit, HARD_CAP) + 1))
    rows = [(r[0], r[1]) for r in db.execute(stmt).all()]
    if not rows and types == ["consumer"]:
        # The master sync stores consumers in the `consumers` table (not as `assets` rows): derive them from their meters.
        rows = load_consumer_rows(db, user, bbox, substation_id=substation_id, feeder_id=feeder_id, limit=min(limit, HARD_CAP) + 1)
    truncated = len(rows) > min(limit, HARD_CAP)
    return rows[: min(limit, HARD_CAP)], truncated


def consumer_asset(meter: Asset, c: Consumer) -> Asset:
    """A transient (never persisted) `consumer` Asset located at the consumer, scoped/parented like its meter."""
    return Asset(asset_id=c.consumer_id, asset_type="consumer", name=c.name or c.consumer_id,
                 lat=c.lat if c.lat is not None else meter.lat, lon=c.lon if c.lon is not None else meter.lon,
                 substation_id=meter.substation_id, feeder_id=meter.feeder_id or c.feeder_id, parent_asset_id=meter.asset_id,
                 voltage_kv=meter.voltage_kv, status=c.status or meter.status, org_unit_id=getattr(meter, "org_unit_id", None),
                 attrs={"category": c.category, "tariff": c.tariff, "connected_load_kw": c.connected_load_kw, "meter_id": meter.asset_id,
                        "dt_id": c.dt_id, "synthetic": bool((meter.attrs or {}).get("synthetic", True))})


def load_consumer_rows(db: Session, user: Principal, bbox: str | None, *, substation_id: str | None = None, feeder_id: str | None = None,
                       limit: int = DEFAULT_LIMIT) -> list[tuple[Asset, TelemetryLatest | None]]:
    """Consumers (consumers table) joined to their smart meter asset (scope/bbox rules apply to the meter) and the meter's latest telemetry."""
    conds = asset_filters(db, user, types="smart_meter", bbox=bbox, substation_id=substation_id, feeder_id=feeder_id)
    stmt = (select(Asset, TelemetryLatest, Consumer).join(Consumer, Consumer.meter_id == Asset.asset_id)
            .outerjoin(TelemetryLatest, TelemetryLatest.asset_id == Asset.asset_id)
            .where(*conds).order_by(Consumer.consumer_id).limit(limit))
    return [(consumer_asset(m, c), t) for m, t, c in db.execute(stmt).all()]


def tie_switch_ids(db: Session) -> set[str]:
    rows = db.execute(select(AssetConnection.from_asset_id, AssetConnection.to_asset_id)
                      .where(or_(AssetConnection.connection_type == "tie", AssetConnection.normally_open.is_(True)))).all()
    return {x for r in rows for x in r}


def is_normally_open(a: Asset, ties: set[str]) -> bool:
    return a.asset_id in ties or bool((a.attrs or {}).get("normally_open"))


# ------------------------------------------------------------------ feature construction
def make_props(a: Asset, snap: st.Snapshot, cls: str, value: float | None, unit: str | None, metric: str) -> dict[str, Any]:
    attrs = a.attrs or {}
    return {
        "asset_id": a.asset_id, "asset_type": a.asset_type, "name": a.name, "status": a.status,
        "substation_id": a.substation_id, "feeder_id": a.feeder_id, "voltage_kv": a.voltage_kv, "rated_kva": a.rated_kva,
        "rated_a": a.rated_a, "health_score": a.health_score, "synthetic": bool(attrs.get("synthetic")),
        "cls": cls, "status_class": snap.cls, "color": st.color_for(cls), "metric": metric,
        "value": None if value is None else round(float(value), 4), "unit": unit,
        "comm": snap.comm, "de": snap.de_energised, "loading_pct": None if snap.loading_pct is None else round(snap.loading_pct, 1),
        "v_pu": None if snap.v_pu is None else round(snap.v_pu, 4), "p_kw": None if snap.p_kw is None else round(snap.p_kw, 1),
        "ts": snap.ts, "position": snap.position, "abnormal_position": snap.abnormal_position,
    }


def feature(a: Asset, t: TelemetryLatest | None, metric: str, now, stale_after: float, ties: set[str], loss: dict | None = None) -> dict | None:
    g = geometry_of(a)
    if g is None:
        return None
    # a consumer inherits the status of its smart meter (its telemetry row is the meter's)
    snap = st.derive("smart_meter" if a.asset_type == "consumer" else a.asset_type, a.status, a.switch_state, is_normally_open(a, ties), t, now, stale_after)
    cls, val, unit = st.metric_view(snap, metric, loss)
    return {"type": "Feature", "id": a.asset_id, "geometry": g, "properties": make_props(a, snap, cls, val, unit, metric)}


# ------------------------------------------------------------------ clustering
def cluster_points(features: list[dict], zoom: int, below: int) -> tuple[list[dict], bool]:
    """Grid clustering (~64 px cells). Singletons stay individual features. Returns (features, was_clustered)."""
    if not below or zoom >= below or len(features) < 2:
        return features, False
    cell = 360.0 / (2 ** max(zoom, 0)) / 4.0
    buckets: dict[tuple[int, int], list[dict]] = {}
    for f in features:
        lon, lat = f["geometry"]["coordinates"][:2]
        buckets.setdefault((math.floor(lon / cell), math.floor(lat / cell)), []).append(f)
    out: list[dict] = []
    for (cx, cy), items in buckets.items():
        if len(items) == 1:
            out.append(items[0])
            continue
        lons = [i["geometry"]["coordinates"][0] for i in items]
        lats = [i["geometry"]["coordinates"][1] for i in items]
        hist: dict[str, int] = {}
        for i in items:
            hist[i["properties"]["cls"]] = hist.get(i["properties"]["cls"], 0) + 1
        cls = st.worst(hist)
        atype = items[0]["properties"]["asset_type"]
        out.append({"type": "Feature", "id": f"cluster:{zoom}:{cx}:{cy}:{atype}",
                    "geometry": {"type": "Point", "coordinates": [sum(lons) / len(lons), sum(lats) / len(lats)]},
                    "properties": {"cluster": True, "count": len(items), "cls": cls, "color": st.color_for(cls), "asset_type": atype,
                                   "classes": hist, "bbox": [min(lons), min(lats), max(lons), max(lats)],
                                   "sample": [i["properties"]["asset_id"] for i in items[:5]], "name": f"{len(items)} × {atype.replace('_', ' ')}"}})
    return out, True


# ------------------------------------------------------------------ layers
def collection(features: list[dict], **meta: Any) -> dict[str, Any]:
    return {"type": "FeatureCollection", "features": features, "returned": len(features), **meta}


def parse_zoom(zoom: float | int | None) -> int:
    return 12 if zoom is None else max(0, min(22, int(round(zoom))))


def asset_layer(db: Session, user: Principal, layer: Layer, bbox: str | None, zoom: int, metric: str, limit: int,
                substation_id: str | None = None, feeder_id: str | None = None) -> dict[str, Any]:
    if zoom < layer.min_zoom:
        return collection([], layer=layer.key, metric=metric, zoom=zoom, truncated=False, clustered=False, below_min_zoom=True,
                          min_zoom=layer.min_zoom, as_of=st.utcnow(), data_class="measured")
    types = list(layer.types) + (list(layer.detail_types) if zoom >= layer.detail_min_zoom else [])
    rows, truncated = load_rows(db, user, types, bbox, substation_id=substation_id, feeder_id=feeder_id, limit=limit,
                                via_parent=(layer.key == "consumers"))
    now, stale_after = st.utcnow(), st.stale_after_s()
    ties = tie_switch_ids(db) if any(t in st.SWITCH_TYPES for t in types) else set()
    loss_map = None
    if metric == "losses":
        from app.modules.gis.analysis import feeder_losses
        loss_map = feeder_losses(db, user)
    feats = []
    for a, t in rows:
        f = feature(a, t, metric, now, stale_after, ties, loss_map.get(a.asset_id) if loss_map else None)
        if f is not None:
            feats.append(f)
    clustered = False
    if layer.geometry == "point" and layer.cluster_below_zoom:
        # only the layer's own (high-volume) type is clustered; detail types stay individual
        feats, clustered = cluster_points(feats, zoom, layer.cluster_below_zoom)
    return collection(feats, layer=layer.key, metric=metric, zoom=zoom, truncated=truncated, clustered=clustered,
                      as_of=now, data_class="measured", stale_after_s=stale_after)


def layer_features(db: Session, user: Principal, layer_key: str, bbox: str | None, zoom: float | None, metric: str | None, limit: int | None,
                   substation_id: str | None = None, feeder_id: str | None = None) -> dict[str, Any]:
    layer = LAYER_BY_KEY.get(layer_key)
    if layer is None:
        raise not_found(f"Unknown layer '{layer_key}'")
    m = metric or (layer.metric or "status" if layer.kind == "overlay" else ("loading" if layer.key == "feeders" else "status"))
    if m not in st.METRICS:
        raise unprocessable(f"metric must be one of {list(st.METRICS)}", "invalid_metric")
    z = parse_zoom(zoom)
    lim = DEFAULT_LIMIT if limit is None else max(1, min(HARD_CAP, limit))
    if layer.kind == "asset":
        return asset_layer(db, user, layer, bbox, z, m, lim, substation_id, feeder_id)
    from app.modules.gis import analysis
    return analysis.overlay(db, user, layer, bbox, z, m, lim)


# ------------------------------------------------------------------ attention list (what needs an operator's eyes)
ATTENTION_TYPES = ["substation", "power_transformer", "feeder", "distribution_transformer", "solar_pv", "bess"]
_ATTN_ORDER = ["de_energised", "critical", "high", "warning", "no_comms"]


def _reason(snap: st.Snapshot) -> str:
    if snap.cls == "de_energised":
        return "Supply lost / out of service"
    if snap.cls == "no_comms":
        if snap.age_s is None:
            return "Never reported"
        return f"No data for {snap.age_s / 60:.0f} min" if snap.age_s >= 90 else "Communication flag down"
    lr, vr = st._RANK.get(snap.loading_class, 0), st._RANK.get(snap.voltage_class, 0)  # noqa: SLF001
    if lr >= vr and snap.loading_pct is not None:
        return f"Loading {snap.loading_pct:.0f} %"
    return f"Voltage {snap.v_pu:.3f} pu" if snap.v_pu is not None else snap.cls


def attention(db: Session, user: Principal, include_meters: bool = False, limit: int = 300) -> dict[str, Any]:
    """Assets whose composite status is not normal, worst first, with the reason and coordinates; plus class counts for status chips."""
    types = ATTENTION_TYPES + (["smart_meter"] if include_meters else [])
    rows, _ = load_rows(db, user, types, None, limit=HARD_CAP)
    now, stale_after = st.utcnow(), st.stale_after_s()
    counts = {c: 0 for c in _ATTN_ORDER + ["normal", "unknown"]}
    items = []
    for a, t in rows:
        snap = st.derive(a.asset_type, a.status, a.switch_state, False, t, now, stale_after)
        counts[snap.cls if snap.cls in counts else "unknown"] += 1
        if snap.cls not in _ATTN_ORDER:
            continue
        pt = anchor_of(a)
        val = snap.loading_pct if snap.loading_class == snap.cls else snap.v_pu
        items.append({"asset_id": a.asset_id, "name": a.name, "asset_type": a.asset_type, "cls": snap.cls, "color": st.color_for(snap.cls),
                      "reason": _reason(snap), "value": val, "feeder_id": a.feeder_id, "substation_id": a.substation_id,
                      "lat": pt[1] if pt else None, "lon": pt[0] if pt else None, "ts": snap.ts})
    items.sort(key=lambda r: (_ATTN_ORDER.index(r["cls"]), -(r["value"] or 0) if r["cls"] in ("critical", "high", "warning") else 0, r["asset_id"]))
    return {"counts": counts, "items": items[:limit], "total": len(items), "as_of": now, "data_class": "measured"}


# ------------------------------------------------------------------ compact live status (for in-place style refresh)
STATUS_TYPES = sorted(st.TELEMETRY_TYPES | st.SWITCH_TYPES | {"consumer"})


def status_map(db: Session, user: Principal, metric: str, types: list[str] | None, bbox: str | None) -> dict[str, Any]:
    if metric not in st.METRICS:
        raise unprocessable(f"metric must be one of {list(st.METRICS)}", "invalid_metric")
    want = [t for t in (types or STATUS_TYPES) if t in STATUS_TYPES]
    now, stale_after = st.utcnow(), st.stale_after_s()
    items: dict[str, dict] = {}
    non_consumer = [t for t in want if t != "consumer"]
    batches = []
    if non_consumer:
        batches.append(load_rows(db, user, non_consumer, bbox, limit=HARD_CAP, via_parent=False)[0])
    if "consumer" in want:
        batches.append(load_rows(db, user, ["consumer"], bbox, limit=HARD_CAP, via_parent=True)[0])
    ties = tie_switch_ids(db) if any(t in st.SWITCH_TYPES for t in want) else set()
    loss_map = None
    if metric == "losses":
        from app.modules.gis.analysis import feeder_losses
        loss_map = feeder_losses(db, user)
    for rows in batches:
        for a, t in rows:
            snap = st.derive("smart_meter" if a.asset_type == "consumer" else a.asset_type, a.status, a.switch_state, is_normally_open(a, ties), t, now, stale_after)
            cls, val, _ = st.metric_view(snap, metric, loss_map.get(a.asset_id) if loss_map else None)
            items[a.asset_id] = {"c": cls, "sc": snap.cls, "v": None if val is None else round(float(val), 3), "m": snap.comm, "de": snap.de_energised,
                                 "l": None if snap.loading_pct is None else round(snap.loading_pct, 1), "u": None if snap.v_pu is None else round(snap.v_pu, 4),
                                 "p": None if snap.p_kw is None else round(snap.p_kw, 1), "pos": snap.position, "t": snap.ts}
    return {"as_of": now, "metric": metric, "count": len(items), "items": items, "data_class": "measured"}
