"""Analysis / operations overlays for the GIS: voltage profile, loading, power losses, outages, communication, faults.

Honesty notes (surfaced in `meta` and in the UI legend):
  * voltage profile  — *measured* DT secondary voltages assigned to the feeder segment each transformer terminates.
  * losses           — *calculated* from the latest readings: feeder input − Σ downstream DT demand; flagged `partial`
                       (and left unclassified) when not every transformer is reporting or the readings are not coherent.
  * outages          — derived from telemetry supply state / switch positions; OMS + alert records are merged when present.
  * fault locations  — taken from SCADA alarms/events or alerts; when only a tripped breaker is known the marker sits at the
                       breaker/feeder head and `basis` says so (no location is invented).
"""
from __future__ import annotations

import math
from collections import defaultdict
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core import settings_service as ss
from app.core.principal import Principal
from app.models.assets import Asset, Consumer
from app.models.telemetry import TelemetryLatest
from app.modules.gis import external
from app.modules.gis import features as F
from app.modules.gis import status as st
from app.modules.gis.layers import Layer

MIN_LOSS_INPUT_KW = 20.0       # below this the percentage is meaningless
NEGATIVE_LOSS_TOLERANCE_PCT = -2.0  # more negative than this ⇒ readings are not coherent (timing skew) ⇒ unknown


# ------------------------------------------------------------------ losses (calculated)
def _fresh(t: TelemetryLatest | None, now, stale_after: float) -> bool:
    if t is None or t.p_kw is None or t.stale or t.comm_ok is False:
        return False
    seen = t.last_seen_at or t.ts
    return seen is not None and (now - seen).total_seconds() <= stale_after


def _loss_class(pct: float | None) -> str:
    if pct is None:
        return "unknown"
    lim = ss.thresholds()["loss"]
    if pct >= lim["feeder_critical_pct"]:
        return "critical"
    if pct >= lim["feeder_warn_pct"]:
        return "warning"
    return "normal"


def feeder_losses(db: Session, user: Principal) -> dict[str, dict[str, Any]]:
    """feeder_id -> {input_kw, output_kw, loss_kw, loss_pct, coverage, n_dt, n_reporting, partial, class}  (data_class: calculated)."""
    now, stale_after = st.utcnow(), st.stale_after_s()
    feeders, _ = F.load_rows(db, user, ["feeder"], None, limit=F.HARD_CAP)
    dts, _ = F.load_rows(db, user, ["distribution_transformer"], None, limit=F.HARD_CAP)
    by_feeder: dict[str, list[tuple[Asset, TelemetryLatest | None]]] = defaultdict(list)
    for a, t in dts:
        if a.feeder_id:
            by_feeder[a.feeder_id].append((a, t))
    out: dict[str, dict[str, Any]] = {}
    for fa, ft in feeders:
        kids = by_feeder.get(fa.asset_id, [])
        reporting = [t for _, t in kids if _fresh(t, now, stale_after)]
        n_dt, n_rep = len(kids), len(reporting)
        rec: dict[str, Any] = {"n_dt": n_dt, "n_reporting": n_rep, "coverage": (n_rep / n_dt) if n_dt else 0.0, "input_kw": None, "output_kw": None,
                               "loss_kw": None, "loss_pct": None, "partial": True, "class": "unknown", "data_class": "calculated"}
        if _fresh(ft, now, stale_after) and n_dt and n_rep == n_dt:
            inp = float(ft.p_kw)
            outp = float(sum(t.p_kw for t in reporting))
            loss = inp - outp
            pct = (loss / inp * 100.0) if inp >= MIN_LOSS_INPUT_KW else None
            rec.update(input_kw=round(inp, 1), output_kw=round(outp, 1), loss_kw=round(loss, 1), partial=False)
            if pct is not None and pct >= NEGATIVE_LOSS_TOLERANCE_PCT:
                rec.update(loss_pct=round(pct, 2), **{"class": _loss_class(pct)})
        out[fa.asset_id] = rec
    # substations: bus input − Σ feeder demand (includes power-transformer losses)
    subs, _ = F.load_rows(db, user, ["substation"], None, limit=F.HARD_CAP)
    feeder_p: dict[str, list[TelemetryLatest | None]] = defaultdict(list)
    for fa, ft in feeders:
        if fa.substation_id:
            feeder_p[fa.substation_id].append(ft)
    for sa, stt in subs:
        fl = feeder_p.get(sa.asset_id, [])
        rec = {"n_dt": len(fl), "n_reporting": sum(1 for t in fl if _fresh(t, now, stale_after)), "input_kw": None, "output_kw": None, "loss_kw": None,
               "loss_pct": None, "partial": True, "class": "unknown", "coverage": 0.0, "data_class": "calculated"}
        rec["coverage"] = (rec["n_reporting"] / rec["n_dt"]) if rec["n_dt"] else 0.0
        if _fresh(stt, now, stale_after) and fl and rec["n_reporting"] == len(fl):
            inp, outp = float(stt.p_kw), float(sum(t.p_kw for t in fl))
            pct = ((inp - outp) / inp * 100.0) if inp >= MIN_LOSS_INPUT_KW else None
            rec.update(input_kw=round(inp, 1), output_kw=round(outp, 1), loss_kw=round(inp - outp, 1), partial=False)
            if pct is not None and pct >= NEGATIVE_LOSS_TOLERANCE_PCT:
                rec.update(loss_pct=round(pct, 2), **{"class": _loss_class(pct)})
        out[sa.asset_id] = rec
    return out


# ------------------------------------------------------------------ voltage profile along feeders
def _xy(lon: float, lat: float, lat0: float) -> tuple[float, float]:
    return lon * 111_320.0 * math.cos(math.radians(lat0)), lat * 110_540.0


def project_on_polyline(coords: list[list[float]], pt: list[float]) -> tuple[float, float, list[float]]:
    """(distance along the line [m] of the closest point, distance off the line [m], cumulative vertex distances [m])."""
    lat0 = coords[0][1]
    pts = [_xy(c[0], c[1], lat0) for c in coords]
    p = _xy(pt[0], pt[1], lat0)
    cum = [0.0]
    best_d, best_s = float("inf"), 0.0
    for i in range(len(pts) - 1):
        (x1, y1), (x2, y2) = pts[i], pts[i + 1]
        dx, dy = x2 - x1, y2 - y1
        l2 = dx * dx + dy * dy
        length = math.sqrt(l2)
        t = 0.0 if l2 == 0 else max(0.0, min(1.0, ((p[0] - x1) * dx + (p[1] - y1) * dy) / l2))
        d = math.hypot(p[0] - (x1 + t * dx), p[1] - (y1 + t * dy))
        if d < best_d:
            best_d, best_s = d, cum[-1] + t * length
        cum.append(cum[-1] + length)
    return best_s, best_d, cum


def voltage_profile(db: Session, user: Principal, bbox: str | None, limit: int) -> dict[str, Any]:
    now, stale_after = st.utcnow(), st.stale_after_s()
    feeders, truncated = F.load_rows(db, user, ["feeder"], bbox, limit=limit)
    ids = [a.asset_id for a, _ in feeders]
    dt_rows: dict[str, list[tuple[Asset, TelemetryLatest | None]]] = defaultdict(list)
    if ids:
        stmt = (select(Asset, TelemetryLatest).outerjoin(TelemetryLatest, TelemetryLatest.asset_id == Asset.asset_id)
                .where(Asset.asset_type == "distribution_transformer", Asset.deleted_at.is_(None), Asset.feeder_id.in_(ids)))
        for a, t in db.execute(stmt).all():
            dt_rows[a.feeder_id].append((a, t))
    feats: list[dict] = []
    for fa, ft in feeders:
        g = F.geometry_of(fa)
        if not g or g["type"] != "LineString" or len(g["coordinates"]) < 2:
            continue
        coords = g["coordinates"]
        placed = []
        for a, t in dt_rows.get(fa.asset_id, []):
            anchor = F.anchor_of(a)
            if anchor is None:
                continue
            s, off, cum = project_on_polyline(coords, anchor)
            placed.append((s, a, t))
        placed.sort(key=lambda x: x[0])
        _, _, cum = project_on_polyline(coords, coords[0])
        prev_label = fa.asset_id
        for j in range(len(coords) - 1):
            end = cum[j + 1]
            serving = next((p for p in placed if p[0] >= end - 1.0), placed[-1] if placed else None)
            if serving is None:
                cls, v, dt_id = "unknown", None, None
            else:
                _, da, dt = serving
                snap = st.derive(da.asset_type, da.status, da.switch_state, False, dt, now, stale_after)
                cls, v, _u = st.metric_view(snap, "voltage")
                dt_id = da.asset_id
            feats.append({"type": "Feature", "id": f"{fa.asset_id}#seg{j}",
                          "geometry": {"type": "LineString", "coordinates": [coords[j], coords[j + 1]]},
                          "properties": {"feeder_id": fa.asset_id, "asset_id": fa.asset_id, "asset_type": "feeder_segment", "seg_index": j,
                                         "from_node": prev_label, "serving_dt": dt_id, "cls": cls, "color": st.color_for(cls),
                                         "v_pu": None if v is None else round(v, 4), "value": None if v is None else round(v, 4), "unit": "pu",
                                         "length_m": round(cum[j + 1] - cum[j], 1), "name": f"{fa.asset_id} segment {j + 1}",
                                         "basis": "measured at the secondary of the DT this segment serves"}})
            if serving is not None:
                prev_label = serving[1].asset_id
    return F.collection(feats, layer="voltage_profile", metric="voltage", truncated=truncated, as_of=now, data_class="measured",
                        meta={"basis": "DT secondary voltage per feeder segment (measured)"})


# ------------------------------------------------------------------ loading / losses overlays
def loading_overlay(db: Session, user: Principal, bbox: str | None, limit: int) -> dict[str, Any]:
    now, stale_after = st.utcnow(), st.stale_after_s()
    rows, truncated = F.load_rows(db, user, ["feeder", "power_transformer", "distribution_transformer"], bbox, limit=limit)
    feats = [f for a, t in rows if (f := F.feature(a, t, "loading", now, stale_after, set()))]
    for f in feats:
        v = f["properties"]["value"]
        f["properties"]["label"] = None if v is None else f"{v:.0f}%"
    return F.collection(feats, layer="loading", metric="loading", truncated=truncated, as_of=now, data_class="measured")


def losses_overlay(db: Session, user: Principal, bbox: str | None, limit: int) -> dict[str, Any]:
    now, stale_after = st.utcnow(), st.stale_after_s()
    loss = feeder_losses(db, user)
    rows, truncated = F.load_rows(db, user, ["feeder", "substation"], bbox, limit=limit)
    feats = []
    for a, t in rows:
        f = F.feature(a, t, "losses", now, stale_after, set(), loss.get(a.asset_id))
        if f is None:
            continue
        rec = loss.get(a.asset_id) or {}
        f["properties"].update(loss_kw=rec.get("loss_kw"), loss_pct=rec.get("loss_pct"), input_kw=rec.get("input_kw"), output_kw=rec.get("output_kw"),
                               coverage=rec.get("coverage"), partial=rec.get("partial", True), data_class="calculated",
                               label=None if rec.get("loss_pct") is None else f"{rec['loss_pct']:.1f}%")
        feats.append(f)
    return F.collection(feats, layer="losses", metric="losses", truncated=truncated, as_of=now, data_class="calculated",
                        meta={"basis": "feeder input kW − Σ downstream DT kW (latest readings); unclassified when any transformer is not reporting"})


# ------------------------------------------------------------------ outages
def _consumer_count(db: Session, col, value: str) -> int:
    return db.scalar(select(func.count()).select_from(Consumer).where(col == value)) or 0


def outages_overlay(db: Session, user: Principal, bbox: str | None, limit: int) -> dict[str, Any]:
    now, stale_after = st.utcnow(), st.stale_after_s()
    types = ["substation", "power_transformer", "feeder", "distribution_transformer", "solar_pv", "bess"]
    rows, truncated = F.load_rows(db, user, types, bbox, limit=limit)
    de_feeders = {a.asset_id for a, t in rows if a.asset_type == "feeder" and st.derive(a.asset_type, a.status, a.switch_state, False, t, now, stale_after).de_energised}
    feats, roots = [], []
    for a, t in rows:
        snap = st.derive(a.asset_type, a.status, a.switch_state, False, t, now, stale_after)
        if not snap.de_energised:
            continue
        is_root = a.asset_type in ("feeder", "power_transformer", "substation") or (a.asset_type == "distribution_transformer" and a.feeder_id not in de_feeders)
        f = F.feature(a, t, "outage", now, stale_after, set())
        if f is None:
            continue
        f["properties"]["root"] = is_root
        feats.append(f)
        if is_root:
            roots.append((a, snap))
    meters, _ = F.load_rows(db, user, ["smart_meter"], None, limit=F.HARD_CAP)
    de_meter_by_feeder: dict[str, int] = defaultdict(int)
    de_dt_by_feeder: dict[str, int] = defaultdict(int)
    for a, t in meters:
        if st.derive(a.asset_type, a.status, a.switch_state, False, t, now, stale_after).de_energised:
            de_meter_by_feeder[a.feeder_id or ""] += 1
    for a, t in rows:
        if a.asset_type == "distribution_transformer" and st.derive(a.asset_type, a.status, a.switch_state, False, t, now, stale_after).de_energised:
            de_dt_by_feeder[a.feeder_id or ""] += 1
    records: list[dict[str, Any]] = []
    for a, snap in roots:
        if a.asset_type == "feeder":
            n_cons = _consumer_count(db, Consumer.feeder_id, a.asset_id)
            n_dt, n_m = de_dt_by_feeder.get(a.asset_id, 0), de_meter_by_feeder.get(a.asset_id, 0)
        elif a.asset_type == "distribution_transformer":
            n_cons = _consumer_count(db, Consumer.dt_id, a.asset_id)
            n_dt, n_m = 1, n_cons
        else:
            n_cons = n_dt = n_m = 0
        records.append({"outage_id": f"DERIVED-{a.asset_id}", "asset_id": a.asset_id, "asset_type": a.asset_type, "name": a.name, "feeder_id": a.feeder_id or (a.asset_id if a.asset_type == "feeder" else None),
                        "substation_id": a.substation_id, "since": snap.ts, "affected_dts": n_dt, "affected_meters": n_m, "affected_consumers": n_cons,
                        "source": "telemetry (supply state)", "data_class": "measured"})
    ext, avail = external.active_outage_records(db)
    known = {r["asset_id"] for r in records}
    for r in ext:
        if r.get("asset_id") not in known:
            records.append({**r, "name": None, "data_class": "measured"})
    return F.collection(feats, layer="outages", metric="outage", truncated=truncated, as_of=now, data_class="measured",
                        meta={"outages": records, "sources": {"telemetry": True, **avail}, "active": len(records)})


# ------------------------------------------------------------------ communications
COMM_TYPES = ["substation", "power_transformer", "feeder", "distribution_transformer", "smart_meter", "solar_pv", "bess"]


def comms_overlay(db: Session, user: Principal, bbox: str | None, zoom: int, limit: int) -> dict[str, Any]:
    now, stale_after = st.utcnow(), st.stale_after_s()
    rows, truncated = F.load_rows(db, user, COMM_TYPES, bbox, limit=limit)
    counts: dict[str, dict[str, int]] = defaultdict(lambda: {"ok": 0, "stale": 0, "none": 0})
    feats = []
    for a, t in rows:
        snap = st.derive(a.asset_type, a.status, a.switch_state, False, t, now, stale_after)
        counts[a.asset_type][snap.comm if snap.comm in ("ok", "stale", "none") else "none"] += 1
        if snap.comm in ("stale", "none") and not snap.de_energised:
            f = F.feature(a, t, "comms", now, stale_after, set())
            if f is not None:
                feats.append(f)
    feats_c, clustered = F.cluster_points([f for f in feats if f["geometry"]["type"] == "Point"], zoom, 15)
    lines = [f for f in feats if f["geometry"]["type"] != "Point"]
    return F.collection(feats_c + lines, layer="comms", metric="comms", truncated=truncated, clustered=clustered, zoom=zoom, as_of=now, data_class="measured",
                        meta={"by_type": counts, "stale_after_s": stale_after})


# ------------------------------------------------------------------ faults
def faults_overlay(db: Session, user: Principal, bbox: str | None, limit: int) -> dict[str, Any]:
    now, stale_after = st.utcnow(), st.stale_after_s()
    recs, avail = external.fault_records(db, limit=limit)
    # tripped feeder head breakers (abnormally open) on a de-energised feeder ⇒ protection operated
    breakers, _ = F.load_rows(db, user, ["circuit_breaker"], None, limit=F.HARD_CAP)
    de_feeders = {a.asset_id for a, t in F.load_rows(db, user, ["feeder"], None, limit=F.HARD_CAP)[0]
                  if st.derive(a.asset_type, a.status, a.switch_state, False, t, now, stale_after).de_energised}
    known = {r["asset_id"] for r in recs}
    # a breaker's feeder: its own `feeder_id` when set, otherwise the feeder it feeds according to the connectivity model
    unlinked = [a.asset_id for a, _t in breakers if not a.feeder_id and a.switch_state == "open"]
    via_conn: dict[str, str] = {}
    feeder_of: dict[str, str] = {}
    if unlinked:
        from app.models.assets import AssetConnection
        for c in db.execute(select(AssetConnection.from_asset_id, AssetConnection.to_asset_id).where(AssetConnection.from_asset_id.in_(unlinked))).all():
            if c[1] in de_feeders:
                via_conn[c[0]] = c[1]
    for a, _t in breakers:
        fid = a.feeder_id or via_conn.get(a.asset_id)
        if a.switch_state == "open" and fid in de_feeders and a.asset_id not in known and fid not in known:
            feeder_of[a.asset_id] = fid   # local mapping only — never mutate ORM rows in a read endpoint (autoflush would persist it)
            recs.append({"fault_id": f"TRIP-{a.asset_id}", "asset_id": a.asset_id, "asset_type": a.asset_type, "kind": "breaker_trip", "severity": "critical",
                         "message": f"{a.asset_id} is open and {fid} is de-energised (protection operation inferred)", "since": None, "source": "inferred"})
    ids = list({r["asset_id"] for r in recs if r.get("asset_id")})
    assets = {a.asset_id: a for a in db.scalars(select(Asset).where(Asset.asset_id.in_(ids or [""]), Asset.deleted_at.is_(None)))} if ids else {}
    fallback_ids = list({(a.feeder_id or feeder_of.get(a.asset_id)) for a in assets.values() if F.anchor_of(a) is None} - {None})
    feeders = {a.asset_id: a for a in db.scalars(select(Asset).where(Asset.asset_id.in_(fallback_ids), Asset.deleted_at.is_(None)))} if fallback_ids else {}
    box = F.parse_bbox_tuple(bbox)
    feats = []
    for r in recs:
        a = assets.get(r.get("asset_id"))
        if a is None:
            continue
        pt = F.anchor_of(a)
        basis = {"feeder": "feeder head (fault distance not measured)", "circuit_breaker": "tripped breaker position"}.get(a.asset_type, "asset position")
        fid = a.feeder_id or feeder_of.get(a.asset_id)
        if pt is None and fid in feeders:      # asset has no coordinates ⇒ show it at its feeder's head, and say so
            pt = F.anchor_of(feeders[fid])
            basis = "feeder head (the faulted asset has no coordinates)"
        if pt is None or (box and not (box[0] <= pt[0] <= box[2] and box[1] <= pt[1] <= box[3])):
            continue
        feats.append({"type": "Feature", "id": r["fault_id"], "geometry": {"type": "Point", "coordinates": pt},
                      "properties": {**{k: r.get(k) for k in ("fault_id", "asset_id", "asset_type", "kind", "severity", "message", "since", "source")},
                                     "name": a.name, "feeder_id": fid, "substation_id": a.substation_id, "cls": "critical", "color": st.color_for("critical"),
                                     "basis": basis, "inferred": r.get("source") == "inferred"}})
    return F.collection(feats, layer="faults", metric=None, truncated=False, as_of=now, data_class="measured", meta={"sources": avail, "count": len(feats)})


# ------------------------------------------------------------------ dispatcher
def overlay(db: Session, user: Principal, layer: Layer, bbox: str | None, zoom: int, metric: str, limit: int) -> dict[str, Any]:
    k = layer.key
    if k == "voltage_profile":
        return voltage_profile(db, user, bbox, limit)
    if k == "loading":
        return loading_overlay(db, user, bbox, limit)
    if k == "losses":
        return losses_overlay(db, user, bbox, limit)
    if k == "outages":
        return outages_overlay(db, user, bbox, limit)
    if k == "comms":
        return comms_overlay(db, user, bbox, zoom, limit)
    if k == "faults":
        return faults_overlay(db, user, bbox, limit)
    return F.collection([], layer=k, truncated=False)
