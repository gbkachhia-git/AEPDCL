"""ANALYTICS API — /api/v1/analytics/{losses,energy,forecast,overloads,anomalies,health,status,refresh}. Tables in docs/05 §7."""
from __future__ import annotations

import csv
import io
import threading
from datetime import datetime
from typing import Any, Optional

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse, Response
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.core import audit
from app.core import settings_service as ss
from app.core.db import get_db
from app.core.deps import require_any
from app.core.errors import not_found, unprocessable
from app.core.principal import Principal
from app.engines.losses import analyze_energy_balance, rank_hotspots
from app.engines.reports import Column, Provenance, ReportSpec, TableSection, render
from app.models.assets import Asset
from app.modules.analytics import energy as EN
from app.modules.analytics import forecasting as FC
from app.modules.analytics import losses as L
from app.modules.analytics import screens as SC
from app.modules.analytics import windows as W
from app.modules.analytics.cache import cached, heavy, san, status_rows
from app.modules.analytics.network import load_net, scope_assets

router = APIRouter(prefix="/analytics", tags=["analytics"])
_read = require_any("dashboard:read", "telemetry:read")
_manage = require_any("admin:config", "alerts:configure")

SEV_COLORS = {"normal": "#2e9e5b", "warning": "#e6c229", "critical": "#d64545", "unknown": "#8b95a1"}


def _ok(payload: Any, meta: Optional[dict] = None, status_code: int = 200) -> JSONResponse:
    body = san(payload)
    if meta is not None and isinstance(body, dict):
        body["cache"] = meta
    return JSONResponse(body, status_code=status_code)


def _bundle(db: Session, user: Principal, rng: Optional[str], frm: Optional[datetime], to: Optional[datetime]) -> L.LossBundle:
    return L.get_bundle(db, user, rng or "24h", frm, to)


# ====================================================================================================== LOSSES
def _scope_node_loss(b: L.LossBundle, scope: Optional[str]):
    root, sc = L.subtree_root(b, scope)
    ana = b.analysis if root.id in b.analysis.nodes else analyze_energy_balance(root, b.cfg)
    return ana.nodes[root.id], sc, ana


@router.get("/losses/summary")
def losses_summary(range: Optional[str] = Query("24h"), frm: Optional[datetime] = Query(None, alias="from"), to: Optional[datetime] = None,
                   scope: Optional[str] = None, user: Principal = Depends(_read), db: Session = Depends(get_db)):
    b = _bundle(db, user, range, frm, to)
    try:
        n, sc, ana = _scope_node_loss(b, scope)
    except KeyError:
        raise not_found(f"No loss data for scope '{scope}'", "unknown_scope")
    by_level: dict = {}
    for nl in b.analysis.nodes.values():
        d = by_level.setdefault(nl.level, {"count": 0, "critical": 0, "warning": 0, "normal": 0, "unknown": 0})
        d["count"] += 1
        d[nl.severity] = d.get(nl.severity, 0) + 1
    k = {"input_kwh": n.input_kwh, "billed_kwh": n.billed_kwh, "delivered_to_meters_kwh": None, "total_loss_kwh": n.cumulative_loss_kwh, "total_loss_pct": n.cumulative_loss_pct,
         "technical_kwh": n.technical_cum_kwh, "technical_pct": n.technical_loss_pct, "commercial_kwh": n.commercial_loss_kwh, "commercial_pct": n.commercial_loss_pct,
         "atc_loss_pct": n.atc_loss_pct, "severity": n.severity, "suspected_cause": n.suspected_cause, "flags": n.flags, "technical_breakdown": n.technical_breakdown}
    if scope in (None, "network") and b.hourly["delivered"].size:
        k["delivered_to_meters_kwh"] = float(b.hourly["delivered"].sum())
    return _ok({"data_class": "calculated", "scope": {"kind": sc["kind"], "id": sc["id"], "name": sc["name"]}, "window": b.window.to_dict(), "kpis": k,
                "by_level": by_level, "regions": {lv: L.regions(b, lv) for lv in ("region", "zone", "circle", "division")},
                "validation": b.validation, "billing": b.billing, "excluded": b.excluded[:30], "warnings": b.warnings,
                "thresholds_pct": {lv: {"warning": w, "critical": c} for lv, (w, c) in b.cfg.thresholds.items()},
                "atc_basis": "AT&C = (1 - billed/input) x 100 assuming 100% collection efficiency (no collection data integrated)",
                "method": L.__doc__.strip(), "compute_ms": b.compute_ms})


_SORT = {"loss_pct": "cumulative_loss_pct", "technical_pct": "technical_loss_pct", "commercial_pct": "commercial_loss_pct", "input_kwh": "input_kwh", "atc_pct": "atc_loss_pct",
         "name": "name", "id": "id", "stage_pct": "stage_loss_pct", "loading": "peak_loading_pct", "loss_kwh": "cumulative_loss_kwh", "commercial_kwh": "commercial_loss_kwh"}


@router.get("/losses/ranking")
def losses_ranking(level: str = Query("feeder", pattern="^(substation|feeder|dt)$"), sort: str = "-loss_pct", severity: Optional[str] = None, q: Optional[str] = None,
                   zone: Optional[str] = None, substation_id: Optional[str] = None, page: int = Query(1, ge=1), page_size: int = Query(25, ge=1, le=200),
                   range: Optional[str] = Query("24h"), frm: Optional[datetime] = Query(None, alias="from"), to: Optional[datetime] = None,
                   user: Principal = Depends(_read), db: Session = Depends(get_db)):
    b = _bundle(db, user, range, frm, to)
    rows = [L.node_view(b, nl.id) for nl in b.analysis.nodes.values() if nl.level == level]
    if severity:
        rows = [r for r in rows if r["severity"] in severity.split(",")]
    if q:
        ql = q.lower()
        rows = [r for r in rows if ql in (r["id"] or "").lower() or ql in (r.get("name") or "").lower()]
    if zone:
        rows = [r for r in rows if r.get("zone") == zone]
    if substation_id:
        rows = [r for r in rows if (r.get("substation_id") == substation_id) or r["id"] == substation_id]
    desc = sort.startswith("-")
    key = _SORT.get(sort.lstrip("-+"), "cumulative_loss_pct")
    present = [r for r in rows if r.get(key) is not None]
    absent = [r for r in rows if r.get(key) is None]
    present.sort(key=lambda r: r[key], reverse=desc)
    rows = present + absent
    total = len(rows)
    facets = {s: sum(1 for r in rows if r["severity"] == s) for s in ("critical", "warning", "normal", "unknown")}
    items = rows[(page - 1) * page_size: page * page_size]
    return _ok({"data_class": "calculated", "level": level, "items": items, "total": total, "page": page, "page_size": page_size, "facets": facets,
                "window": b.window.to_dict(), "warnings": b.warnings[:5]})


@router.get("/losses/hotspots")
def losses_hotspots(level: Optional[str] = None, top_n: int = Query(10, ge=1, le=50), min_severity: str = Query("warning", pattern="^(warning|critical)$"),
                    range: Optional[str] = Query("24h"), frm: Optional[datetime] = Query(None, alias="from"), to: Optional[datetime] = None,
                    user: Principal = Depends(_read), db: Session = Depends(get_db)):
    b = _bundle(db, user, range, frm, to)
    hs = rank_hotspots(b.analysis, level=level, top_n=top_n, min_severity=min_severity)
    for h in hs:
        ex = b.extra.get(h["id"], {})
        h.update({"lat": ex.get("lat"), "lon": ex.get("lon"), "asset_type": (b.net.assets.get(h["id"]) or {}).get("asset_type"),
                  "gis_link": f"/gis?layer=losses&asset={h['id']}"})
    return _ok({"data_class": "calculated", "items": hs, "window": b.window.to_dict()})


@router.get("/losses/node/{asset_id}")
def losses_node(asset_id: str, range: Optional[str] = Query("24h"), frm: Optional[datetime] = Query(None, alias="from"), to: Optional[datetime] = None,
                user: Principal = Depends(_read), db: Session = Depends(get_db)):
    b = _bundle(db, user, range, frm, to)
    if asset_id not in b.analysis.nodes:
        raise not_found(f"No loss analysis for '{asset_id}' (not in scope, or its energy registers are incomplete).", "node_not_found")
    v = L.node_view(b, asset_id)
    node = b.nodes.get(asset_id)
    kids = []
    if node is not None:
        for c in node.children:
            kids.append(L.node_view(b, c.id))
        kids.sort(key=lambda r: -(r.get("cumulative_loss_pct") or -1))
    trend = None
    if b.feeder_stage_pct is not None and asset_id in b.feeder_stage_pct.index:
        row = b.feeder_stage_pct.loc[asset_id]
        trend = [{"t": t.isoformat(), "stage_loss_pct": (None if v != v else float(v))} for t, v in row.items()]
    return _ok({"data_class": "calculated", "node": v, "children": kids[:60], "n_children": len(kids), "feeder_stage_loss_trend": trend, "window": b.window.to_dict(),
                "method_note": "stage loss = input - sum of children's input (measured); technical = nameplate/I2R estimate; commercial = (input - billed) - technical (residual)."})


@router.get("/losses/sankey")
def losses_sankey(scope: Optional[str] = None, depth: Optional[int] = Query(None, ge=1, le=3), range: Optional[str] = Query("24h"),
                  frm: Optional[datetime] = Query(None, alias="from"), to: Optional[datetime] = None, user: Principal = Depends(_read), db: Session = Depends(get_db)):
    b = _bundle(db, user, range, frm, to)
    try:
        return _ok(L.sankey_for(b, scope, depth))
    except KeyError:
        raise not_found(f"No energy-balance data for scope '{scope}'", "unknown_scope")


@router.get("/losses/trend")
def losses_trend(bucket: str = Query("auto", pattern="^(auto|hour|day)$"), range: Optional[str] = Query("24h"), frm: Optional[datetime] = Query(None, alias="from"),
                 to: Optional[datetime] = None, user: Principal = Depends(_read), db: Session = Depends(get_db)):
    return _ok(L.trend(_bundle(db, user, range, frm, to), bucket))


@router.get("/losses/screens")
def losses_screens(limit: int = Query(50, ge=1, le=200), range: Optional[str] = Query("24h"), frm: Optional[datetime] = Query(None, alias="from"), to: Optional[datetime] = None,
                   user: Principal = Depends(_read), db: Session = Depends(get_db)):
    return _ok(SC.theft_screens(_bundle(db, user, range, frm, to), limit))


@router.get("/losses/load-factor")
def losses_load_factor(scope: Optional[str] = None, range: Optional[str] = Query("24h"), frm: Optional[datetime] = Query(None, alias="from"), to: Optional[datetime] = None,
                       user: Principal = Depends(_read), db: Session = Depends(get_db)):
    return _ok(L.load_factor(db, _bundle(db, user, range, frm, to), scope))


@router.get("/losses/regions")
def losses_regions(group_by: str = Query("zone", pattern="^(region|zone|circle|division)$"), range: Optional[str] = Query("24h"), frm: Optional[datetime] = Query(None, alias="from"),
                   to: Optional[datetime] = None, user: Principal = Depends(_read), db: Session = Depends(get_db)):
    b = _bundle(db, user, range, frm, to)
    return _ok({"data_class": "calculated", "group_by": group_by, "items": L.regions(b, group_by), "window": b.window.to_dict()})


@router.get("/losses/geo")
def losses_geo(level: str = Query("feeder", pattern="^(substation|feeder|dt)$"), range: Optional[str] = Query("24h"), frm: Optional[datetime] = Query(None, alias="from"),
               to: Optional[datetime] = None, user: Principal = Depends(_read), db: Session = Depends(get_db)):
    """GeoJSON loss attribution (feeders as routes, DTs/substations as points) coloured by severity — for the GIS 'Power Losses' layer."""
    b = _bundle(db, user, range, frm, to)
    ids = [nl.id for nl in b.analysis.nodes.values() if nl.level == level]
    geo = {}
    if level == "feeder" and ids:
        geo = {r[0]: r[1] for r in db.execute(text("SELECT asset_id, geojson FROM assets WHERE asset_id = ANY(:i)"), {"i": ids}).all()}
    feats = []
    for i in ids:
        v = L.node_view(b, i)
        g = geo.get(i)
        if not g and v.get("lat") is not None and v.get("lon") is not None:
            g = {"type": "Point", "coordinates": [v["lon"], v["lat"]]}
        if not g:
            continue
        feats.append({"type": "Feature", "geometry": g, "properties": {
            "asset_id": i, "name": v.get("name"), "level": level, "severity": v["severity"], "color": SEV_COLORS.get(v["severity"], "#8b95a1"),
            "loss_pct": v.get("cumulative_loss_pct"), "technical_pct": v.get("technical_loss_pct"), "commercial_pct": v.get("commercial_loss_pct"),
            "input_kwh": v.get("input_kwh"), "suspected_cause": v.get("suspected_cause"), "substation_id": v.get("substation_id")}})
    return _ok({"type": "FeatureCollection", "features": feats, "data_class": "calculated", "window": b.window.to_dict()})


def _export(rows: list[dict], cols: list[tuple], title: str, fmt: str, window: dict, user: Principal, db: Session, entity: str) -> Response:
    audit.record(db, user, "analytics.export", "analytics", entity, after={"format": fmt, "rows": len(rows), "title": title})
    db.commit()
    if fmt == "csv":
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow([c[1] for c in cols])
        for r in rows:
            w.writerow(["" if r.get(c[0]) is None else r.get(c[0]) for c in cols])
        return Response(buf.getvalue().encode("utf-8-sig"), media_type="text/csv", headers={"Content-Disposition": f'attachment; filename="{entity}.csv"'})
    spec = ReportSpec(title=title, subtitle=f"{window.get('from')} to {window.get('to')}", generated_by=user.username, filters={"window_hours": window.get("hours")},
                      sections=[TableSection(title=title, columns=[Column(key=c[0], label=c[1], format=(c[2] if len(c) > 2 else None)) for c in cols], rows=san(rows),
                                             provenance=Provenance(data_class="calculated", source="energy registers (SCADA/AMI) + billing", as_of=str(window.get("to"))))])
    out = render(spec, "xlsx")
    return Response(out.content, media_type=out.media_type, headers={"Content-Disposition": f'attachment; filename="{entity}.xlsx"'})


@router.get("/losses/export")
def losses_export(level: str = Query("feeder", pattern="^(substation|feeder|dt)$"), format: str = Query("xlsx", pattern="^(csv|xlsx)$"), range: Optional[str] = Query("24h"),
                  frm: Optional[datetime] = Query(None, alias="from"), to: Optional[datetime] = None, user: Principal = Depends(_read), db: Session = Depends(get_db)):
    b = _bundle(db, user, range, frm, to)
    rows = [L.node_view(b, nl.id) for nl in b.analysis.nodes.values() if nl.level == level]
    rows.sort(key=lambda r: -(r.get("cumulative_loss_pct") or -1))
    cols = [("id", "ID"), ("name", "Name"), ("zone", "Zone"), ("input_kwh", "Input kWh", "#,##0"), ("billed_kwh", "Billed kWh", "#,##0"), ("cumulative_loss_kwh", "Total loss kWh", "#,##0"),
            ("cumulative_loss_pct", "Total loss %", '0.00"%"'), ("technical_loss_pct", "Technical % (est.)", '0.00"%"'), ("commercial_loss_pct", "Commercial % (residual)", '0.00"%"'),
            ("atc_loss_pct", "AT&C %", '0.00"%"'), ("severity", "Severity"), ("suspected_cause", "Suspected cause")]
    return _export(rows, cols, f"{level.upper()} loss analysis", format, b.window.to_dict(), user, db, f"loss_{level}")


# ====================================================================================================== ENERGY
def _ckey(user_net_scope: str) -> str:
    return user_net_scope


def _energy_cached(kind: str, db: Session, user: Principal, params: dict, fn):
    net = load_net(db, user)
    payload, meta = cached(f"energy:{kind}", net.scope_key, params, 60.0, fn)
    return _ok(payload, meta)


@router.get("/energy/summary")
def energy_summary(range: Optional[str] = Query("24h"), frm: Optional[datetime] = Query(None, alias="from"), to: Optional[datetime] = None, scope: Optional[str] = None,
                   user: Principal = Depends(_read), db: Session = Depends(get_db)):
    return _energy_cached("summary", db, user, {"r": range, "f": frm, "t": to, "s": scope}, lambda: EN.source_mix(db, user, range, frm, to, scope))


@router.get("/energy/periods")
def energy_periods(scope: Optional[str] = None, user: Principal = Depends(_read), db: Session = Depends(get_db)):
    return _energy_cached("periods", db, user, {"s": scope}, lambda: EN.period_table(db, user, scope))


@router.get("/energy/der")
def energy_der(range: Optional[str] = Query("24h"), frm: Optional[datetime] = Query(None, alias="from"), to: Optional[datetime] = None, scope: Optional[str] = None,
               user: Principal = Depends(_read), db: Session = Depends(get_db)):
    return _energy_cached("der", db, user, {"r": range, "f": frm, "t": to, "s": scope}, lambda: EN.der_performance(db, user, range, frm, to, scope))


@router.get("/energy/categories")
def energy_categories(month: Optional[str] = Query(None, pattern=r"^\d{4}-\d{2}$"), user: Principal = Depends(_read), db: Session = Depends(get_db)):
    return _energy_cached("categories", db, user, {"m": month}, lambda: EN.consumption_by_category(db, user, month))


@router.get("/energy/loadflow-sources")
def energy_lf_sources(scope: str = Query("network", pattern="^(network|substation|feeder)$"), scope_id: Optional[str] = None, user: Principal = Depends(_read),
                      db: Session = Depends(get_db)):
    return _ok(EN.loadflow_sources(db, scope, scope_id))


@router.get("/energy/export")
def energy_export(range: Optional[str] = Query("24h"), frm: Optional[datetime] = Query(None, alias="from"), to: Optional[datetime] = None, scope: Optional[str] = None,
                  format: str = Query("xlsx", pattern="^(csv|xlsx)$"), user: Principal = Depends(_read), db: Session = Depends(get_db)):
    m = EN.source_mix(db, user, range, frm, to, scope)
    rows = san(m["timeline"]["points"])
    cols = [("t", "Period"), ("grid", "Grid import kWh", "#,##0"), ("solar", "Solar kWh", "#,##0"), ("bess_discharge", "Battery discharge kWh", "#,##0"),
            ("bess_charge", "Battery charge kWh", "#,##0"), ("demand", "Demand served kWh", "#,##0")]
    return _export(rows, cols, f"Energy by source - {m['scope']['name']}", format, san(m["window"]), user, db, "energy_by_source")


# ====================================================================================================== FORECAST / ANOMALY / HEALTH
@router.get("/forecast")
def forecast(scope: str = Query("network", description="asset id or network | zone:Z1 | substation:SS01"), metric: str = Query("p_kw"), horizon_h: int = Query(24, ge=1, le=96),
             history_days: Optional[float] = Query(None, ge=2, le=120), refresh: bool = False, user: Principal = Depends(_read), db: Session = Depends(get_db)):
    net = load_net(db, user)
    payload, meta = cached("forecast", net.scope_key, {"s": scope, "m": metric, "h": horizon_h, "d": history_days}, 300.0,
                           lambda: FC.run_forecast(db, user, scope, metric, horizon_h, history_days), refresh=refresh)
    return _ok(payload, meta)


@router.get("/overloads")
def overloads(horizon_h: int = Query(24, ge=1, le=96), min_risk: str = Query("low", pattern="^(none|low|medium|high)$"), types: Optional[str] = None, refresh: bool = False,
              user: Principal = Depends(_read), db: Session = Depends(get_db)):
    net = load_net(db, user)
    tl = [t for t in (types or "").split(",") if t] or None
    payload, meta = heavy("overloads", net.scope_key, {"h": horizon_h, "r": min_risk, "t": tl}, 600.0,
                          lambda s: FC.overload_screen(s, user, horizon_h, None, min_risk, tl), refresh=refresh, persist=True)
    return _ok(payload if payload is not None else _computing_body(meta), meta)


@router.get("/anomalies")
def anomalies(kind: str = Query("loading", pattern="^(voltage|loading|consumption|losses)$"), limit: int = Query(40, ge=1, le=200), refresh: bool = False,
              user: Principal = Depends(_read), db: Session = Depends(get_db)):
    net = load_net(db, user)
    payload, meta = heavy("anomalies", net.scope_key, {"k": kind, "l": limit}, 600.0, lambda s: FC.anomaly_scan(s, user, kind, limit), refresh=refresh, persist=True)
    return _ok(payload if payload is not None else _computing_body(meta), meta)


def _computing_body(meta: dict) -> dict:
    """Body returned while a heavy analysis has not produced its first result (HTTP 200; clients show a banner and poll `cache.retry_after_s`)."""
    return {"computing": bool(meta.get("computing")), "error": meta.get("error"), "message": meta.get("message"), "items": [], "total": 0}


def _health_payload(db: Session, user: Principal, refresh: bool = False):
    net = load_net(db, user)
    return heavy("health", net.scope_key, {"k": "all"}, 600.0, lambda s: FC.health_scan(s, user, "all"), refresh=refresh, persist=True)


@router.get("/health")
def health(kind: str = Query("all", pattern="^(all|power|distribution)$"), risk: Optional[str] = None, q: Optional[str] = None, limit: int = Query(100, ge=1, le=300),
           refresh: bool = False, user: Principal = Depends(_read), db: Session = Depends(get_db)):
    payload, meta = _health_payload(db, user, refresh)
    if payload is None:
        return _ok(_computing_body(meta), meta)
    items = payload.get("items", [])
    if kind != "all":
        want = "power_transformer" if kind == "power" else "distribution_transformer"
        items = [i for i in items if i.get("asset_type") == want]
    if risk:
        rs = set(risk.split(","))
        items = [i for i in items if i.get("risk_class") in rs]
    if q:
        ql = q.lower()
        items = [i for i in items if ql in i["asset_id"].lower() or ql in (i.get("name") or "").lower()]
    out = {k: v for k, v in payload.items() if k not in ("details", "items")}
    out.update({"items": items[:limit], "total": len(items)})
    return _ok(out, meta)


@router.get("/health/{asset_id}")
def health_detail(asset_id: str, user: Principal = Depends(_read), db: Session = Depends(get_db)):
    payload, meta = _health_payload(db, user)
    if payload is None:
        return _ok(_computing_body(meta), meta, status_code=202)
    d = (payload.get("details") or {}).get(asset_id)
    if d is None:
        raise not_found(f"No health assessment for '{asset_id}'", "health_not_found")
    net = load_net(db, user)
    row = next((i for i in payload["items"] if i["asset_id"] == asset_id), {})
    return _ok({"data_class": "calculated", "asset": FC._ref(net, asset_id), "summary": row, "assessment": d,
                "caveat": "Heuristic health index; remaining life is indicative, not a condition-based assessment."}, meta)


@router.get("/status")
def status(user: Principal = Depends(_read), db: Session = Depends(get_db)):
    span = W.type_span(db, ["substation", "feeder", "distribution_transformer", "power_transformer", "smart_meter", "solar_pv", "bess"])
    now = db.execute(text("SELECT max(ts) FROM telemetry_latest")).scalar()
    cover = {t: {"first": v["first"], "last": v["last"], "days": round((v["last"] - v["first"]).total_seconds() / 86400, 2)} for t, v in span.items()}
    ht_days = max((v["days"] for t, v in cover.items() if t != "smart_meter"), default=0.0)
    return _ok({"data_coverage": cover, "ht_history_days": ht_days, "forecast_engine_min_days": FC.ENGINE_MIN_DAYS,
                "forecast_mode": "validated engine" if ht_days >= FC.ENGINE_MIN_DAYS else "seasonal-profile projection (limited history)",
                "latest_telemetry": now, "cached_results": status_rows(), "refresh_min": ss.get_setting("analytics.refresh_min", 30)})


@router.post("/refresh", status_code=202)
def refresh(user: Principal = Depends(_manage), db: Session = Depends(get_db)):
    from app.modules.analytics.hooks import refresh_all
    threading.Thread(target=refresh_all, name="analytics-refresh-now", daemon=True).start()
    audit.record(db, user, "analytics.refresh", "analytics", "all")
    db.commit()
    return {"started": True}
