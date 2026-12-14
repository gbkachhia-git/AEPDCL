"""Read-class tools: platform data an agent may look at (scope-filtered through the acting user)."""
from __future__ import annotations

from typing import Any, Optional

import pandas as pd
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select

from app.core import settings_service as ss
from app.models.assets import Asset, AssetConnection, Consumer
from app.models.telemetry import TelemetryLatest
from app.modules.agents import simclient
from app.modules.agents.common import KEY_VALUES, anchor, describe_stats, get_asset, latest_compact, num, pick, series_df, utc_iso
from app.modules.agents.proposals import asset_in_scope
from app.modules.agents.tools import ToolCtx, ToolError, ToolOut, tool
from app.modules.assets import connectivity as conn
from app.modules.telemetry import repository as repo

LOAD_TYPES = ("distribution_transformer", "power_transformer", "feeder")


def _scoped(ctx: ToolCtx, asset_id: str) -> None:
    if not asset_in_scope(ctx.db, ctx.user, asset_id):
        raise ToolError(f"asset '{asset_id}' is outside your data scope")


def _tel(ctx: ToolCtx, asset_id: str) -> Optional[dict]:
    return latest_compact(repo.latest_for_asset(ctx.db, asset_id))


def _ties_of(ctx: ToolCtx, feeder_id: str) -> list[dict[str, Any]]:
    """Normally-open tie switches reachable from the feeder or any of its DTs (ties attach at DT ends in the registry)."""
    db = ctx.db
    ends = [feeder_id] + list(db.scalars(select(Asset.asset_id).where(Asset.feeder_id == feeder_id, Asset.asset_type == "distribution_transformer", Asset.deleted_at.is_(None))))
    edges = db.scalars(select(AssetConnection).where(AssetConnection.connection_type == "tie", or_(AssetConnection.from_asset_id.in_(ends), AssetConnection.to_asset_id.in_(ends)))).all()
    endset = set(ends)
    sw_ids = {e for c in edges for e in (c.from_asset_id, c.to_asset_id) if e not in endset}
    state_of = {c.from_asset_id if c.from_asset_id in sw_ids else c.to_asset_id: c for c in edges}
    rows = db.scalars(select(Asset).where(Asset.asset_id.in_(sw_ids), Asset.asset_type.in_(("switch", "circuit_breaker", "isolator")), Asset.deleted_at.is_(None)).order_by(Asset.asset_id)).all() if sw_ids else []
    return [{"switch_id": a.asset_id, "name": a.name, "state": a.switch_state or state_of[a.asset_id].state, "normally_open": bool(state_of[a.asset_id].normally_open)} for a in rows]


# ============================================================================================ assets
class AssetIn(BaseModel):
    asset_id: str


@tool("assets.get", kind="read", permission="assets:read", input_model=AssetIn,
      description="Asset master data (type, rating, voltage level, status, health) plus its latest telemetry.")
def assets_get(ctx: ToolCtx, a: AssetIn) -> ToolOut:
    _scoped(ctx, a.asset_id)
    ast = get_asset(ctx.db, a.asset_id)
    attrs = ast.attrs or {}
    out = {"asset_id": ast.asset_id, "asset_type": ast.asset_type, "name": ast.name, "voltage_kv": ast.voltage_kv, "rated_kva": ast.rated_kva,
           "rated_a": ast.rated_a, "status": ast.status, "switch_state": ast.switch_state, "health_score": ast.health_score,
           "substation_id": ast.substation_id, "feeder_id": ast.feeder_id, "parent_asset_id": ast.parent_asset_id, "lat": ast.lat, "lon": ast.lon,
           "commissioned_on": str(ast.commissioned_on) if ast.commissioned_on else None,
           "attrs": pick(attrs, ("manufacturer", "install_year", "cooling", "z_pct", "conductor", "category", "synthetic", "pcu_kw", "pfe_kw")),
           "telemetry": _tel(ctx, a.asset_id)}
    return ToolOut(out, f"{ast.asset_type} {ast.name}: rated {ast.rated_kva or ast.rated_a} , loading {(out['telemetry'] or {}).get('loading_pct')}%", data_class="measured",
                   evidence={"source": "assets+telemetry_latest"})


@tool("assets.context", kind="read", permission="assets:read", input_model=AssetIn,
      description="Where an asset sits: upstream chain (breaker/feeder/power transformer/substation) with live loading, sibling DTs on the feeder and tie switches.")
def assets_context(ctx: ToolCtx, a: AssetIn) -> ToolOut:
    _scoped(ctx, a.asset_id)
    ast = get_asset(ctx.db, a.asset_id)
    up = conn.traverse(ctx.db, a.asset_id, "up", depth=12)
    chain = []
    for n in sorted(up["nodes"], key=lambda n: n["depth"]):
        if n["asset_id"] == a.asset_id:
            continue
        if n["asset_type"] in ("feeder", "power_transformer", "substation", "circuit_breaker", "grid_source", "busbar"):
            row = {"asset_id": n["asset_id"], "asset_type": n["asset_type"], "name": n["name"], "depth": n["depth"]}
            if n["asset_type"] in LOAD_TYPES:
                row["telemetry"] = _tel(ctx, n["asset_id"])
            chain.append(row)
    feeder_id = ast.asset_id if ast.asset_type == "feeder" else ast.feeder_id
    siblings: list[dict] = []
    ties: list[dict] = []
    if feeder_id:
        ids = list(ctx.db.scalars(select(Asset.asset_id).where(Asset.feeder_id == feeder_id, Asset.asset_type == "distribution_transformer", Asset.deleted_at.is_(None)).order_by(Asset.asset_id)))
        tmap = {i["asset_id"]: i for i in repo.latest(ctx.db, asset_ids=ids)} if ids else {}
        siblings = [{"asset_id": i, "telemetry": latest_compact(tmap.get(i))} for i in ids]
        ties = _ties_of(ctx, feeder_id)
    out = {"asset_id": a.asset_id, "asset_type": ast.asset_type, "feeder_id": feeder_id, "substation_id": ast.substation_id, "upstream": chain,
           "sibling_dts": siblings, "tie_switches": ties}
    return ToolOut(out, f"{a.asset_id} is on feeder {feeder_id} / substation {ast.substation_id}; {len(chain)} upstream elements, {len(siblings)} DTs on the feeder, {len(ties)} tie point(s)",
                   data_class="measured", evidence={"source": "asset_connections+telemetry_latest"})


class ConsumersIn(BaseModel):
    asset_id: str
    top: int = Field(10, ge=0, le=50)


@tool("assets.consumers", kind="read", permission="assets:read", input_model=ConsumersIn,
      description="Consumers supplied through an asset (DT, feeder, power transformer, substation): count, category mix, connected load, largest consumers.")
def assets_consumers(ctx: ToolCtx, a: ConsumersIn) -> ToolOut:
    _scoped(ctx, a.asset_id)
    ast = get_asset(ctx.db, a.asset_id)
    if ast.asset_type == "distribution_transformer":
        cond = Consumer.dt_id == ast.asset_id
    elif ast.asset_type == "feeder":
        cond = Consumer.feeder_id == ast.asset_id
    elif ast.asset_type == "substation":
        cond = Consumer.substation_id == ast.asset_id
    else:
        imp = conn.impact(ctx.db, ast.asset_id)
        dts = imp.get("affected_dts") or [""]
        cond = Consumer.dt_id.in_(dts)
    rows = ctx.db.execute(select(Consumer.category, func.count(), func.coalesce(func.sum(Consumer.connected_load_kw), 0)).where(cond).group_by(Consumer.category)).all()
    by_cat = {(c or "unknown"): {"consumers": int(n), "connected_kw": num(kw, 1)} for c, n, kw in rows}
    total = sum(v["consumers"] for v in by_cat.values())
    top = ctx.db.execute(select(Consumer.consumer_id, Consumer.name, Consumer.category, Consumer.connected_load_kw).where(cond).order_by(Consumer.connected_load_kw.desc().nullslast()).limit(a.top)).all()
    out = {"asset_id": a.asset_id, "consumers": total, "connected_kw": num(sum(v["connected_kw"] or 0 for v in by_cat.values()), 1), "by_category": by_cat,
           "largest": [{"consumer_id": c, "name": n, "category": cat, "connected_kw": num(kw, 1)} for c, n, cat, kw in top]}
    return ToolOut(out, f"{total} consumer(s) behind {a.asset_id} ({', '.join(f'{k}:{v['consumers']}' for k, v in by_cat.items())})", data_class="measured",
                   evidence={"source": "consumers (billing/CIS master)"})


# ============================================================================================ topology
@tool("topology.impact", kind="read", permission="assets:read", input_model=AssetIn,
      description="Everything that loses supply if this asset is out (downstream traversal honouring open switches) and the consumers behind it.")
def topology_impact(ctx: ToolCtx, a: AssetIn) -> ToolOut:
    _scoped(ctx, a.asset_id)
    imp = conn.impact(ctx.db, a.asset_id)
    ids = imp.get("affected_asset_ids", [])
    out = {"asset_id": a.asset_id, "affected_asset_count": len(ids), "affected_dts": imp.get("affected_dts", []), "affected_meters": imp.get("affected_meters"),
           "affected_consumers": imp.get("affected_consumers"), "boundary": imp.get("boundary", [])[:20], "sample_assets": ids[:40]}
    return ToolOut(out, f"{len(imp.get('affected_dts', []))} DT(s), {imp.get('affected_consumers')} consumer(s) depend on {a.asset_id}", data_class="calculated",
                   evidence={"method": "connectivity downstream traversal (open switches/ties respected)"})


class FeederIn(BaseModel):
    feeder_id: str


@tool("topology.ties", kind="read", permission="assets:read", input_model=FeederIn,
      description="Alternate supply paths of a feeder: normally-open tie switches in the registry plus the simulator's spare-capacity estimate per tie.")
def topology_ties(ctx: ToolCtx, a: FeederIn) -> ToolOut:
    _scoped(ctx, a.feeder_id)
    ties = _ties_of(ctx, a.feeder_id)
    sim_paths, sim_error = [], None
    try:
        sim_paths = (ctx.sim or simclient.get_client()).alternate_paths(a.feeder_id).get("paths", [])
    except ToolError as e:
        sim_error = str(e)
    out = {"feeder_id": a.feeder_id, "registry_ties": ties, "simulator_paths": sim_paths, "simulator_error": sim_error}
    feas = [p for p in sim_paths if p.get("feasible")]
    return ToolOut(out, f"{len(ties)} tie switch(es) in the registry; simulator reports {len(feas)} feasible alternate path(s)" + (f" (simulator unavailable: {sim_error})" if sim_error else ""),
                   data_class="simulator", confidence=0.85 if sim_paths else 0.5,
                   confidence_basis="capacity estimate comes from the simulator's switching model; registry ties are static topology",
                   evidence={"source": "asset_connections(tie) + simulator /switching/alternate-paths"})


# ============================================================================================ telemetry
class LatestIn(BaseModel):
    asset_ids: Optional[list[str]] = None
    asset_type: Optional[str] = None
    feeder_id: Optional[str] = None
    substation_id: Optional[str] = None
    limit: int = Field(200, ge=1, le=1000)


@tool("telemetry.latest", kind="read", permission="telemetry:read", input_model=LatestIn, description="Latest RMS measurements (measured) for assets, by id list / type / feeder / substation.")
def telemetry_latest(ctx: ToolCtx, a: LatestIn) -> ToolOut:
    items = repo.latest(ctx.db, asset_ids=a.asset_ids, asset_type=a.asset_type, feeder_id=a.feeder_id, substation_id=a.substation_id, limit=a.limit)
    rows = [{"asset_id": i["asset_id"], "asset_type": i["asset_type"], "name": i["name"], **(latest_compact(i) or {})} for i in items if asset_in_scope(ctx.db, ctx.user, i["asset_id"])]
    return ToolOut({"count": len(rows), "items": rows}, f"{len(rows)} latest measurement(s)", data_class="measured", evidence={"source": "telemetry_latest", "as_of": utc_iso(anchor(ctx.db))})


class OverloadedIn(BaseModel):
    threshold_pct: float = Field(100.0, ge=0, le=1000)
    types: list[str] = list(LOAD_TYPES)
    limit: int = Field(25, ge=1, le=200)


@tool("telemetry.overloaded", kind="read", permission="telemetry:read", input_model=OverloadedIn,
      description="Transformers/feeders whose measured loading is at or above a threshold (default 100 %), worst first. Stale readings are excluded.")
def telemetry_overloaded(ctx: ToolCtx, a: OverloadedIn) -> ToolOut:
    stale = float(ss.get_setting("telemetry.stale_after_s", 120))
    rows = ctx.db.execute(select(TelemetryLatest, Asset.name, Asset.rated_kva, Asset.feeder_id, Asset.substation_id).join(Asset, Asset.asset_id == TelemetryLatest.asset_id)
                          .where(TelemetryLatest.asset_type.in_(a.types), TelemetryLatest.loading_pct >= a.threshold_pct, Asset.deleted_at.is_(None))
                          .order_by(TelemetryLatest.loading_pct.desc()).limit(a.limit * 3)).all()
    now = anchor(ctx.db)
    items = []
    for t, name, kva, feeder, sub in rows:
        if t.last_seen_at and (now - t.last_seen_at).total_seconds() > stale * 3:
            continue
        if not asset_in_scope(ctx.db, ctx.user, t.asset_id):
            continue
        items.append({"asset_id": t.asset_id, "asset_type": t.asset_type, "name": name, "loading_pct": num(t.loading_pct, 1), "rated_kva": kva, "s_kva": num(t.s_kva, 1),
                      "v_pu": num(t.v_pu, 4), "temp_c": num(t.temp_c, 1), "feeder_id": feeder, "substation_id": sub})
        if len(items) >= a.limit:
            break
    return ToolOut({"threshold_pct": a.threshold_pct, "count": len(items), "items": items},
                   f"{len(items)} asset(s) at or above {a.threshold_pct:.0f}% loading" + (f"; worst {items[0]['asset_id']} at {items[0]['loading_pct']}%" if items else ""),
                   data_class="measured", evidence={"source": "telemetry_latest", "as_of": utc_iso(now)})


class VoltIn(BaseModel):
    types: list[str] = ["distribution_transformer", "feeder", "substation"]
    limit: int = Field(40, ge=1, le=300)


@tool("telemetry.voltage_violations", kind="read", permission="telemetry:read", input_model=VoltIn,
      description="Assets whose measured voltage is outside the configured normal band (under/over), with the severity class from /settings/thresholds.")
def telemetry_voltage_violations(ctx: ToolCtx, a: VoltIn) -> ToolOut:
    now = anchor(ctx.db)
    stale = float(ss.get_setting("telemetry.stale_after_s", 120))
    rows = ctx.db.execute(select(TelemetryLatest, Asset.name, Asset.feeder_id, Asset.substation_id).join(Asset, Asset.asset_id == TelemetryLatest.asset_id)
                          .where(TelemetryLatest.asset_type.in_(a.types), TelemetryLatest.v_pu.is_not(None), Asset.deleted_at.is_(None))).all()
    viol, n_under, n_over = [], 0, 0
    for t, name, feeder, sub in rows:
        if t.supply_ok is False or (t.v_pu or 0) < 0.2:
            continue  # de-energised assets are an outage matter, not a voltage violation
        if t.last_seen_at and (now - t.last_seen_at).total_seconds() > stale * 3:
            continue
        cls = ss.classify_voltage(t.v_pu)
        if cls == "normal":
            continue
        if not asset_in_scope(ctx.db, ctx.user, t.asset_id):
            continue
        under = t.v_pu < 1.0
        n_under += under
        n_over += (not under)
        viol.append({"asset_id": t.asset_id, "asset_type": t.asset_type, "name": name, "v_pu": num(t.v_pu, 4), "class": cls, "direction": "under" if under else "over",
                     "feeder_id": feeder, "substation_id": sub, "loading_pct": num(t.loading_pct, 1)})
    viol.sort(key=lambda r: abs(r["v_pu"] - 1.0), reverse=True)
    return ToolOut({"count": len(viol), "undervoltage": n_under, "overvoltage": n_over, "items": viol[:a.limit], "thresholds": ss.thresholds().get("voltage")},
                   f"{len(viol)} voltage violation(s): {n_under} under, {n_over} over" + (f"; worst {viol[0]['asset_id']} at {viol[0]['v_pu']} pu" if viol else ""),
                   data_class="measured", evidence={"source": "telemetry_latest", "as_of": utc_iso(now), "thresholds": ss.thresholds().get("voltage")})


class SeriesIn(BaseModel):
    asset_id: str
    fields: list[str] = ["loading_pct"]
    hours: float = Field(24.0, ge=0.25, le=24 * 30)
    bucket: str = "15m"


@tool("telemetry.series_summary", kind="read", permission="telemetry:read", input_model=SeriesIn,
      description="Historical measurements of one asset: statistics per field, time above loading thresholds, and a down-sampled series.")
def telemetry_series_summary(ctx: ToolCtx, a: SeriesIn) -> ToolOut:
    _scoped(ctx, a.asset_id)
    df = series_df(ctx.db, a.asset_id, a.fields, a.hours, a.bucket)
    if df.empty:
        return ToolOut({"asset_id": a.asset_id, "points": 0, "stats": {}}, f"no history for {a.asset_id} in the last {a.hours:g} h", data_class="measured",
                       confidence=0.0, confidence_basis="no samples")
    stats = {f: describe_stats(df[f]) for f in a.fields if f in df}
    extra: dict[str, Any] = {}
    if "loading_pct" in df:
        th = ss.thresholds().get("loading", {})
        step_h = (df.index[1] - df.index[0]).total_seconds() / 3600 if len(df) > 1 else 0.25
        for label, lim in (("above_80", th.get("normal_max", 80)), ("above_90", th.get("warning_max", 90)), ("above_100", th.get("high_max", 100))):
            extra[f"hours_{label}"] = num(float((df["loading_pct"] > lim).sum()) * step_h, 2)
        half = len(df) // 2
        if half >= 4:
            extra["trend_pct_points"] = num(df["loading_pct"].iloc[half:].mean() - df["loading_pct"].iloc[:half].mean(), 2)
    step = max(1, len(df) // 96)
    pts = [{"ts": utc_iso(ix), **{f: num(r[f], 3) for f in a.fields if f in df}} for ix, r in df.iloc[::step].iterrows()]
    out = {"asset_id": a.asset_id, "hours": a.hours, "bucket": a.bucket, "points": int(len(df)), "stats": stats, **extra, "series": pts}
    return ToolOut(out, f"{len(df)} samples; " + "; ".join(f"{f}: max {s.get('max')}, mean {s.get('mean')}" for f, s in stats.items()), data_class="measured",
                   confidence=min(1.0, len(df) / max(8.0, a.hours * 2)), confidence_basis=f"{len(df)} samples over {a.hours:g} h at {a.bucket} resolution",
                   evidence={"source": "telemetry (history)", "from": pts[0]["ts"] if pts else None, "to": pts[-1]["ts"] if pts else None})


# ============================================================================================ alerts / outages / RMS profile
class AlertsIn(BaseModel):
    severity: Optional[str] = "critical,high"
    category: Optional[str] = None
    asset_id: Optional[str] = None
    feeder_id: Optional[str] = None
    active: Optional[bool] = True
    limit: int = Field(50, ge=1, le=200)


@tool("alerts.list", kind="read", permission="alerts:read", input_model=AlertsIn, description="Platform alerts (rule engine + SCADA + analytics) filtered by severity/category/asset; active only by default.")
def alerts_list(ctx: ToolCtx, a: AlertsIn) -> ToolOut:
    from app.modules.alerts import service as asvc

    items, total = asvc.list_alerts(ctx.db, ctx.user, sort="-raised_at", offset=0, limit=a.limit, severity=a.severity, category=a.category, asset_id=a.asset_id,
                                    feeder_id=a.feeder_id, active=a.active)
    rows = [pick(i, ("id", "category", "severity", "title", "asset_id", "asset_type", "asset_name", "feeder_id", "substation_id", "state", "value", "threshold", "unit",
                     "raised_at", "source", "data_class", "occurrences")) for i in items]
    return ToolOut({"total": total, "items": rows}, f"{total} alert(s) matching" + (f"; newest: {rows[0]['title']} on {rows[0]['asset_id']}" if rows else ""), data_class="measured",
                   evidence={"source": "alerts"})


class NoneIn(BaseModel):
    pass


@tool("outages.active", kind="read", permission="outages:read", input_model=NoneIn, description="Currently active outages with affected asset/customer counts and duration.")
def outages_active(ctx: ToolCtx, a: NoneIn) -> ToolOut:
    from app.modules.outages import service as osvc

    ov = osvc.active_overview(ctx.db, ctx.user)
    items = [{**pick(o, ("id", "root_asset_id", "root_asset_name", "root_asset_type", "feeder_id", "substation_id", "state", "kind", "fault_type", "severity", "started_at",
                        "duration_min", "customers_affected", "dt_count", "meter_count", "lost_load_kw", "cause", "source")),
              "affected_assets_without_supply": len(o.get("affected_asset_ids", []))} for o in ov["items"]]
    return ToolOut({"totals": ov["totals"], "items": items}, f"{len(items)} active outage(s), {ov['totals'].get('customers_affected', 0)} customer(s) affected", data_class="measured",
                   evidence={"source": "outages", "as_of": ov.get("as_of")})


class OutageIn(BaseModel):
    outage_id: int


@tool("outages.get", kind="read", permission="outages:read", input_model=OutageIn, description="One outage in detail: timeline, affected assets by type, crew status, restoration state.")
def outages_get(ctx: ToolCtx, a: OutageIn) -> ToolOut:
    from app.modules.outages import service as osvc

    d = osvc.outage_detail(ctx.db, ctx.user, a.outage_id)
    return ToolOut(d, f"outage {a.outage_id} on {d.get('root_asset_id')} — {d.get('state')}", data_class="measured", evidence={"source": "outages"})


@tool("outages.affected", kind="read", permission="outages:read", input_model=AssetIn,
      description="Downstream assets and consumers behind an asset (respecting open switches) as the outage module counts them.")
def outages_affected(ctx: ToolCtx, a: AssetIn) -> ToolOut:
    from app.modules.outages import service as osvc

    _scoped(ctx, a.asset_id)
    b = osvc.affected_breakdown(ctx.db, a.asset_id)
    by_type: dict[str, int] = {}
    for r in b["rows"]:
        by_type[r["asset_type"]] = by_type.get(r["asset_type"], 0) + 1
    out = {"root": a.asset_id, "customers": b["customers"], "dt_count": b["dt_count"], "meters": b["meters"], "by_type": by_type,
           "dts": [{"asset_id": r["asset_id"], "name": r["name"], "consumers": r["consumers"]} for r in b["rows"] if r["asset_type"] == "distribution_transformer"][:60]}
    return ToolOut(out, f"{b['dt_count']} DT(s), {b['customers']} consumer(s), {b['meters']} meter(s) downstream of {a.asset_id}", data_class="calculated",
                   evidence={"method": "connectivity traversal + consumer master"})


@tool("rms.feeder_profile", kind="read", permission="telemetry:read", input_model=FeederIn,
      description="RMS voltage/loading/power of the feeder head and every DT along it, ordered from the substation outwards (voltage drop profile).")
def rms_feeder_profile(ctx: ToolCtx, a: FeederIn) -> ToolOut:
    _scoped(ctx, a.feeder_id)
    t = conn.traverse(ctx.db, a.feeder_id, "down")
    dts = sorted([n for n in t["nodes"] if n["asset_type"] == "distribution_transformer"], key=lambda n: n["depth"])
    ids = [a.feeder_id] + [n["asset_id"] for n in dts]
    tm = {i["asset_id"]: i for i in repo.latest(ctx.db, asset_ids=ids)}
    head = latest_compact(tm.get(a.feeder_id))
    prof = [{"asset_id": n["asset_id"], "position": i + 1, **{k: v for k, v in (latest_compact(tm.get(n["asset_id"])) or {}).items() if k in ("v_pu", "loading_pct", "p_kw", "q_kvar", "pf", "temp_c", "supply_ok", "stale", "age_s")}}
            for i, n in enumerate(dts)]
    vs = [p["v_pu"] for p in prof if p.get("v_pu")]
    out = {"feeder_id": a.feeder_id, "head": head, "profile": prof, "min_v_pu": num(min(vs), 4) if vs else None, "max_v_pu": num(max(vs), 4) if vs else None,
           "voltage_drop_pu": num((head or {}).get("v_pu", 0) - min(vs), 4) if vs and head and head.get("v_pu") else None}
    return ToolOut(out, f"{len(prof)} DT(s) on {a.feeder_id}; " + (f"minimum {out['min_v_pu']} pu" if out["min_v_pu"] is not None else "no DT voltage reading (de-energised or no telemetry)") + (f", drop {out['voltage_drop_pu']} pu from the head" if out["voltage_drop_pu"] is not None else ""),
                   data_class="measured", evidence={"source": "telemetry_latest", "as_of": utc_iso(anchor(ctx.db))})


# ============================================================================================ knowledge + NLQ (AI-CORE)
class KbIn(BaseModel):
    query: str = Field(min_length=2, max_length=500)
    k: int = Field(4, ge=1, le=10)


@tool("kb.search", kind="read", permission="knowledge:read", input_model=KbIn, description="Search the utility knowledge base (SOPs, procedures, policies) and return cited passages.")
def kb_search(ctx: ToolCtx, a: KbIn) -> ToolOut:
    from app.modules.ai.rag import service as rag

    res = rag.retrieve(ctx.db, a.query, None, a.k)
    cites = []
    for c in res.get("kb", []):
        d = c if isinstance(c, dict) else getattr(c, "__dict__", {})
        cites.append(pick(d, ("doc_key", "title", "section", "page", "snippet", "score", "category", "text")))
    return ToolOut({"query": a.query, "citations": cites}, f"{len(cites)} knowledge-base passage(s) for '{a.query}'", data_class="ai_inferred",
                   confidence=min(0.9, 0.3 + 0.15 * len(cites)) if cites else 0.0, confidence_basis="lexical (BM25) retrieval; confidence reflects the number of supporting passages",
                   evidence={"source": "knowledge base (synthetic training material)", "citations": [c.get("title") for c in cites]})


class NlqIn(BaseModel):
    question: str = Field(min_length=3, max_length=1000)
    session_id: Optional[str] = None


@tool("nlq.ask", kind="read", permission="ai:nlq", input_model=NlqIn, description="Ask the Text-to-SQL engine a data question (read-only, scope-restricted); returns SQL, rows and provenance.")
def nlq_ask(ctx: ToolCtx, a: NlqIn) -> ToolOut:
    from app.modules.ai.nlq import service as nlq

    r = nlq.answer(ctx.db, ctx.user, a.question, a.session_id)
    out = {k: r.get(k) for k in ("sql", "columns", "status", "row_count", "explanation", "provenance", "session_id", "mode") if k in r}
    out["rows"] = (r.get("rows") or [])[:25]
    return ToolOut(out, (r.get("explanation") or f"{r.get('row_count', 0)} row(s)")[:300], data_class="measured",
                   evidence={"source": "database via validated read-only SQL", "sql": r.get("sql")}, confidence=0.9 if r.get("status") == "ok" else 0.3,
                   confidence_basis="deterministic planner/validator; result is a direct query of recorded data")
