"""Dashboard snapshot export (CSV / XLSX / PDF) rendered with the ENGINES-B report renderer from REAL data (same payloads as the UI)."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.engines.reports import ChartSection, Column, KVSection, Provenance, ReportSpec, Series, TableSection, TextSection, render


def _fmt(k: dict[str, Any]) -> str:
    v = k.get("value")
    if v is None:
        reason = (k.get("detail") or {}).get("reason") or k.get("hint") or "no data"
        return f"n/a ({reason})"
    u = f" {k['unit']}" if k.get("unit") else ""
    if isinstance(v, float):
        return f"{v:,.3f}".rstrip("0").rstrip(".") + u
    return f"{v:,}{u}" if isinstance(v, int) else f"{v}{u}"


def _iso(v: Any) -> str:
    return v.isoformat() if isinstance(v, datetime) else ("" if v is None else str(v))


def snapshot_spec(summary: dict[str, Any], insights: dict[str, Any] | None, series: dict[str, Any] | None, user_name: str, view: str, tabular: bool = False) -> ReportSpec:
    rng = summary["range"]
    asof = _iso(summary.get("as_of"))
    prov_m = Provenance(data_class="measured", source="telemetry / asset registry (database)", as_of=asof)
    prov_c = Provenance(data_class="measured", source="telemetry_latest / energy registers (database)", as_of=asof,
                        note="Energy, losses and peak are calculated from stored telemetry; other values are live readings.")
    sections: list[Any] = []
    K = summary["kpis"]
    names = {"infrastructure": "Grid infrastructure", "electrical": "Live electrical statistics", "operational": "Operational statistics"}
    for g, ids in summary["groups"].items():
        if tabular:  # CSV / XLSX carry tables, so the key figures become a table too
            rows = [{"figure": K[i]["label"], "value": K[i]["value"], "unit": K[i]["unit"] or "", "data_class": K[i]["data_class"],
                     "note": (K[i].get("detail") or {}).get("reason") or ("last-known value" if K[i].get("stale") else "")} for i in ids]
            sections.append(TableSection(title=names.get(g, g), columns=[Column("figure", "Figure"), Column("value", "Value", None, "right"), Column("unit", "Unit"),
                                                                         Column("data_class", "Data class"), Column("note", "Note")], rows=rows, provenance=prov_c if g == "electrical" else prov_m))
            continue
        items = {K[i]["label"]: _fmt(K[i]) for i in ids}
        sections.append(KVSection(title=names.get(g, g), items=items, provenance=prov_c if g == "electrical" else prov_m))
    cols_t = [Column("asset_id", "Asset"), Column("name", "Name"), Column("loading_pct", "Loading %", "0.0", "right"), Column("rated_kva", "Rated kVA", "0", "right"),
              Column("feeder_id", "Feeder"), Column("substation_id", "Substation")]
    cols_v = [Column("asset_id", "Asset"), Column("asset_type", "Type"), Column("name", "Name"), Column("v_pu", "V (pu)", "0.000", "right"), Column("class", "Class"),
              Column("feeder_id", "Feeder")]
    L = summary["lists"]
    if L["overloaded_transformers"] or L["high_loaded_transformers"]:
        sections.append(TableSection(title="Overloaded / highly loaded transformers (top 10 each)", columns=cols_t,
                                     rows=L["overloaded_transformers"] + L["high_loaded_transformers"], provenance=prov_m))
    if L["low_voltage"]:
        sections.append(TableSection(title="Low-voltage locations (lowest first)", columns=cols_v, rows=L["low_voltage"], provenance=prov_m))
    if L["high_voltage"]:
        sections.append(TableSection(title="High-voltage locations", columns=cols_v, rows=L["high_voltage"], provenance=prov_m))
    if L["comm_failures"]:
        sections.append(TableSection(title="Communication failures (oldest first)", columns=[Column("asset_id", "Asset"), Column("asset_type", "Type"), Column("name", "Name"),
                                                                                              Column("age_s", "Silent (s)", "0", "right"), Column("reason", "Reason")],
                                     rows=L["comm_failures"], provenance=prov_m))
    if L["outages"]:
        sections.append(TableSection(title="Active outages (derived from live telemetry)", columns=[Column("asset_id", "Asset"), Column("asset_type", "Type"), Column("name", "Name"),
                                                                                                    Column("consumers", "Consumers", "0", "right")], rows=L["outages"], provenance=prov_m))
    if series and series.get("demand_generation"):
        xs = [_iso(p["ts"])[5:16].replace("T", " ") for p in series["demand_generation"]]
        sections.append(ChartSection(title="Demand and generation", chart_type="line", x_label=f"time (UTC), bucket {rng['bucket']}", y_label="MW",
                                     series=[Series("Demand (net import)", xs, [round(p["demand_mw"], 3) for p in series["demand_generation"]]),
                                             Series("DER generation", xs, [round(p["generation_mw"], 3) for p in series["demand_generation"]])], provenance=prov_m))
    if insights and insights.get("items"):
        rows = [{"kind": i["kind"], "severity": i["severity"], "asset": (i.get("asset") or {}).get("asset_id", ""), "title": i["title"], "data_class": i["data_class"],
                 "confidence": "" if i.get("confidence") is None else f"{i['confidence']:.2f}", "action": (i.get("recommendation") or {}).get("text", "")} for i in insights["items"]]
        sections.append(TableSection(title="AI insights and recommended actions", columns=[Column("kind", "Type"), Column("severity", "Severity"), Column("asset", "Asset"),
                                                                                         Column("title", "Insight"), Column("data_class", "Data class"), Column("confidence", "Conf."),
                                                                                         Column("action", "Recommended action")], rows=rows,
                                     provenance=Provenance(data_class="ai_inferred", source="forecast / anomaly / health / loss engines", as_of=_iso(insights.get("generated_at")))))
    sections.append(TextSection(title="Definitions", paragraphs=[f"{k}: {v}" for k, v in summary["definitions"].items()]))
    return ReportSpec(title="Grid Operations Dashboard Snapshot", subtitle=f"{view.title()} view · range {rng['key']} ({_iso(rng['from'])} → {_iso(rng['to'])})",
                      generated_at=datetime.now(timezone.utc).isoformat(timespec="seconds"), generated_by=user_name, sections=sections,
                      filters={"range": rng["key"], "view": view}, provenance=prov_m,
                      disclaimer="Telemetry in this demonstration is simulator-generated (synthetic) data; AI items are inferences, not validated predictions.")


def render_snapshot(spec: ReportSpec, fmt: str):
    return render(spec, fmt)
