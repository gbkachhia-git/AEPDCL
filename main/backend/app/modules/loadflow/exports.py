"""Exports (PDF / XLSX / CSV / ZIP) of load-flow studies, comparisons and time-series — real data through the ENGINES-B renderers."""
from __future__ import annotations

from typing import Any, Optional

from app.engines.reports import (ChartSection, Column, KVSection, Provenance, RenderedReport, ReportSpec, Series, TableSection, TextSection,
                                 render)

from .service import DATA_CLASS, LfRun

CALC = Provenance(data_class="calculated", source="AC load flow (pandapower) on the registry network model")


def _kv(run: LfRun) -> dict[str, Any]:
    r = run.result
    s = r.get("summary") or {}
    snap = run.snapshot or {}
    return {
        "Study": run.study_id or "(ad-hoc run)", "Scope": f"{run.scope.get('scope')} {run.scope.get('scope_id') or ''}".strip(),
        "Snapshot": snap.get("requested_ts") or f"latest telemetry ({snap.get('newest_sample')})",
        "Converged": "yes" if r.get("converged") else "NO", "Algorithm / iterations": f"{(r.get('options') or {}).get('algorithm')} / {r.get('iterations')}",
        "Model size": f"{s.get('n_buses')} buses, {s.get('n_lines')} lines, {s.get('n_trafos')} transformers",
        "Total load [MW]": s.get("total_load_mw"), "Total generation [MW]": s.get("total_generation_mw"), "Losses [MW]": s.get("losses_mw"),
        "Min / max voltage [pu]": f"{_f(s.get('min_vm_pu'), 4)} / {_f(s.get('max_vm_pu'), 4)}",
        "Max line / transformer loading [%]": f"{_f(s.get('max_line_loading_pct'), 1)} / {_f(s.get('max_trafo_loading_pct'), 1)}",
        "Violations (critical)": f"{s.get('n_violations')} ({s.get('n_critical')})", "Runtime [ms]": run.timings_ms.get("total"),
    }


def _f(v: Any, n: int) -> str:
    return "–" if v is None else f"{v:.{n}f}"


def study_spec(run: LfRun, *, title: Optional[str] = None, generated_by: Optional[str] = None, only_focus: bool = True) -> ReportSpec:
    r = run.result
    foc = {k: set(v) for k, v in (run.focus or {}).items()}

    def rows(key: str, idkey: str, kind: str) -> list[dict[str, Any]]:
        f = foc.get(kind) if only_focus else None
        return [x for x in r.get(key, []) if not f or x.get(idkey) in f]

    sections: list[Any] = [KVSection("Study summary", _kv(run), CALC)]
    if not r.get("converged"):
        sections.append(TextSection("Result", ["The load flow did not converge: " + "; ".join(e.get("message", "") for e in r.get("errors", []))], CALC))
        return ReportSpec(title=title or "Load flow analysis", sections=sections, generated_by=generated_by, provenance=CALC)
    pb = r["power_balance"]
    sections.append(KVSection("Network power balance (P and Q)", {
        "Generation / sources [MW]": pb["generation_mw"], "Load served [MW]": pb["load_mw"], "Active losses [MW]": pb["losses_mw"],
        "Mismatch [MW]": pb["mismatch_mw"], "Generation [MVAr]": pb["generation_mvar"], "Load [MVAr]": pb["load_mvar"],
        "Reactive losses [MVAr]": pb["losses_mvar"], "Mismatch [MVAr]": pb["mismatch_mvar"], "Unserved load [MW]": pb["unserved_load_mw"],
        "Loss [% of generation]": pb["loss_pct_of_generation"]}, CALC))
    viol = r.get("violations") or []
    sections.append(TableSection("Violations against operating limits", [
        Column("level", "Level"), Column("type", "Type"), Column("element", "Element"), Column("asset_id", "Asset"),
        Column("value", "Value", "float:3"), Column("limit", "Limit", "float:3"), Column("unit", "Unit")], viol, CALC,
        description="Voltage: pu vs configured band; loading: % of thermal rating."))
    srcs = r.get("source_contribution") or []
    sections.append(TableSection("Source-wise power contribution", [
        Column("source", "Source"), Column("kind", "Kind"), Column("p_mw", "P [MW]", "float:3"), Column("q_mvar", "Q [MVAr]", "float:3"),
        Column("share_pct", "Share [%]", "float:1"), Column("served_load_mw", "Served load [MW]", "float:3"), Column("loss_mw", "Attributed loss [MW]", "float:4")],
        [x for x in srcs if abs(x.get("p_mw") or 0) > 1e-9 or x["kind"] == "grid"], CALC,
        description="Flow-tracing attribution of every load and loss to the source that supplies it."))
    top_tr = sorted([x for x in r["trafo_results"] if x["status"] == "energized"], key=lambda x: -(x["loading_percent"] or 0))[:15]
    sections.append(ChartSection("Transformer loading — top 15", "hbar", [Series("Loading %", [x["trafo"] for x in top_tr], [x["loading_percent"] for x in top_tr])],
                                 x_label="loading %", provenance=CALC))
    bf = sorted(r["losses"]["by_feeder"], key=lambda x: -x["p_mw"])[:15]
    sections.append(ChartSection("Technical losses by feeder — top 15", "bar", [Series("Losses kW", [x["feeder_id"] for x in bf], [x["p_mw"] * 1000.0 for x in bf])],
                                 y_label="kW", provenance=CALC))
    sections.append(TableSection("Losses by feeder", [Column("feeder_id", "Feeder"), Column("line_p_mw", "Line [MW]", "float:4"), Column("trafo_p_mw", "DT [MW]", "float:4"),
                                                      Column("p_mw", "Total [MW]", "float:4"), Column("load_mw", "Load [MW]", "float:3"), Column("loss_pct", "Loss [%]", "float:2")],
                                 r["losses"]["by_feeder"], CALC))
    sections.append(TableSection("Bus results", [Column("bus", "Bus"), Column("name", "Name"), Column("vn_kv", "Vn [kV]", "float:3"), Column("vm_pu", "V [pu]", "float:4"),
                                                 Column("vm_kv", "V [kV]", "float:3"), Column("va_deg", "Angle [°]", "float:3"), Column("p_mw", "P inj [MW]", "float:4"),
                                                 Column("level", "Level")], rows("bus_results", "bus", "bus"), CALC))
    sections.append(TableSection("Line results", [Column("line", "Line"), Column("feeder_id", "Feeder"), Column("from_bus", "From"), Column("to_bus", "To"),
                                                   Column("p_from_mw", "P from [MW]", "float:4"), Column("q_from_mvar", "Q from [MVAr]", "float:4"),
                                                   Column("pl_mw", "P loss [MW]", "float:5"), Column("ql_mvar", "Q loss [MVAr]", "float:5"), Column("i_ka", "I [kA]", "float:4"),
                                                   Column("loading_percent", "Loading [%]", "float:1"), Column("level", "Level")], rows("line_results", "line", "line"), CALC))
    sections.append(TableSection("Transformer results", [Column("trafo", "Transformer"), Column("kind", "Kind"), Column("sn_mva", "Sn [MVA]", "float:3"),
                                                         Column("p_hv_mw", "P HV [MW]", "float:4"), Column("q_hv_mvar", "Q HV [MVAr]", "float:4"),
                                                         Column("p_lv_mw", "P LV [MW]", "float:4"), Column("pl_mw", "P loss [MW]", "float:5"),
                                                         Column("loading_percent", "Loading [%]", "float:1"), Column("tap_pos", "Tap", "int"), Column("level", "Level")],
                                 rows("trafo_results", "trafo", "trafo"), CALC))
    sections.append(TableSection("Load results (per-asset consumption)", [Column("load", "Load"), Column("asset_id", "Asset"), Column("feeder_id", "Feeder"),
                                                                           Column("p_mw", "P [MW]", "float:4"), Column("q_mvar", "Q [MVAr]", "float:4"), Column("served", "Served", "bool")],
                                 rows("load_results", "load", "load"), CALC))
    notes = ["All numbers in this report are CALCULATED by an AC load flow; they are not measured telemetry.",
             f"Telemetry snapshot: {run.snapshot.get('mode')} (tolerance {run.snapshot.get('tolerance_min')} min); "
             f"{run.snapshot.get('dt_loads_measured')}/{run.snapshot.get('dt_loads_total')} DT loads from measurements."]
    notes += [f"Assumption: {a}" for a in run.assumptions]
    notes += [f"Fallback — {f['element']}: {f['reason']}" for f in run.fallbacks[:60]]
    sections.append(TextSection("Modelling assumptions & data fallbacks", notes, CALC))
    return ReportSpec(title=title or "Load flow analysis report", subtitle=_kv(run)["Scope"], sections=sections, generated_by=generated_by,
                      filters={"scope": run.scope.get("scope"), "scope_id": run.scope.get("scope_id")}, provenance=CALC,
                      disclaimer="Synthetic simulator-generated network; calculated results for demonstration.")


def comparison_spec(cmp_: dict[str, Any], *, generated_by: Optional[str] = None) -> ReportSpec:
    labels = cmp_["labels"]
    cols_h = [Column("metric", "Metric")] + [Column(f"v{i}", l, "float:4") for i, l in enumerate(labels)] + [Column(f"d{i}", f"Δ {l}", "float:4") for i, l in enumerate(labels) if i > 0]
    rows_h = [{"metric": h["metric"], **{f"v{i}": v for i, v in enumerate(h["values"])}, **{f"d{i}": d for i, d in enumerate(h["delta_vs_base"]) if i > 0}} for h in cmp_["headline"]]
    sections: list[Any] = [KVSection("Compared studies", {f"{i + 1}": l + (" (baseline)" if i == 0 else "") for i, l in enumerate(labels)}, CALC),
                           TableSection("Headline metrics", cols_h, rows_h, CALC)]

    def flat(rows: list[dict[str, Any]], f: str, name_cols: list[str]) -> tuple[list, list]:
        cols = [Column("id", name_cols[0])] + [Column(f"{f}_{i}", l, "float:4") for i, l in enumerate(labels)] + [Column(f"{f}_d{i}", f"Δ {l}", "float:4") for i, l in enumerate(labels) if i > 0]
        rr = [{"id": r["id"], **{f"{f}_{i}": v for i, v in enumerate(r[f])}, **{f"{f}_d{i}": d for i, d in enumerate(r[f + "_delta"]) if i > 0}} for r in rows]
        return cols, rr

    for key, fld, title, nm in (("buses", "vm_pu", "Bus voltage [pu] by study", ["Bus"]), ("lines", "loading_percent", "Line loading [%] by study", ["Line"]),
                                ("trafos", "loading_percent", "Transformer loading [%] by study", ["Transformer"]), ("sources", "p_mw", "Source P [MW] by study", ["Source"])):
        cols, rr = flat(cmp_[key], fld, nm)
        sections.append(TableSection(title, cols, rr, CALC))
    return ReportSpec(title="Load flow scenario comparison", sections=sections, generated_by=generated_by, provenance=CALC)


def timeseries_spec(ts: dict[str, Any], *, title: str = "Load flow time series", generated_by: Optional[str] = None) -> ReportSpec:
    x = [t[5:16].replace("T", " ") for t in ts["timestamps"]]
    s = ts["series"]
    sections: list[Any] = [
        KVSection("Run", {"Scope": f"{ts['scope']['scope']} {ts['scope'].get('scope_id') or ''}", "Mode": ts["mode"], "Step [min]": ts["step_min"],
                          "Steps": len(x), "Converged": f"{sum(1 for c in ts['converged'] if c)}/{len(x)}", "Runtime [ms]": ts["runtime_ms"]}, CALC),
        ChartSection("Total load and losses", "line", [Series("Load MW", x, s["load_mw"]), Series("Losses MW ×10", x, [None if v is None else v * 10 for v in s["losses_mw"]])], provenance=CALC),
        ChartSection("Voltage envelope", "line", [Series("Min V [pu]", x, s["min_vm_pu"]), Series("Max V [pu]", x, s["max_vm_pu"])], provenance=CALC),
        ChartSection("Maximum loading", "line", [Series("Line %", x, s["max_line_loading_pct"]), Series("Transformer %", x, s["max_trafo_loading_pct"])], provenance=CALC),
    ]
    cols = [Column("t", "Time")] + [Column(k, k.replace("_", " "), "float:4") for k in s]
    rows = [{"t": x[i], **{k: s[k][i] for k in s}} for i in range(len(x))]
    sections.append(TableSection("Series", cols, rows, CALC))
    m = ts.get("measured") or {}
    if m.get("ptr_lv_p_mw"):
        sections.append(TableSection("Measured aggregates (separate from calculated)", [Column("t", "Time"), Column("ptr", "Σ PTR LV P measured [MW]", "float:3"), Column("dt", "Σ DT load measured [MW]", "float:3"),
                                                                                         Column("calc", "Σ PTR LV P calculated [MW]", "float:3")],
                                     [{"t": x[i], "ptr": m["ptr_lv_p_mw"][i], "dt": m["dt_p_mw"][i], "calc": (m.get("calculated_ptr_lv_p_mw") or [None] * len(x))[i]} for i in range(len(x))],
                                     Provenance(data_class="measured", source="telemetry (simulator)")))
    return ReportSpec(title=title, sections=sections, generated_by=generated_by, provenance=CALC)


def render_spec(spec: ReportSpec, fmt: str) -> RenderedReport:
    return render(spec, fmt)
