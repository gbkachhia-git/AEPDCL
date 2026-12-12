"""Analyse-class tools: calculations on platform data (load flow, forecasting, anomaly, health, energy balance …).
All results carry a data_class (calculated / forecast / ai_inferred / measured) and — where a figure is an estimate — a stated
confidence basis. Nothing here has any effect on the grid."""
from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any, Optional

import pandas as pd
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.core import settings_service as ss
from app.models.assets import Asset
from app.models.telemetry import Telemetry
from app.modules.agents.common import anchor, confidence_from, describe_stats, get_asset, num, utc_iso
from app.modules.agents.proposals import asset_in_scope
from app.modules.agents.tools import ToolCtx, ToolError, ToolOut, tool
from app.modules.agents.tools_read import AssetIn, FeederIn, _scoped

log = logging.getLogger("agents.analyse")


def _lf():
    from app.modules.loadflow import service as lf

    return lf


def _lf_run_summary(run: Any) -> dict[str, Any]:
    res = run.result
    buses = [b for b in res.get("bus_results", []) if b.get("status") == "energized" and b.get("vm_pu") is not None]
    lo = min(buses, key=lambda b: b["vm_pu"]) if buses else None
    hi = max(buses, key=lambda b: b["vm_pu"]) if buses else None
    loads = [{"element": r.get("trafo"), "kind": "trafo", "loading_pct": r.get("loading_percent")} for r in res.get("trafo_results", []) if r.get("loading_percent") is not None] + \
            [{"element": r.get("line"), "kind": "line", "loading_pct": r.get("loading_percent")} for r in res.get("line_results", []) if r.get("loading_percent") is not None]
    top = sorted(loads, key=lambda r: r["loading_pct"], reverse=True)[:5]
    pb = res.get("power_balance", {})
    return {"converged": res.get("converged"), "iterations": res.get("iterations"), "scope": run.scope, "snapshot": run.snapshot,
            "min_voltage": {"bus": lo["bus"], "vm_pu": num(lo["vm_pu"], 4)} if lo else None, "max_voltage": {"bus": hi["bus"], "vm_pu": num(hi["vm_pu"], 4)} if hi else None,
            "top_loaded": [{**t, "loading_pct": num(t["loading_pct"], 1)} for t in top], "load_mw": num(pb.get("load_mw"), 4), "generation_mw": num(pb.get("generation_mw"), 4),
            "losses_mw": num(pb.get("losses_mw"), 4), "loss_pct": num(pb.get("loss_pct_of_generation"), 2), "mismatch_mw": pb.get("mismatch_mw"),
            "unserved_load_mw": pb.get("unserved_load_mw"), "violations": (res.get("violations") or [])[:12], "violation_count": len(res.get("violations") or []),
            "losses_by_feeder": [{"feeder_id": b.get("feeder_id"), "line_p_mw": num(b.get("line_p_mw"), 5), "trafo_p_mw": num(b.get("trafo_p_mw"), 5), "load_mw": num(b.get("load_mw"), 4),
                                  "loss_pct": num(b.get("loss_pct"), 2)} for b in ((res.get("losses") or {}).get("by_feeder") or [])[:60]],
            "fallbacks": len(run.fallbacks or []), "warnings": (run.warnings or [])[:5], "timings_ms": run.timings_ms,
            "source_contribution": [{k: num(s.get(k), 4) if isinstance(s.get(k), float) else s.get(k) for k in ("source", "kind", "p_mw", "share_pct")} for s in (res.get("source_contribution") or [])[:6]]}


def _lf_conf(run: Any) -> tuple[float, str]:
    return confidence_from((1.0 if run.converged else 0.2, "AC load flow converged" if run.converged else "load flow did not converge"),
                           (0.95 if not run.fallbacks else max(0.6, 0.95 - 0.05 * len(run.fallbacks)), f"{len(run.fallbacks or [])} model fallback(s) for missing data"),
                           (0.97, "measured-load snapshot vs. balanced model"))


# ============================================================================================ load flow
class LFRunIn(BaseModel):
    scope: str = Field("network", pattern="^(network|substation|feeder)$")
    scope_id: Optional[str] = None
    ts: Optional[str] = None


@tool("loadflow.run", kind="analyse", permission="loadflow:read", input_model=LFRunIn, timeout_s=120,
      description="Run a real AC load flow (pandapower) for the network / a substation / a feeder at the latest or a historical snapshot; returns voltages, loadings, losses, violations.")
def loadflow_run(ctx: ToolCtx, a: LFRunIn) -> ToolOut:
    if a.scope_id:
        _scoped(ctx, a.scope_id)
    try:
        run = _lf().run_load_flow(ctx.db, scope=a.scope, scope_id=a.scope_id, ts=a.ts)
    except Exception as e:  # noqa: BLE001
        raise ToolError(f"load flow failed: {e}") from e
    s = _lf_run_summary(run)
    conf, basis = _lf_conf(run)
    return ToolOut(s, f"load flow {'converged' if run.converged else 'DID NOT converge'}: min {s['min_voltage']}, losses {s['loss_pct']}%, {s['violation_count']} violation(s)",
                   data_class="calculated", confidence=conf, confidence_basis=basis,
                   evidence={"engine": "pandapower AC Newton-Raphson via engines.loadflow", "snapshot": run.snapshot, "assumptions": (run.assumptions or [])[:6]})


class ReliefIn(BaseModel):
    trafo_id: str
    target_loading_pct: float = Field(100.0, ge=10, le=200)


def _option_row(o: dict[str, Any]) -> dict[str, Any]:
    m = o.get("metrics") or {}
    return {"rank": o.get("rank"), "type": o.get("type"), "description": o.get("description"), "steps": o.get("steps"), "feasible": o.get("feasible"),
            "trafo_loading_after_pct": num(o.get("trafo_loading_after_pct"), 1), "new_rating_mva": o.get("new_rating_mva"), "load_shed_mw": num(o.get("load_shed_mw"), 3),
            "load_transferred_mw": num(o.get("load_transferred_mw"), 3), "min_vm_pu_after": num(m.get("min_vm_pu"), 4), "max_loading_pct_after": num(m.get("max_loading_pct"), 1),
            "new_critical": m.get("new_critical"), "note": o.get("note") or o.get("lead_time_note"), "warnings": o.get("warnings")}


@tool("loadflow.overload_relief", kind="analyse", permission="loadflow:read", input_model=ReliefIn, timeout_s=150,
      description="Corrective options for an overloaded transformer, each verified by a load flow: load transfer via tie switches, capacity upgrade, load shedding (last resort).")
def loadflow_overload_relief(ctx: ToolCtx, a: ReliefIn) -> ToolOut:
    _scoped(ctx, a.trafo_id)
    try:
        out = _lf().overload_relief_options(ctx.db, a.trafo_id, target_loading_pct=a.target_loading_pct)
    except Exception as e:  # noqa: BLE001
        raise ToolError(f"overload-relief analysis failed: {e}") from e
    r = out["result"]
    opts = [_option_row(o) for o in (r.get("options") or [])[:8]]
    data = {"trafo": a.trafo_id, "kind": r.get("kind"), "rating_mva": r.get("rating_mva"), "loading_percent": num(r.get("loading_percent"), 1), "overloaded": r.get("overloaded"),
            "target_loading_pct": a.target_loading_pct, "options": opts, "message": r.get("message"), "snapshot": out.get("snapshot"), "requires_human_approval": True}
    best = next((o for o in opts if o["feasible"]), None)
    return ToolOut(data, f"{a.trafo_id} at {data['loading_percent']}% (target {a.target_loading_pct:.0f}%): {len(opts)} option(s); best feasible: {best['type'] if best else 'none'}",
                   data_class="calculated", confidence=0.9 if opts else 0.4, confidence_basis="each option is a full AC load flow on the measured snapshot; costs/lead times are not modelled",
                   evidence={"engine": "engines.whatif.overload_relief_options", "snapshot": out.get("snapshot")})


class RestoreIn(BaseModel):
    feeder_id: str
    faulted_switch: Optional[str] = None
    assume_closed: list[str] = []  # tripped breakers to treat as re-closed in the baseline (they are re-closed after the faulted section is isolated)
    ts: Optional[str] = None  # snapshot time for loads (use just BEFORE the outage: dark DTs read zero load)
    allowed_ties: Optional[list[str]] = None  # only these normally-open ties may be used (those the control system actually has); None = all registry ties


@tool("loadflow.restoration", kind="analyse", permission="loadflow:read", input_model=RestoreIn, timeout_s=150,
      description="Switching plans (isolate faulted section, re-close, tie closures) to restore supply to a de-energised feeder; every option is a full load flow with voltage/loading checks.")
def loadflow_restoration(ctx: ToolCtx, a: RestoreIn) -> ToolOut:
    _scoped(ctx, a.feeder_id)
    try:
        if a.faulted_switch:
            # Evaluate on the PRE-TRIP topology: the tripped head breaker is assumed re-closed once the faulted section is isolated,
            # so the engine can tell which buses the faulted section really strands and which tie restores them.
            from app.engines import whatif as wi
            from app.modules.loadflow.model_builder import BuildOptions, build_model, limits_from_settings

            full = build_model(ctx.db, BuildOptions(scope="network", ts=_lf().parse_ts(a.ts)))
            closed = set(a.assume_closed)
            for sw in full.model.switches:
                if sw.asset_id in closed or sw.id in closed:
                    sw.closed = True
            if a.allowed_ties is not None:
                ok = set(a.allowed_ties)
                # a tie the control system does not have must be unusable AND must not back-feed: take its line out of service (keep the switch open)
                dead = {sw.element_id for sw in full.model.switches if sw.normally_open and sw.asset_id not in ok and sw.id not in ok and sw.element_type == "line"}
                for ln in full.model.lines:
                    if ln.id in dead:
                        ln.in_service = False
            res = wi.restoration_options(full.model, a.faulted_switch, limits=limits_from_settings(), options=_lf().pf_options_from_settings())
            out = {"result": _lf()._json(res), "snapshot": full.snapshot}
        else:
            out = _lf().restoration_options(ctx.db, a.feeder_id, section=None)
    except Exception as e:  # noqa: BLE001
        raise ToolError(f"restoration analysis failed: {e}") from e
    r = out["result"]
    if a.faulted_switch is None:  # FLISR across sections
        secs = [{"faulted_line": s.get("faulted_line"), "affected_load_mw": num(s.get("affected_load_mw"), 3), "best_plan": s.get("best_plan"), "n_options": s.get("n_options")} for s in r.get("sections", [])]
        return ToolOut({"feeder_id": a.feeder_id, "mode": "flisr", "sections": secs, "requires_human_approval": True}, f"{len(secs)} candidate fault section(s) evaluated for {a.feeder_id}",
                       data_class="calculated", confidence=0.6, confidence_basis="fault location unknown: every section assumed in turn",
                       evidence={"engine": "engines.whatif.flisr_options", "snapshot": out.get("snapshot")})
    plan = r.get("recommended_plan")
    opts = [{"switch": o.get("switch"), "asset_id": o.get("asset_id"), "tie": o.get("tie"), "feasible": o.get("feasible"), "restored_load_mw": num(o.get("restored_load_mw"), 4),
             "restored_pct": num(o.get("restored_pct"), 1), "restores_all": o.get("restores_all"), "min_vm_pu": num((o.get("metrics") or {}).get("min_vm_pu"), 4),
             "max_loading_pct": num((o.get("metrics") or {}).get("max_loading_pct"), 1), "warnings": o.get("warnings")} for o in (r.get("options") or [])[:6]]
    data = {"feeder_id": a.feeder_id, "faulted": r.get("faulted"), "affected_load_mw": num(r.get("affected_load_mw"), 4), "affected_asset_ids": r.get("affected_asset_ids"),
            "isolation_steps": r.get("isolation_steps"), "recommended_plan": plan, "options": opts, "message": r.get("message"), "snapshot": out.get("snapshot"), "requires_human_approval": True}
    return ToolOut(data, (f"plan restores {num(plan['restored_pct'], 0)}% of {data['affected_load_mw']} MW in {len(plan['steps'])} step(s)" if plan else "no plan found: " + str(r.get("message"))),
                   data_class="calculated", confidence=0.9 if plan and plan.get("feasible") else 0.4,
                   confidence_basis="load-flow verified switching sequence on the measured snapshot; actual feasibility is re-validated by the simulator before execution",
                   evidence={"engine": "engines.whatif.restoration_options", "snapshot": out.get("snapshot")})


class VoltOptIn(BaseModel):
    scope: str = Field("substation", pattern="^(network|substation|feeder)$")
    scope_id: Optional[str] = None


@tool("loadflow.voltage_options", kind="analyse", permission="loadflow:read", input_model=VoltOptIn, timeout_s=150,
      description="Capacitor-bank placement and OLTC tap suggestions with the load-flow-computed voltage improvement.")
def loadflow_voltage_options(ctx: ToolCtx, a: VoltOptIn) -> ToolOut:
    if a.scope_id:
        _scoped(ctx, a.scope_id)
    try:
        out = _lf().voltage_improvement_options(ctx.db, scope=a.scope, scope_id=a.scope_id)
    except Exception as e:  # noqa: BLE001
        raise ToolError(f"voltage optimisation failed: {e}") from e
    cap, tap = out.get("capacitor_placement") or {}, out.get("tap_setting") or {}
    data = {"scope": out.get("scope"), "snapshot": out.get("snapshot"), "capacitor_placement": cap, "tap_setting": tap, "requires_human_approval": True}
    return ToolOut(data, "capacitor and tap options evaluated with full load flows", data_class="calculated", confidence=0.85,
                   confidence_basis="improvement figures are load-flow results on the measured snapshot (balanced model)",
                   evidence={"engine": "engines.whatif.suggest_capacitor_placement / suggest_tap_setting", "snapshot": out.get("snapshot")})


# ============================================================================================ forecasting / anomaly / health
class ForecastIn(BaseModel):
    asset_id: str
    field: str = "loading_pct"
    horizon_h: int = Field(24, ge=1, le=72)
    limit: Optional[float] = None  # in the unit of `field`; default 100 for loading_pct
    history_days: int = Field(21, ge=2, le=60)


@tool("forecast.predict", kind="analyse", permission="telemetry:read", input_model=ForecastIn, timeout_s=120,
      description="Short-term forecast of an asset's loading/demand with prediction intervals and overload risk. Uses the validated forecasting engine (≥14 days of history) or a clearly labelled seasonal-profile projection.")
def forecast_predict(ctx: ToolCtx, a: ForecastIn) -> ToolOut:
    from app.engines.forecast import ForecastConfig, InsufficientDataError, forecast_load, predict_overload
    from app.modules.alerts.analytics import hourly_series, profile_projection

    _scoped(ctx, a.asset_id)
    to = anchor(ctx.db)
    series = hourly_series(ctx.db, a.asset_id, a.field, to - timedelta(days=a.history_days), to, agg="max" if a.field == "loading_pct" else "avg")
    if len(series) < 24:
        raise ToolError(f"not enough history for {a.asset_id}/{a.field} ({len(series)} hourly samples)")
    limit = a.limit if a.limit is not None else (100.0 if a.field == "loading_pct" else None)
    try:
        res = forecast_load(series, ForecastConfig(horizon_h=a.horizon_h))
        pts = res.to_dict()["points"]
        op = predict_overload(res, limit, a.horizon_h) if limit is not None else None
        peak = max(pts, key=lambda p: p["yhat"])
        mape = (res.metrics or {}).get("mape")
        cov = (res.metrics or {}).get("coverage")
        conf, basis = confidence_from((max(0.2, 1.0 - float(mape) / 100.0) if mape is not None else 0.6, f"held-out MAPE {mape}%" if mape is not None else "no back-test metric"),
                                      (min(1.0, float(cov) / 0.9) if cov is not None else 0.8, f"interval coverage {cov}"))
        data = {"asset_id": a.asset_id, "field": a.field, "method": res.method, "model": res.model, "horizon_h": a.horizon_h, "train_window": res.train_window, "metrics": res.metrics,
                "peak": {"value": num(peak["yhat"], 2), "ts": peak["ts"], "upper": num(peak["upper"], 2)}, "overload": op.to_dict() if op else None,
                "contributing_factors": (res.contributing_factors or [])[:5], "warnings": res.warnings, "points": [{k: (num(v, 2) if k != "ts" else v) for k, v in p.items()} for p in pts[::2]]}
        summary = f"{a.asset_id} {a.field} peak {data['peak']['value']} at {peak['ts']} (validated engine: {res.model})" + (f"; overload risk {op.risk_level}" if op else "")
        return ToolOut(data, summary, data_class="forecast", confidence=conf, confidence_basis=basis, evidence={"method": res.method, "train_window": res.train_window, "metrics": res.metrics})
    except InsufficientDataError:
        if limit is None:
            raise ToolError("history is shorter than 14 days and no limit was supplied for the fallback projection")
        fb = profile_projection(series, a.horizon_h, limit)
        data = {"asset_id": a.asset_id, "field": a.field, "method": fb["method"], "horizon_h": a.horizon_h, "history_hours": fb["history_hours"],
                "peak": {"value": num(fb["peak_forecast"], 2), "ts": fb["peak_ts"]}, "overload": {k: fb[k] for k in ("risk_level", "first_crossing_ts", "first_risk_ts", "margin_pct")},
                "warnings": fb["warnings"], "limited_history": True}
        return ToolOut(data, f"{a.asset_id} {a.field} projected peak {data['peak']['value']} at {fb['peak_ts']} — LIMITED HISTORY ({fb['history_hours']} h), not a validated forecast",
                       data_class="forecast", confidence=0.4, confidence_basis=f"only {fb['history_hours']} hourly samples (<14 days): median hour-of-day profile scaled to the latest level",
                       evidence={"method": fb["method"], "warnings": fb["warnings"]})


class AnomalyIn(BaseModel):
    asset_id: str
    field: str = "loading_pct"
    kind: str = Field("loading", pattern="^(voltage|loading|consumption|losses|generic)$")
    days: int = Field(7, ge=2, le=30)


@tool("anomaly.detect", kind="analyse", permission="telemetry:read", input_model=AnomalyIn, timeout_s=90,
      description="Seasonal-baseline robust anomaly detection (MAD z-score, CUSUM drift, rate of change) on an asset's history with plain-language explanations.")
def anomaly_detect(ctx: ToolCtx, a: AnomalyIn) -> ToolOut:
    from app.engines.anomaly import detect_anomalies
    from app.modules.alerts.analytics import hourly_series

    _scoped(ctx, a.asset_id)
    to = anchor(ctx.db)
    s = hourly_series(ctx.db, a.asset_id, a.field, to - timedelta(days=a.days), to)
    if len(s) < 48:
        raise ToolError(f"need at least 48 hourly samples for anomaly detection, have {len(s)}")
    rep = detect_anomalies(s, kind=a.kind)
    ivs = [iv.to_dict() for iv in rep.intervals][:5]
    data = {"asset_id": a.asset_id, "field": a.field, "samples": int(len(s)), "summary": rep.summary, "method": rep.method, "intervals": ivs,
            "drift_events": rep.drift_events[:3], "rate_of_change_events": rep.rate_of_change_events[:3], "baseline": rep.baseline_info}
    return ToolOut(data, rep.summary if isinstance(rep.summary, str) else f"{len(ivs)} anomalous interval(s)", data_class="ai_inferred", confidence=min(0.9, 0.4 + len(s) / 400.0),
                   confidence_basis=f"{len(s)} hourly samples define the seasonal baseline; scores are robust z-scores", evidence={"method": rep.method, "baseline": rep.baseline_info})


@tool("health.assess", kind="analyse", permission="assets:read", input_model=AssetIn, timeout_s=60,
      description="Transformer health index (age, loading history, oil/winding temperature, IEEE C57.91 ageing) with risk class, drivers and an INDICATIVE remaining-life estimate.")
def health_assess(ctx: ToolCtx, a: AssetIn) -> ToolOut:
    from app.engines.health import HealthConfig, TransformerHealthInput, assess_transformer
    from app.modules.alerts.analytics import hourly_series

    _scoped(ctx, a.asset_id)
    ast = get_asset(ctx.db, a.asset_id)
    if ast.asset_type not in ("distribution_transformer", "power_transformer") or not ast.rated_kva:
        raise ToolError(f"{a.asset_id} is not a rated transformer")
    to = anchor(ctx.db)
    frm = to - timedelta(days=7)
    load = hourly_series(ctx.db, a.asset_id, "loading_pct", frm, to)
    if len(load) < 12:
        raise ToolError("not enough loading history to assess health")
    temp = hourly_series(ctx.db, a.asset_id, "temp_c", frm, to)
    wind = hourly_series(ctx.db, a.asset_id, "winding_temp_c", frm, to)
    warn: list[str] = []
    if ast.commissioned_on:
        age = max(0.0, (to.date() - ast.commissioned_on).days / 365.25)
    else:
        age = 10.0
        warn.append("commissioning date unknown — age assumed 10 years")
    cfg = HealthConfig(loading_warn_pct=float(ss.get_setting("threshold.loading.normal_max", 80)), loading_high_pct=float(ss.get_setting("threshold.loading.warning_max", 90)),
                       loading_overload_pct=float(ss.get_setting("threshold.loading.high_max", 100)), temp_warn_c=float(ss.get_setting("threshold.temp.dt_warn_c", 85)),
                       temp_critical_c=float(ss.get_setting("threshold.temp.dt_critical_c", 95)))
    r = assess_transformer(TransformerHealthInput(asset_id=a.asset_id, name=ast.name, rated_kva=float(ast.rated_kva), age_years=age,
                                                  kind="power" if ast.asset_type == "power_transformer" else "distribution", loading_pct=load,
                                                  oil_temp_c=temp if len(temp) else None, winding_temp_c=wind if len(wind) else None, ambient_c=30.0), cfg)
    data = {"asset_id": a.asset_id, "score": num(r.score, 1), "risk_class": r.risk_class, "drivers": r.drivers[:5], "recommendations": r.recommendations[:5],
            "remaining_life_indicative": r.remaining_life, "data_completeness_pct": r.data_completeness_pct, "warnings": (r.warnings or []) + warn,
            "components": [c.to_dict() for c in r.components]}
    return ToolOut(data, f"health {num(r.score, 0)}/100 ({r.risk_class})" + (f"; main driver: {r.drivers[0]['explanation']}" if r.drivers else ""), data_class="calculated",
                   confidence=min(0.8, (r.data_completeness_pct or 50) / 100.0), confidence_basis="index weights are uncalibrated heuristics; confidence reflects input data completeness only",
                   evidence={"method": "IEEE C57.91 ageing + loading/temperature/age index (heuristic weights)", "data_completeness_pct": r.data_completeness_pct})


# ============================================================================================ energy balance / losses
def _energy_deltas(db, asset_ids: list[str], frm, to) -> dict[str, dict[str, Any]]:
    """Per-asset consumed energy over the window from the cumulative energy_kwh register (max - min inside the window)."""
    if not asset_ids:
        return {}
    rows = db.execute(select(Telemetry.asset_id, func.min(Telemetry.energy_kwh), func.max(Telemetry.energy_kwh), func.count(Telemetry.energy_kwh), func.min(Telemetry.ts), func.max(Telemetry.ts))
                      .where(Telemetry.asset_id.in_(asset_ids), Telemetry.ts >= frm, Telemetry.ts <= to, Telemetry.energy_kwh.is_not(None)).group_by(Telemetry.asset_id)).all()
    return {r[0]: {"kwh": max(0.0, float(r[2]) - float(r[1])), "samples": int(r[3]), "first": r[4], "last": r[5]} for r in rows if r[3] and r[3] >= 2}


class LossIn(BaseModel):
    feeder_id: Optional[str] = None
    hours: float = Field(24.0, ge=1, le=72)
    top: int = Field(8, ge=1, le=40)


@tool("losses.feeder_balance", kind="analyse", permission="telemetry:read", input_model=LossIn, timeout_s=90,
      description="Energy balance from the cumulative energy registers: feeder input vs Σ distribution-transformer input (line losses) and DT input vs Σ meters (LT/commercial gap); ranks loss hotspots. Without feeder_id, ranks all feeders.")
def losses_feeder_balance(ctx: ToolCtx, a: LossIn) -> ToolOut:
    db = ctx.db
    to = anchor(db)
    frm = to - timedelta(hours=a.hours)
    th = ss.thresholds().get("loss", {})
    warn, crit = float(th.get("feeder_warn_pct", 10)), float(th.get("feeder_critical_pct", 15))
    dt_warn, dt_crit = float(th.get("dt_warn_pct", 8)), float(th.get("dt_critical_pct", 12))
    q = select(Asset.asset_id, Asset.feeder_id).where(Asset.asset_type == "distribution_transformer", Asset.deleted_at.is_(None))
    fq = select(Asset.asset_id).where(Asset.asset_type == "feeder", Asset.deleted_at.is_(None))
    if a.feeder_id:
        _scoped(ctx, a.feeder_id)
        q, fq = q.where(Asset.feeder_id == a.feeder_id), fq.where(Asset.asset_id == a.feeder_id)
    dts = db.execute(q).all()
    feeders = [r for r in db.scalars(fq) if asset_in_scope(db, ctx.user, r)]
    if not feeders:
        raise ToolError("no feeders found in scope")
    ids = feeders + [d for d, _ in dts]
    ed = _energy_deltas(db, ids, frm, to)
    by_feeder: dict[str, list[str]] = {}
    for d, f in dts:
        by_feeder.setdefault(f, []).append(d)
    rows = []
    for f in feeders:
        fi = ed.get(f)
        if not fi or fi["kwh"] <= 0:
            continue
        dts_f = by_feeder.get(f, [])
        out_kwh = sum(ed[d]["kwh"] for d in dts_f if d in ed)
        cover = sum(1 for d in dts_f if d in ed) / max(1, len(dts_f))
        loss = fi["kwh"] - out_kwh
        pct = 100.0 * loss / fi["kwh"] if fi["kwh"] else None
        sev = "critical" if pct is not None and pct >= crit else ("warning" if pct is not None and pct >= warn else "normal")
        rows.append({"feeder_id": f, "input_kwh": num(fi["kwh"], 1), "dt_input_kwh": num(out_kwh, 1), "loss_kwh": num(loss, 1), "loss_pct": num(pct, 2), "severity": sev,
                     "dt_coverage_pct": num(cover * 100, 0), "window_samples": fi["samples"]})
    rows.sort(key=lambda r: (r["loss_pct"] is None, -(r["loss_pct"] or 0)))
    out: dict[str, Any] = {"window": {"from": utc_iso(frm), "to": utc_iso(to), "hours": a.hours}, "feeders": rows[:a.top], "feeder_count": len(rows),
                           "thresholds": {"feeder_warn_pct": warn, "feeder_critical_pct": crit, "dt_warn_pct": dt_warn, "dt_critical_pct": dt_crit}}
    worst = rows[0] if rows else None
    if a.feeder_id and worst:
        # DT stage: DT input vs the meters behind it (iron/copper + LT network + non-technical gap)
        meter_rows = db.execute(select(Asset.asset_id, Asset.parent_asset_id).where(Asset.asset_type == "smart_meter", Asset.feeder_id == a.feeder_id, Asset.deleted_at.is_(None))).all()
        md = _energy_deltas(db, [m for m, _ in meter_rows], frm, to)
        per_dt: dict[str, list[float]] = {}
        meters_of: dict[str, list[str]] = {}
        for m, parent in meter_rows:
            meters_of.setdefault(parent or "", []).append(m)
        for dt, ms in meters_of.items():
            got = [md[m]["kwh"] for m in ms if m in md]
            if got:
                per_dt[dt] = [sum(got), len(got) / len(ms)]
        dt_stage = []
        for d in by_feeder.get(a.feeder_id, []):
            di, mt = ed.get(d), per_dt.get(d)
            if not di or not mt or di["kwh"] <= 0 or mt[1] < 0.6:
                continue
            gap = di["kwh"] - mt[0]
            pct = 100.0 * gap / di["kwh"]
            dt_stage.append({"dt_id": d, "dt_input_kwh": num(di["kwh"], 1), "metered_kwh": num(mt[0], 1), "gap_kwh": num(gap, 1), "gap_pct": num(pct, 2), "meter_coverage_pct": num(mt[1] * 100, 0),
                             "severity": "critical" if pct >= dt_crit else ("warning" if pct >= dt_warn else "normal")})
        dt_stage.sort(key=lambda r: -(r["gap_pct"] or 0))
        out["dt_stage"] = dt_stage[:a.top]
        out["dt_stage_note"] = ("DT input − Σ smart-meter energy covers DT iron/copper loss, LT network loss and any non-technical loss; "
                                "meters with <60 % interval coverage are excluded")
    msg = (f"{len(rows)} feeder(s) balanced over {a.hours:g} h; worst {worst['feeder_id']} loses {worst['loss_pct']}% ({worst['loss_kwh']} kWh) → {worst['severity']}" if worst else "no feeder had two or more energy samples in the window")
    cov = [r["dt_coverage_pct"] for r in rows[:a.top]] or [0]
    conf = min(0.95, 0.5 + 0.45 * (sum(cov) / len(cov)) / 100.0) if worst else 0.0
    return ToolOut(out, msg, data_class="calculated", confidence=conf, confidence_basis="cumulative-register energy deltas over the window; confidence scales with DT coverage",
                   evidence={"method": "max-min of cumulative energy_kwh registers inside the window", "from": utc_iso(frm), "to": utc_iso(to)})


class EnergyIn(BaseModel):
    hours: float = Field(24.0, ge=1, le=168)
    substation_id: Optional[str] = None


@tool("energy.summary", kind="analyse", permission="telemetry:read", input_model=EnergyIn, timeout_s=60,
      description="Energy by source over a window: grid import (substations), solar and battery generation, share of each, peak demand and today-vs-previous-window comparison.")
def energy_summary(ctx: ToolCtx, a: EnergyIn) -> ToolOut:
    db = ctx.db
    to = anchor(db)
    frm = to - timedelta(hours=a.hours)
    prev_frm = frm - timedelta(hours=a.hours)

    def total(types: tuple[str, ...], f, t) -> tuple[float, int]:
        q = select(Asset.asset_id).where(Asset.asset_type.in_(types), Asset.deleted_at.is_(None))
        if a.substation_id:
            q = q.where(Asset.substation_id == a.substation_id)
        ids = [i for i in db.scalars(q) if asset_in_scope(db, ctx.user, i)]
        e = _energy_deltas(db, ids, f, t)
        return sum(v["kwh"] for v in e.values()), len(e)

    grid, n_sub = total(("substation",), frm, to)
    grid_prev, _ = total(("substation",), prev_frm, frm)
    solar, n_sol = total(("solar_pv",), frm, to)
    bess, n_bess = total(("bess",), frm, to)
    sup = grid + solar + bess
    shares = {"grid": grid, "solar": solar, "bess": bess}
    # peak demand = max over 15-min buckets of the sum of substation p_kw
    bucket = func.date_trunc("hour", Telemetry.ts)
    q = select(bucket.label("b"), func.sum(Telemetry.p_kw)).where(Telemetry.asset_type == "substation", Telemetry.ts >= frm, Telemetry.ts <= to)
    if a.substation_id:
        q = q.where(Telemetry.asset_id == a.substation_id)
    pk = db.execute(q.group_by(bucket)).all()
    # mean over the samples inside each hour bucket for all substations
    cnt_q = select(bucket.label("b"), func.count(func.distinct(Telemetry.asset_id)))
    cnt_q = cnt_q.where(Telemetry.asset_type == "substation", Telemetry.ts >= frm, Telemetry.ts <= to)
    if a.substation_id:
        cnt_q = cnt_q.where(Telemetry.asset_id == a.substation_id)
    n_by = dict(db.execute(cnt_q.group_by(bucket)).all())
    nsamp_q = select(bucket.label("b"), func.count(Telemetry.asset_id)).where(Telemetry.asset_type == "substation", Telemetry.ts >= frm, Telemetry.ts <= to)
    if a.substation_id:
        nsamp_q = nsamp_q.where(Telemetry.asset_id == a.substation_id)
    ns = dict(db.execute(nsamp_q.group_by(bucket)).all())
    hourly = [(b, float(s) / max(1, ns.get(b, 1)) * max(1, n_by.get(b, 1))) for b, s in pk if s is not None]
    peak = max(hourly, key=lambda x: x[1]) if hourly else None
    data = {"window": {"from": utc_iso(frm), "to": utc_iso(to), "hours": a.hours}, "grid_import_mwh": num(grid / 1000, 2), "solar_mwh": num(solar / 1000, 3), "bess_discharge_mwh": num(bess / 1000, 3),
            "supply_mwh": num(sup / 1000, 2), "share_pct": {k: num(100 * v / sup, 1) for k, v in shares.items()} if sup > 0 else {},
            "previous_window_grid_mwh": num(grid_prev / 1000, 2), "change_vs_previous_pct": num(100 * (grid - grid_prev) / grid_prev, 1) if grid_prev > 0 else None,
            "peak_demand_mw": num(peak[1] / 1000, 2) if peak else None, "peak_hour": utc_iso(peak[0]) if peak else None,
            "assets": {"substations": n_sub, "solar": n_sol, "bess": n_bess}}
    return ToolOut(data, f"grid {data['grid_import_mwh']} MWh, solar {data['solar_mwh']} MWh over {a.hours:g} h; peak {data['peak_demand_mw']} MW",
                   data_class="measured", confidence=0.9 if n_sub else 0.0, confidence_basis="cumulative energy registers; peak is the highest hourly mean of summed substation demand",
                   evidence={"source": "telemetry energy registers"})


class CapacityIn(BaseModel):
    asset_id: str
    growth_pct_per_year: float = Field(5.0, ge=0, le=30)
    days: int = Field(7, ge=2, le=30)


@tool("capacity.plan", kind="analyse", permission="assets:read", input_model=CapacityIn, timeout_s=60,
      description="Network-planning view of a transformer: daily peak loading trend, years until it reaches 100 % under a stated growth ASSUMPTION, next standard size and loading after upgrade.")
def capacity_plan(ctx: ToolCtx, a: CapacityIn) -> ToolOut:
    from app.engines.whatif.modifications import next_standard_size
    from app.modules.alerts.analytics import hourly_series

    _scoped(ctx, a.asset_id)
    ast = get_asset(ctx.db, a.asset_id)
    if not ast.rated_kva:
        raise ToolError(f"{a.asset_id} has no rated capacity")
    to = anchor(ctx.db)
    s = hourly_series(ctx.db, a.asset_id, "loading_pct", to - timedelta(days=a.days), to, agg="max")
    if len(s) < 12:
        raise ToolError("not enough loading history")
    daily = s.resample("1D").max().dropna()
    peak = float(daily.max())
    kind = "power" if ast.asset_type == "power_transformer" else "distribution"
    nxt = next_standard_size(ast.rated_kva / 1000.0, kind)
    g = a.growth_pct_per_year / 100.0
    years = None
    if peak < 100 and g > 0:
        import math

        years = round(math.log(100.0 / peak) / math.log(1 + g), 1)
    data = {"asset_id": a.asset_id, "rated_kva": ast.rated_kva, "peak_loading_pct": num(peak, 1), "daily_peaks": [{"day": utc_iso(i)[:10], "peak_pct": num(v, 1)} for i, v in daily.items()],
            "growth_assumption_pct_per_year": a.growth_pct_per_year, "years_to_100pct": years, "next_standard_kva": round(nxt * 1000) if nxt else None,
            "loading_after_upgrade_pct": num(peak * ast.rated_kva / (nxt * 1000), 1) if nxt else None, "assumption_note": "growth rate is an input assumption, not a forecast"}
    return ToolOut(data, f"peak {data['peak_loading_pct']}% of {ast.rated_kva:.0f} kVA; next standard size {data['next_standard_kva']} kVA → {data['loading_after_upgrade_pct']}%",
                   data_class="calculated", confidence=0.6, confidence_basis="peak from measured history; growth is an explicit assumption", evidence={"method": "daily peak loading + compound growth assumption"})
