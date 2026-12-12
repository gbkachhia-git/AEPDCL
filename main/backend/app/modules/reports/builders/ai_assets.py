"""Reports 5, 11, 12: Load Flow Analysis, AI Insights, Asset Health."""
from __future__ import annotations

import logging
from datetime import date, datetime, timezone

import numpy as np
import pandas as pd
from sqlalchemy import text

from app.core import settings_service as ss
from app.engines.health import HealthConfig, TransformerHealthInput, assess_transformer, rank_assets
from app.engines.reports import ChartSection, Column, Series, TableSection
from app.modules.reports import calc
from app.modules.reports.base import TRANSFORMER_TYPES, Ctx, ReportError, ReportOut, fnum, hours_where, iso, kpi, pct, report

log = logging.getLogger("discom.reports")
DISCLAIMER = "Forecast / AI-inferred items are model outputs computed on the data held in this platform (simulator-generated in the demo); they are not validated predictions."


def _c(key, label, fmt=None, align=None, width=None):
    return Column(key, label, fmt, align, width)


def _table_exists(ctx: Ctx, name: str) -> bool:
    return bool(ctx.db.execute(text("SELECT to_regclass(:n) IS NOT NULL"), {"n": f"public.{name}"}).scalar())


# ================================================================================================ 5. LOAD FLOW ANALYSIS
@report("load_flow", "Load Flow Analysis Report", "Network",
        "AC load-flow results (pandapower): bus voltages, line and transformer loading, losses, source-wise power contribution and limit violations — from a saved study or a fresh run.",
        scope_types=("network", "substation", "feeder"),
        options=[{"key": "study_id", "label": "Saved study id (blank = latest saved study in window, else fresh run)", "type": "text", "default": ""},
                 {"key": "fresh_run", "label": "Always run a fresh load flow on the latest telemetry", "type": "boolean", "default": False},
                 {"key": "top_n", "label": "Rows in ranking charts", "type": "number", "default": 15, "min": 5, "max": 50}], needs=("lf_studies", "network model", "telemetry"), default_range="24h")
def load_flow(ctx: Ctx) -> ReportOut:
    out = ReportOut()
    try:
        from app.modules.loadflow import service as lf
    except Exception as e:  # load-flow module absent in this deployment
        out.empty = True
        out.notes.append(f"Load-flow module is not available in this deployment ({type(e).__name__}); no load-flow figures can be reported.")
        return out
    scope = ctx.scope_type if ctx.scope_type in ("network", "substation", "feeder") else "network"
    if scope == "network" and not ctx.unrestricted:
        raise ReportError("Load-flow reports for users with a restricted data scope must select a substation or feeder inside that scope.", "out_of_scope")
    run, origin = None, ""
    sid = str(ctx.opt("study_id", "") or "").strip()
    try:
        if sid:
            run = lf.load_study(ctx.db, sid)
            origin = f"saved study {sid}"
            if scope != "network" and (run.scope or {}).get("scope_id") not in (None, ctx.scope_id) and not ctx.unrestricted:
                raise ReportError("The requested study does not belong to your selected scope.", "out_of_scope")
        elif not ctx.opt("fresh_run", False) in (True, "true", "1", 1):
            row = ctx.db.execute(text("SELECT study_id FROM lf_studies WHERE saved AND status='ok' AND kind='snapshot' AND scope=:sc AND scope_id IS NOT DISTINCT FROM :sid "
                                      "AND created_at >= :s AND created_at <= :e ORDER BY created_at DESC LIMIT 1"), {"sc": scope, "sid": ctx.scope_id if scope != "network" else None, "s": ctx.start, "e": ctx.end}).first()
            if row:
                run = lf.load_study(ctx.db, row.study_id)
                origin = f"saved study {row.study_id}"
        if run is None:
            run = lf.run_load_flow(ctx.db, scope=scope, scope_id=ctx.scope_id if scope != "network" else None)
            origin = "fresh AC load flow on the latest telemetry (not saved)"
    except ReportError:
        raise
    except LookupError as e:  # explicit study id that does not exist
        raise ReportError(str(e), "study_not_found") from e
    except Exception as e:  # noqa: BLE001 — LfError, missing topology, non-convergence …
        out.empty = True
        out.notes.append(f"Load-flow results are not available: {e}. Build the network (assets + connectivity) and ensure telemetry exists, then run a load flow in the Load Flow module.")
        return out
    res = run.result or {}
    pb = res.get("power_balance") or {}
    buses, lines, trafos = res.get("bus_results") or [], res.get("line_results") or [], res.get("trafo_results") or []
    converged = bool(getattr(run, "converged", res.get("converged")))
    if not buses or not converged:  # never present an empty / non-converged solution as results
        out.empty = True
        out.kpis += [kpi("Result source", origin, "", "load-flow module"), kpi("Converged", converged, "", "pandapower AC Newton-Raphson"), kpi("Buses in the solved model", len(buses), "count", "solved model")]
        why = ("the solved network model contains no buses — there is no connected topology (assets + connectivity) in the selected scope"
               if not buses else "the AC load flow did not converge for this network state")
        out.notes.append(f"Load-flow results are not available: {why}. No tables or charts are shown because they would not be valid results.")
        detail = res.get("error") or res.get("message") or res.get("diagnostics")
        if detail:
            out.notes.append(f"Solver diagnostics: {detail}")
        for w in (getattr(run, "warnings", None) or [])[:12]:
            out.notes.append(f"Model warning: {w}")
        return out
    viol = res.get("violations") or []
    th = ctx.th
    snap = (getattr(run, "snapshot", None) or {})
    out.kpis += [
        kpi("Result source", origin, "", "load-flow module"), kpi("Converged", bool(getattr(run, "converged", res.get("converged"))), "", "pandapower AC Newton-Raphson"),
        kpi("Snapshot time (telemetry)", str(snap.get("ts") or snap.get("snapshot_ts") or "latest"), "UTC", "loads/DER taken from measured telemetry of that time"),
        kpi("Buses", len(buses), "count", "solved model"), kpi("Lines", len(lines), "count", "solved model"), kpi("Transformers", len(trafos), "count", "solved model"),
        kpi("Total load", pb.get("load_mw"), "MW", "Σ load P", 4), kpi("Total generation (all sources)", pb.get("generation_mw"), "MW", "slack grid + DER", 4),
        kpi("Active losses", pb.get("losses_mw"), "MW", "lines + transformers", 5), kpi("Loss share of generation", pct(pb.get("losses_mw") or 0, pb.get("generation_mw") or 0) if pb.get("generation_mw") else None, "%", "losses ÷ generation", 3),
        kpi("Power mismatch", pb.get("mismatch_mw"), "MW", "generation − load − losses (should be ≈ 0)", 8),
        kpi("Minimum bus voltage", min((b["vm_pu"] for b in buses if b.get("vm_pu") is not None), default=None), "pu", "energised buses", 4),
        kpi("Maximum bus voltage", max((b["vm_pu"] for b in buses if b.get("vm_pu") is not None), default=None), "pu", "energised buses", 4),
        kpi("Highest line loading", max((x["loading_percent"] for x in lines if x.get("loading_percent") is not None), default=None), "%", "of thermal limit", 2),
        kpi("Highest transformer loading", max((x["loading_percent"] for x in trafos if x.get("loading_percent") is not None), default=None), "%", "of rated MVA", 2),
        kpi("Limit violations", len(viol), "count", "classified with the configured voltage/loading limits"),
    ]
    prov = ctx.prov("calculated", f"pandapower AC load flow — {origin}", "calculated results, NOT measured telemetry")

    def nm(kind, i):
        try:
            return lf.element_name(run, kind, i)
        except Exception:  # noqa: BLE001
            return i
    brow = sorted(({"bus": b["bus"], "name": b.get("name") or nm("bus", b["bus"]), "vn_kv": fnum(b.get("vn_kv"), 3), "vm_pu": fnum(b.get("vm_pu"), 5), "vm_kv": fnum(b.get("vm_kv"), 4), "va_deg": fnum(b.get("va_deg"), 3),
                    "p_mw": fnum(b.get("p_mw"), 4), "q_mvar": fnum(b.get("q_mvar"), 4)} for b in buses), key=lambda r: (r["vm_pu"] is None, r["vm_pu"]))
    out.sections.append(TableSection("Bus results", [_c("bus", "Bus"), _c("name", "Name"), _c("vn_kv", "Nominal (kV)", "float:3", "right"), _c("vm_pu", "V (pu)", "float:5", "right"), _c("vm_kv", "V (kV)", "float:4", "right"),
                                                     _c("va_deg", "Angle (°)", "float:3", "right"), _c("p_mw", "P (MW)", "float:4", "right"), _c("q_mvar", "Q (MVAr)", "float:4", "right")], brow, provenance=prov,
                                     description=f"Sorted by lowest voltage first. Normal band {th['voltage']['normal_low']:g}–{th['voltage']['normal_high']:g} pu."))
    lrow = sorted(({"line": x["line"], "name": nm("line", x["line"]), "from_bus": x.get("from_bus"), "to_bus": x.get("to_bus"), "p_mw": fnum(x.get("p_from_mw"), 4), "q_mvar": fnum(x.get("q_from_mvar"), 4),
                    "i_ka": fnum(x.get("i_ka"), 5), "loading": fnum(x.get("loading_percent"), 2), "pl_mw": fnum(x.get("pl_mw"), 6), "ql_mvar": fnum(x.get("ql_mvar"), 6)} for x in lines),
                  key=lambda r: -(r["loading"] if r["loading"] is not None else -1))
    out.sections.append(TableSection("Line results", [_c("line", "Line"), _c("name", "Name"), _c("from_bus", "From bus"), _c("to_bus", "To bus"), _c("p_mw", "P from (MW)", "float:4", "right"), _c("q_mvar", "Q from (MVAr)", "float:4", "right"),
                                                      _c("i_ka", "I (kA)", "float:5", "right"), _c("loading", "Loading (%)", "float:2", "right"), _c("pl_mw", "P loss (MW)", "float:6", "right"), _c("ql_mvar", "Q loss (MVAr)", "float:6", "right")],
                                     lrow, provenance=prov, totals={"pl_mw": "sum", "ql_mvar": "sum"}))
    trow = sorted(({"trafo": x["trafo"], "name": nm("trafo", x["trafo"]), "p_hv": fnum(x.get("p_hv_mw"), 4), "q_hv": fnum(x.get("q_hv_mvar"), 4), "p_lv": fnum(x.get("p_lv_mw"), 4), "loading": fnum(x.get("loading_percent"), 2),
                    "pl_mw": fnum(x.get("pl_mw"), 6)} for x in trafos), key=lambda r: -(r["loading"] if r["loading"] is not None else -1))
    out.sections.append(TableSection("Transformer results", [_c("trafo", "Transformer"), _c("name", "Name"), _c("p_hv", "P HV (MW)", "float:4", "right"), _c("q_hv", "Q HV (MVAr)", "float:4", "right"), _c("p_lv", "P LV (MW)", "float:4", "right"),
                                                             _c("loading", "Loading (%)", "float:2", "right"), _c("pl_mw", "P loss (MW)", "float:6", "right")], trow, provenance=prov, totals={"pl_mw": "sum"}))
    src = res.get("source_contribution") or []
    if src:
        out.sections.append(TableSection("Source-wise power contribution", [_c("source", "Source"), _c("kind", "Kind"), _c("p_mw", "P (MW)", "float:4", "right"), _c("q_mvar", "Q (MVAr)", "float:4", "right"), _c("share", "Share (%)", "float:2", "right")],
                                         [{"source": s.get("source"), "kind": s.get("kind"), "p_mw": fnum(s.get("p_mw"), 4), "q_mvar": fnum(s.get("q_mvar"), 4), "share": fnum(s.get("share_pct"), 2)} for s in src], provenance=prov))
        pos = [s for s in src if (s.get("p_mw") or 0) > 0]
        if pos:
            out.sections.append(ChartSection("Active power by source (MW)", "pie", [Series("MW", [str(s.get("source")) for s in pos], [round(float(s["p_mw"]), 4) for s in pos])], provenance=prov))
    byf = ((res.get("losses") or {}).get("by_feeder")) or []
    if byf:
        keys = list(byf[0].keys())
        out.sections.append(TableSection("Losses by feeder", [_c(k, k.replace("_", " ").title(), "float:5" if "mw" in k or "mvar" in k else None, "right" if "mw" in k or "mvar" in k else None) for k in keys], byf, provenance=prov))
    if viol:
        vk = ["element", "type", "value", "limit", "level"]
        out.sections.append(TableSection("Limit violations", [_c(k, k.title()) for k in vk], [{k: v.get(k) for k in vk} for v in viol], provenance=prov))
    vm = [b["vm_pu"] for b in buses if b.get("vm_pu") is not None]
    if vm:
        edges = [0.0, 0.90, 0.95, 1.0, 1.05, 1.10, 10.0]
        labels = ["<0.90", "0.90–0.95", "0.95–1.00", "1.00–1.05", "1.05–1.10", ">1.10"]
        cnt = np.histogram(vm, bins=edges)[0]
        out.sections.append(ChartSection("Bus voltage distribution (pu)", "bar", [Series("buses", labels, [int(x) for x in cnt])], "Voltage band", "buses", provenance=prov))
    n = int(ctx.opt("top_n", 15))
    if lrow:
        t = [r for r in lrow if r["loading"] is not None][:n]
        out.sections.append(ChartSection(f"Most loaded lines (top {len(t)}, %)", "hbar", [Series("loading %", [r["line"] for r in t], [r["loading"] for r in t])], "", "%", provenance=prov))
    if trow:
        t = [r for r in trow if r["loading"] is not None][:n]
        out.sections.append(ChartSection(f"Most loaded transformers (top {len(t)}, %)", "hbar", [Series("loading %", [r["trafo"] for r in t], [r["loading"] for r in t])], "", "%", provenance=prov))
    for a in (getattr(run, "assumptions", None) or [])[:12]:
        out.notes.append(f"Modelling assumption: {a if isinstance(a, str) else a}")
    for w in (getattr(run, "warnings", None) or [])[:12]:
        out.notes.append(f"Warning: {w}")
    out.notes.append("Calculated results from an AC power-flow solution of the network model; they are distinct from measured RMS telemetry. Loads and DER outputs come from the telemetry snapshot named above; "
                     "any fallback values used by the model builder are listed as assumptions.")
    return out


# ================================================================================================ 11. AI INSIGHTS
@report("ai_insights", "AI Insights Report", "AI & Assets",
        "Forecast, anomaly, equipment-health, voltage-prediction and loss-hotspot findings with labels and evidence; analytics alerts in the window; agent proposals and their status.",
        needs=("analytics engines", "alerts", "ai_proposals"), default_range="7d")
def ai_insights(ctx: Ctx) -> ReportOut:
    out = ReportOut()
    items: list[dict] = []
    status = "unavailable"
    try:
        from app.modules.dashboard import insights as dash

        snap = dash.get_insights(ctx.db, ctx.user, refresh=False, wait=False) if ctx.user is not None else {"status": "pending", "items": []}
        if snap.get("status") != "ready":
            snap = dash.get_insights(ctx.db, ctx.user, refresh=False, wait=True)
        items, status = snap.get("items") or [], snap.get("status", "unknown")
        scoped = None if ctx.unrestricted or ctx.scope_type == "network" else set(ctx.ids())
        if scoped is not None:
            items = [i for i in items if (i.get("asset") or {}).get("asset_id") in scoped]
        gen_at = snap.get("generated_at")
    except Exception as e:  # noqa: BLE001
        ctx.db.rollback()
        gen_at = None
        out.notes.append(f"Live analytics findings could not be computed ({type(e).__name__}: {e}).")
    al = calc.alerts_df(ctx)
    ana = al[(al.source == "analytics") | al.data_class.isin(["forecast", "ai_inferred"])] if len(al) else al
    props = pd.DataFrame()
    if _table_exists(ctx, "ai_proposals"):
        ids = ctx.ids()
        if ids:
            props = pd.read_sql_query(text("SELECT id, type, title, severity, target_asset_id, status, confidence, data_class, created_by, created_at, decided_by, decided_at, approval_ref FROM ai_proposals "
                                           "WHERE created_at >= :s AND created_at <= :e AND (target_asset_id = ANY(:ids))  ORDER BY created_at"), ctx.db.connection(), params={"s": ctx.start, "e": ctx.end, "ids": ids})
    if not items and ana.empty and props.empty:
        out.empty = True
        out.notes.append("No analytics findings, analytics alerts or agent proposals exist for the selected scope and window.")
    kinds = {}
    for i in items:
        kinds[i["kind"]] = kinds.get(i["kind"], 0) + 1
    confs = [i["confidence"] for i in items if i.get("confidence") is not None]
    out.kpis += [
        kpi("Live findings (current model run)", len(items), "count", f"dashboard analytics engines; status {status}; generated {gen_at}"),
        kpi("Predicted overloads", kinds.get("predicted_overload", 0), "count", "forecast (data_class forecast)"), kpi("Equipment health findings", kinds.get("equipment_health", 0), "count", "calculated health index"),
        kpi("Abnormal-consumption / anomaly findings", sum(v for k, v in kinds.items() if "anomal" in k or "consumption" in k), "count", "anomaly detector (ai_inferred)"),
        kpi("Voltage predictions", kinds.get("voltage_prediction", 0), "count", "forecast"), kpi("Loss hotspots", kinds.get("loss_hotspot", 0), "count", "calculated"), kpi("Recommendations", kinds.get("recommendation", 0), "count", "rule-derived from the findings"),
        kpi("Mean confidence of findings that state one", sum(confs) / len(confs) if confs else None, "0–1", "only findings that carry a confidence value", 3),
        kpi("Analytics alerts in the window", len(ana), "count", "alerts with source analytics or data_class forecast / ai_inferred"),
        kpi("Agent proposals in the window", len(props), "count", "ai_proposals"), kpi("Proposals pending approval", int((props.status == "pending").sum()) if len(props) else 0, "count", "human approval required"),
        kpi("Proposals approved / executed", int(props.status.isin(["approved", "executing", "executed"]).sum()) if len(props) else 0, "count", "recorded approvals"),
    ]
    iprov = ctx.prov("ai_inferred", "analytics engines (forecast, anomaly, health, losses)", DISCLAIMER)
    rows = []
    for i in items:
        a = i.get("asset") or {}
        rec = i.get("recommendation") or {}
        rows.append({"severity": i.get("severity"), "kind": i.get("kind"), "asset_id": a.get("asset_id"), "asset_name": a.get("name"), "title": i.get("title"), "summary": i.get("summary"),
                     "data_class": i.get("data_class"), "method": i.get("method"), "confidence": fnum(i.get("confidence"), 3), "horizon_h": fnum(i.get("horizon_h"), 1), "recommendation": rec.get("text") if isinstance(rec, dict) else None})
    out.sections.append(TableSection("Analytics findings", [_c("severity", "Severity"), _c("kind", "Kind"), _c("asset_id", "Asset"), _c("asset_name", "Name"), _c("title", "Finding"), _c("summary", "Summary"), _c("data_class", "Data class"),
                                                            _c("method", "Method"), _c("confidence", "Confidence", "float:3", "right"), _c("horizon_h", "Horizon (h)", "float:1", "right"), _c("recommendation", "Recommended action")],
                                     rows, provenance=iprov, description="State of the analytics engines at generation time (not limited to the window)."))
    if kinds:
        out.sections.append(ChartSection("Findings by kind", "bar", [Series("findings", list(kinds), list(kinds.values()))], "Kind", "findings", provenance=iprov))
    if len(ana):
        arow = [{"raised": iso(r.raised_at), "asset_id": r.asset_id, "category": r.category, "severity": r.severity, "state": r.state, "data_class": r.data_class, "source": r.source, "title": r.title} for r in ana.itertuples()]
        out.sections.append(TableSection("Analytics alerts raised in the window", [_c("raised", "Raised (UTC)"), _c("asset_id", "Asset"), _c("category", "Category"), _c("severity", "Severity"), _c("state", "State"), _c("data_class", "Data class"),
                                                                                  _c("source", "Source"), _c("title", "Title")], arow, provenance=ctx.prov("ai_inferred", "alerts table (analytics evaluators)", DISCLAIMER)))
        dc = ana.data_class.value_counts()
        out.sections.append(ChartSection("Analytics alerts by data class", "pie", [Series("alerts", list(dc.index), [int(v) for v in dc.values])], provenance=ctx.prov("ai_inferred", "alerts table")))
    if len(props):
        prow = [{"id": r.id, "type": r.type, "title": r.title, "severity": r.severity, "asset": r.target_asset_id, "status": r.status, "confidence": fnum(r.confidence, 3), "created": iso(r.created_at),
                 "created_by": r.created_by, "decided_by": r.decided_by, "decided": iso(r.decided_at), "approval_ref": r.approval_ref} for r in props.itertuples()]
        out.sections.append(TableSection("Agent proposals in the window", [_c("id", "Proposal"), _c("type", "Type"), _c("title", "Title"), _c("severity", "Severity"), _c("asset", "Target asset"), _c("status", "Status"),
                                                                           _c("confidence", "Confidence", "float:3", "right"), _c("created", "Created (UTC)"), _c("created_by", "Created by"), _c("decided_by", "Decided by"),
                                                                           _c("decided", "Decided (UTC)"), _c("approval_ref", "Approval ref")], prow, provenance=ctx.prov("ai_inferred", "ai_proposals (agents; every action needs human approval)")))
    out.notes += [DISCLAIMER, "Findings are labelled with the kind of evidence behind them: forecast (statistical projection), ai_inferred (anomaly detection), calculated (physics/engineering formula). Safety-critical actions are never executed by AI without recorded human approval."]
    return out


# ================================================================================================ 12. ASSET HEALTH
@report("asset_health", "Asset Health Report", "AI & Assets",
        "Transformer health index (IEEE C57.91 ageing + loading/temperature/age components), registry health status, maintenance backlog and risk ranking.",
        options=[{"key": "top_n", "label": "Rows in ranking charts", "type": "number", "default": 15, "min": 5, "max": 50}], needs=("telemetry", "assets", "maintenance_records", "health engine"), default_range="30d")
def asset_health(ctx: Ctx) -> ReportOut:
    out = ReportOut()
    A = ctx.assets()
    T = A[A.asset_type.isin(TRANSFORMER_TYPES) & A.rated_kva.notna()]
    tel = ctx.telemetry(T.asset_id.tolist(), ["s_kva", "loading_pct", "temp_c", "winding_temp_c", "ambient_temp_c"])
    tel = calc.ensure_loading(tel, T) if not tel.empty else tel
    st = calc.asset_stats(tel)
    L = ctx.th["loading"]
    h100 = hours_where(tel, tel["loading_pct"] > L["high_max"]) if not tel.empty else pd.Series(dtype=float)
    ids = A.asset_id.tolist()
    mt = pd.DataFrame()
    if ids:
        mt = pd.read_sql_query(text("SELECT asset_id, kind, status, due_date, description FROM maintenance_records WHERE asset_id = ANY(:ids)"), ctx.db.connection(), params={"ids": ids})
    today = date.today()
    open_m = mt[mt.status.isin(["planned", "in_progress"])] if len(mt) else mt
    overdue = open_m[pd.to_datetime(open_m.due_date).dt.date < today] if len(open_m) and open_m.due_date.notna().any() else open_m.iloc[0:0] if len(open_m) else open_m
    n_open = open_m.groupby("asset_id").size().to_dict() if len(open_m) else {}
    n_over = overdue.groupby("asset_id").size().to_dict() if len(overdue) else {}
    outs = {}
    if ids:
        o12 = ctx.db.execute(text("SELECT root_asset_id, count(*) FROM outages WHERE started_at >= :s AND root_asset_id = ANY(:ids) GROUP BY root_asset_id"),
                             {"s": datetime.now(timezone.utc) - pd.Timedelta(days=365), "ids": ids}).all()
        outs = {r[0]: int(r[1]) for r in o12}
    al = calc.alerts_df(ctx, asset_ids=T.asset_id.tolist()) if len(T) else pd.DataFrame()
    assumed_age = float(ss.get_setting("dashboard.insights.assumed_age_years", 10) or 10)
    results, ages = [], {}
    cfg = HealthConfig()
    for _, a in T.iterrows():
        age, assumed = None, True
        if pd.notna(a.commissioned_on) and a.commissioned_on:
            age, assumed = max((today - a.commissioned_on).days / 365.25, 0.0), False
        elif isinstance(a["attrs"], dict) and isinstance(a["attrs"].get("age_years"), (int, float)):
            age, assumed = float(a["attrs"]["age_years"]), False
        ages[a.asset_id] = (age if age is not None else assumed_age, assumed)
        g = tel[tel.asset_id == a.asset_id].set_index("ts").sort_index() if not tel.empty else pd.DataFrame()

        def ser(col):
            if g.empty or col not in g or g[col].dropna().empty:
                return None
            return g[col].dropna().resample("1h").mean().dropna()
        amb = ser("ambient_temp_c")
        try:
            r = assess_transformer(TransformerHealthInput(asset_id=a.asset_id, name=a["name"], rated_kva=float(a.rated_kva), age_years=ages[a.asset_id][0],
                                                          kind="power" if a.asset_type == "power_transformer" else "distribution", loading_pct=ser("loading_pct"), oil_temp_c=ser("temp_c"),
                                                          winding_temp_c=ser("winding_temp_c"), ambient_c=float(amb.median()) if amb is not None and len(amb) else 30.0,
                                                          outage_count_12m=outs.get(a.asset_id, 0)), cfg)
        except Exception as e:  # noqa: BLE001
            log.debug("health skipped for %s: %s", a.asset_id, e)
            continue
        if assumed:
            r.warnings = [*r.warnings, f"age unknown — assumed {assumed_age:g} years"]
        results.append(r)
    ranked = {x["asset_id"]: x for x in rank_assets(results)} if results else {}
    by_id = {r.asset_id: r for r in results}
    if T.empty:
        out.empty = True
        out.notes.append("No transformers with a rated capacity exist in the selected scope.")
    risk = {k: sum(1 for r in results if r.risk_class == k) for k in ("low", "medium", "high", "critical")}
    scores = [r.score for r in results]
    low = min(results, key=lambda r: r.score) if results else None
    hl = ctx.th["health"]
    reg = A[A.health_score.notna()]
    out.kpis += [
        kpi("Transformers assessed", len(results), "count", "engine health index (needs rated kVA)"), kpi("Risk: critical / high", f"{risk['critical']} / {risk['high']}", "count", "risk classes of the health index"),
        kpi("Risk: medium / low", f"{risk['medium']} / {risk['low']}", "count", "risk classes of the health index"), kpi("Average health score", sum(scores) / len(scores) if scores else None, "0–100", "mean of computed index", 1),
        kpi("Lowest health score", None if low is None else low.score, "0–100", None if low is None else f"{low.asset_id} ({low.risk_class})", 1),
        kpi("Transformers with assumed age", sum(1 for _, v in ages.items() if v[1]), "count", f"commissioning date unknown — {assumed_age:g} years assumed"),
        kpi("Transformer overload exposure", float(h100.sum()) if len(h100) else 0.0, "transformer-hours", f"Σ hours above {L['high_max']:g} % loading in the window", 2),
        kpi("Open maintenance records", len(open_m), "count", "planned or in progress"), kpi("Overdue maintenance", len(overdue), "count", "open records past their due date"),
        kpi("Assets with a stored health score", len(reg), "count", "assets.health_score (registry)"),
    ]
    prov = ctx.prov("calculated", "IEEE C57.91 ageing model + loading / temperature / age components (heuristic weights, uncalibrated)")
    rows = []
    for _, a in T.sort_values("asset_id").iterrows():
        r = by_id.get(a.asset_id)
        if r is None:
            continue
        rk = ranked.get(a.asset_id, {})
        s = st.loc[a.asset_id] if a.asset_id in st.index else None
        rows.append({"asset_id": a.asset_id, "type": "Power" if a.asset_type == "power_transformer" else "Distribution", "name": a["name"], "substation_id": a.substation_id, "feeder_id": a.feeder_id,
                     "rated_kva": fnum(a.rated_kva, 0), "age": fnum(ages[a.asset_id][0], 1), "age_assumed": ages[a.asset_id][1], "score": fnum(r.score, 1), "registry_score": fnum(a.health_score, 1), "risk": r.risk_class,
                     "driver": rk.get("top_driver"), "priority": fnum(rk.get("priority_index"), 1), "peak": fnum(None if s is None else s.get("load_peak"), 1), "h100": fnum(h100.get(a.asset_id, 0.0), 2),
                     "temp_max": fnum(None if s is None else s.get("temp_max"), 1), "lol": fnum(r.loss_of_life_pct_of_normal, 2), "complete": fnum(r.data_completeness_pct, 0),
                     "open_maint": int(n_open.get(a.asset_id, 0)), "overdue": int(n_over.get(a.asset_id, 0)), "outages12": int(outs.get(a.asset_id, 0)),
                     "alerts": int((al.asset_id == a.asset_id).sum()) if len(al) else 0})
    rows.sort(key=lambda r: -(r["priority"] if r["priority"] is not None else -1))
    out.sections.append(TableSection("Transformer health ranking (most urgent first)", [
        _c("asset_id", "Transformer"), _c("type", "Kind"), _c("name", "Name"), _c("substation_id", "Substation"), _c("feeder_id", "Feeder"), _c("rated_kva", "Rated (kVA)", "int", "right"), _c("age", "Age (y)", "float:1", "right"),
        _c("age_assumed", "Age assumed", "bool"), _c("score", "Health score", "float:1", "right"), _c("registry_score", "Registry score", "float:1", "right"), _c("risk", "Risk"), _c("priority", "Priority index", "float:1", "right"),
        _c("driver", "Top driver"), _c("peak", "Peak load (%)", "float:1", "right"), _c("h100", f"Hours >{L['high_max']:g}%", "float:2", "right"), _c("temp_max", "Max oil T (°C)", "float:1", "right"),
        _c("lol", "Loss of life (% of normal)", "float:2", "right"), _c("complete", "Data completeness (%)", "float:0", "right"), _c("open_maint", "Open maint.", "int", "right"), _c("overdue", "Overdue maint.", "int", "right"),
        _c("outages12", "Outages 12 m", "int", "right"), _c("alerts", "Alerts", "int", "right")], rows, provenance=prov, totals={"open_maint": "sum", "overdue": "sum", "outages12": "sum", "alerts": "sum"},
        description="Priority index = (100 − score) × criticality. Remaining-life figures are indicative and are not shown as predictions."))
    out.sections.append(ChartSection("Transformers by risk class", "bar", [Series("transformers", list(risk), list(risk.values()))], "Risk class", "transformers", provenance=prov))
    n = int(ctx.opt("top_n", 15))
    worst = [r for r in rows if r["score"] is not None][:n]
    if worst:
        out.sections.append(ChartSection(f"Highest maintenance priority — top {len(worst)} (100 − score)", "hbar", [Series("100 − score", [r["asset_id"] for r in worst], [round(100 - r["score"], 1) for r in worst])], "", "points", provenance=prov))
    if scores:
        cnt = np.histogram(scores, bins=[0, 20, 40, 60, 80, 100.0001])[0]
        out.sections.append(ChartSection("Health score distribution", "bar", [Series("transformers", ["0–20", "20–40", "40–60", "60–80", "80–100"], [int(x) for x in cnt])], "Score band", "transformers", provenance=prov))
    # registry status by asset type (stored health_score)
    if len(reg):
        cls = reg.health_score.apply(ss.classify_health)
        g = pd.crosstab(reg.asset_type, cls)
        order = [c for c in ("good", "fair", "poor", "critical") if c in g.columns] + [c for c in g.columns if c not in ("good", "fair", "poor", "critical")]
        out.sections.append(TableSection("Registry health status by asset type", [_c("asset_type", "Asset type")] + [_c(c, c.title(), "int", "right") for c in order],
                                         [{"asset_type": t, **{c: int(g.loc[t, c]) for c in order}} for t in g.index], provenance=ctx.prov("measured", "asset registry (assets.health_score)"),
                                         totals={c: "sum" for c in order}, description=f"Bands (configurable): good ≥ {hl['good_min']:g}, fair ≥ {hl['fair_min']:g}, poor ≥ {hl['poor_min']:g}, critical below."))
    if len(open_m):
        names = ctx.name_of()
        mrow = [{"asset_id": r.asset_id, "name": names.get(r.asset_id), "kind": r.kind, "status": r.status, "due": str(r.due_date) if pd.notna(r.due_date) else None,
                 "overdue": bool(pd.notna(r.due_date) and pd.Timestamp(r.due_date).date() < today), "description": r.description} for r in open_m.sort_values("due_date").itertuples()]
        out.sections.append(TableSection("Open maintenance records", [_c("asset_id", "Asset"), _c("name", "Name"), _c("kind", "Kind"), _c("status", "Status"), _c("due", "Due date"), _c("overdue", "Overdue", "bool"), _c("description", "Description")],
                                         mrow, provenance=ctx.prov("measured", "maintenance_records table")))
    out.notes += ["Health index = weighted components (thermal ageing per IEEE C57.91, loading stress, temperature, age, reliability, tap changer). Weights and thresholds are engineering heuristics and are NOT calibrated against failure data.",
                  f"Where the commissioning date is unknown the age is assumed ({assumed_age:g} years, configurable) and flagged. Registry score is the value stored on the asset; the computed score is recalculated from this window's telemetry.",
                  "Remaining-life estimates are indicative only and are deliberately not presented as forecasts."]
    return out
