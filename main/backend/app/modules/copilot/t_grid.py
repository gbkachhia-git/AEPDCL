"""Grid-state tools (read): status, transformer loading, voltage violations, communication, solar, peak demand, energy comparison,
feeder loading, losses, outages, alerts. Every number comes from the platform's own services / the database — nothing is estimated here.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import text

from app.core import settings_service as ss
from app.core.errors import ApiError
from app.modules.copilot import cards as C
from app.modules.copilot.tools import ToolContext, ToolResult, tool
from app.modules.dashboard import service as dash
from app.modules.dashboard.common import DE_ENERGISED_PU, TRANSFORMER_TYPES, Window, resolve_window, scope_params, scope_sql
from app.modules.telemetry import repository as repo

log = logging.getLogger("copilot.grid")
IST = timezone(timedelta(hours=5, minutes=30))
DASH = ("dashboard:read", "telemetry:read")


# ------------------------------------------------------------------------------------------------ helpers
def anchor(ctx: ToolContext) -> datetime:
    if ctx.now is None:
        ctx.now = repo.time_anchor(ctx.db)
    return ctx.now


def ist(ts: Any) -> str:
    if ts is None:
        return "n/a"
    if isinstance(ts, str):
        ts = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    return ts.astimezone(IST).strftime("%d %b %H:%M IST")


def ist_midnight(now: datetime) -> datetime:
    return now.astimezone(IST).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)


def loading_class(v: float | None, lo: dict[str, Any]) -> str:
    if v is None:
        return "grey"
    if v > lo["high_max"]:
        return "critical"
    if v > lo["warning_max"]:
        return "high"
    if v > lo["normal_max"]:
        return "warning"
    return "normal"


def volt_class(v: float | None, vt: dict[str, Any]) -> str:
    if v is None:
        return "grey"
    if v < vt["warning_low"] or v > vt["warning_high"]:
        return "critical"
    if v < vt["normal_low"] or v > vt["normal_high"]:
        return "warning"
    return "normal"


def zone_map(db) -> dict[int, dict[str, Any]]:
    """org_unit_id -> {zone_id, zone, chain}.

    `chain` = the unit itself and every ancestor (region, zone, circle, division …) with its normalised name, level and ordinal alias, so a
    filter "Zone 1" / "Pune Zone" / "Region 1" / "Rastapeth Urban Circle" matches any asset below that unit. `zone`/`zone_id` stay the
    asset's zone (None for units above the zone level)."""
    from app.modules.assets.orgref import OrgIndex, _core_words, norm

    rows = db.execute(text("SELECT id, unit_id, name, level, parent_id FROM org_units")).mappings().all()
    by_id = {r["id"]: r for r in rows}
    idx = OrgIndex([dict(r) for r in rows])
    ent: dict[int, dict[str, Any]] = {}
    for r in rows:
        n = norm(r["name"])
        a = idx.alias_of(dict(r)) if r["level"] != "discom" else None
        ent[r["id"]] = {"unit_id": r["unit_id"], "name_norm": n, "core": _core_words(n), "level": r["level"], "alias_norm": norm(a) if a else None}
    out: dict[int, dict[str, Any]] = {}
    for r in rows:
        chain, zone, cur, hops = [], None, r, 0
        while cur is not None and hops < 10:
            chain.append(ent[cur["id"]])
            if cur["level"] == "zone" and zone is None:
                zone = cur
            cur, hops = by_id.get(cur["parent_id"]), hops + 1
        out[r["id"]] = {"zone_id": zone["unit_id"] if zone else None, "zone": zone["name"] if zone else None, "chain": chain}
    return out


def zone_match(zone_q: str | None, z: dict[str, Any] | None) -> bool:
    """True when the asset's org unit is, or lies below, the unit the user named (id, name, ordinal alias "Zone 1", name without level word)."""
    from app.modules.assets.orgref import _core_words, _level_hint, norm

    if not zone_q:
        return True
    if not z:
        return False
    raw = zone_q.strip().lower()
    qn = norm(zone_q)
    core, hint = _core_words(qn), _level_hint(qn)
    for e in z.get("chain") or []:
        if raw == e["unit_id"].lower() or qn == e["name_norm"] or qn == e.get("alias_norm") or (core and e["core"] == core and (hint is None or hint == e["level"])):
            return True
    zn, zid = (z.get("zone") or "").lower(), (z.get("zone_id") or "").lower()
    return bool(zn) and (raw in (zid, zn) or zn.startswith(raw) or (raw.isdigit() and f"zone {raw}" in zn))


def resolve_zone_arg(ctx: ToolContext, a: dict[str, Any]) -> ToolResult | None:
    """Validate the org-unit argument (`zone`: a name, id or ordinal such as "Zone 1" / "Pune Zone" / "in Baramati" / "Region 1").

    Unknown or ambiguous → an honest "not found" ToolResult (the caller returns it). Known → `a["zone"]` is rewritten to the unit's
    canonical name so the answer reads "… in Pune Zone"."""
    q = a.get("zone")
    if not q:
        return None
    from app.modules.assets.orgref import load_index

    idx = load_index(ctx.db)
    r = idx.resolve(str(q))
    if r.status != "found":
        return ToolResult(status="empty", summary=r.message or f"I could not find an organisation unit named '{q}'.", sources=["org_units"])
    a["zone"] = idx.ref_for_filter(r.unit)
    return None


def live_rows(ctx: ToolContext, types: tuple[str, ...] | list[str]) -> list[dict[str, Any]]:
    sp = scope_params(ctx.db, ctx.user)
    rows = ctx.db.execute(text(f"""
        SELECT a.asset_id, a.asset_type, a.name, a.feeder_id, a.substation_id, a.rated_kva, a.rated_kw, a.voltage_kv, a.org_unit_id, a.attrs,
               t.ts, t.last_seen_at, t.loading_pct, t.v_pu, t.supply_ok, t.comm_ok, t.temp_c, t.p_kw, t.q_kvar, t.s_kva, t.i_avg_a, t.pf, t.freq_hz,
               t.irradiance_wm2, t.availability_pct, t.soc_pct
        FROM assets a LEFT JOIN telemetry_latest t ON t.asset_id = a.asset_id
        WHERE a.deleted_at IS NULL AND a.asset_type = ANY(:types) {scope_sql(sp)}"""), {"types": list(types), **(sp or {})}).mappings().all()
    return [dict(r) for r in rows]


def stale_after() -> float:
    return float(ss.get_setting("telemetry.stale_after_s", 120) or 120)


def is_stale(r: dict[str, Any], now_wall: datetime) -> bool:
    ls = r.get("last_seen_at")
    return ls is None or (now_wall - ls).total_seconds() > stale_after()


def ref(r: dict[str, Any]) -> dict[str, Any]:
    return {"asset_id": r["asset_id"], "asset_type": r["asset_type"], "name": r.get("name")}


def f1(v: Any, nd: int = 1) -> float | None:
    return None if v is None else round(float(v), nd)


def _window(ctx: ToolContext, start: datetime, end: datetime) -> Window:
    return resolve_window(ctx.db, "custom", start, end)


# ------------------------------------------------------------------------------------------------ 1. grid status
@tool("grid.status", "read", DASH, "Current overall status of the grid: demand, generation, voltage, frequency, losses, outages, overloads, alarms.")
def grid_status(ctx: ToolContext, a: dict[str, Any]) -> ToolResult:
    win = resolve_window(ctx.db, "24h", None, None)
    s = dash.summary(ctx.db, ctx.user, win)
    k = s["kpis"]

    def v(key: str):
        return (k.get(key) or {}).get("value")

    items = []
    for key, label, route in (("active_power_mw", "Demand", "/rms"), ("generation_mw", "DER generation", "/energy"), ("avg_voltage_pu", "Avg voltage", "/rms"),
                              ("avg_frequency_hz", "Frequency", "/rms"), ("avg_power_factor", "Power factor", "/rms"), ("network_losses_pct", "Network losses", "/losses"),
                              ("peak_demand_mw", "Peak (24 h)", "/rms"), ("available_capacity_mva", "Spare PTR capacity", "/assets"),
                              ("active_outages", "Active outages", "/outages"), ("overloaded_transformers", "Overloaded transformers", "/assets"),
                              ("low_voltage_locations", "Low-voltage locations", "/assets"), ("communication_failures", "Comm failures", "/assets"),
                              ("active_alarms", "Active alarms", "/alerts")):
        kk = k.get(key) or {}
        items.append({"label": label, "value": kk.get("value"), "unit": kk.get("unit"), "status": kk.get("status"), "route": route, "key": key})
    lines = []
    if v("active_power_mw") is not None:
        lines.append(f"Demand is **{v('active_power_mw'):.2f} MW** ({(k['reactive_power_mvar'] or {}).get('value')} MVAr) with DER generation of {v('generation_mw'):.2f} MW.")
    if v("avg_voltage_pu") is not None:
        lines.append(f"Average 11 kV bus voltage is {v('avg_voltage_pu'):.3f} pu, frequency {v('avg_frequency_hz'):.2f} Hz, power factor {v('avg_power_factor'):.2f}.")
    out_n, over_n, low_n, com_n, alm_n = (v("active_outages") or 0, v("overloaded_transformers") or 0, v("low_voltage_locations") or 0, v("communication_failures") or 0, v("active_alarms"))
    lines.append(f"Operational: **{out_n}** active outage(s), **{over_n}** overloaded transformer(s), {v('high_loaded_transformers') or 0} more above "
                 f"{ss.thresholds()['loading']['warning_max']:g} %, **{low_n}** low-voltage and {v('high_voltage_locations') or 0} high-voltage location(s), "
                 f"{com_n} communication failure(s), {alm_n if alm_n is not None else 'n/a'} active alarm(s).")
    if v("network_losses_pct") is not None:
        lines.append(f"Network losses over the last 24 h: {v('network_losses_pct'):.2f} % (calculated).")
    if v("peak_demand_mw") is not None:
        lines.append(f"Peak demand in the last 24 h: {v('peak_demand_mw'):.2f} MW; spare transformer capacity {v('available_capacity_mva')} MVA.")
    notes = []
    if s.get("stale"):
        notes.append("Telemetry is stale — the figures are the last known values, not live.")
    infra = s["infrastructure"]
    return ToolResult(summary=" ".join(lines), cards=[C.kpi_card("Grid status", items)], sources=["telemetry_latest", "telemetry", "alerts", "assets"], as_of=str(s["as_of"]), notes=notes,
                      data={"kpis": {x["key"]: x["value"] for x in items}, "infrastructure": {kk: infra.get(kk) for kk in ("substations", "feeders", "distribution_transformers", "consumers", "smart_meters")}},
                      method="Dashboard service: live values from telemetry_latest (stale assets excluded), 24 h range figures from cumulative registers.",
                      followups=["Show me all overloaded transformers", "Which feeders have voltage violations?", "Which substations are experiencing communication failures?"])


# ------------------------------------------------------------------------------------------------ 2/9. transformer loading
@tool("grid.transformer_loading", "read", DASH,
      "List transformers (distribution and power) whose live loading exceeds a threshold. Default threshold is the 'overloaded' limit (100 %).",
      {"threshold": {"type": "number", "description": "loading % above which a transformer is listed"}, "zone": {"type": "string"},
       "kind": {"type": "string", "enum": ["all", "distribution", "power"]}})
def transformer_loading(ctx: ToolContext, a: dict[str, Any]) -> ToolResult:
    th = ss.thresholds()
    lo = th["loading"]
    thr = float(a["threshold"]) if a.get("threshold") is not None else float(lo["high_max"])
    kind = a.get("kind") or "all"
    types = {"all": TRANSFORMER_TYPES, "distribution": ("distribution_transformer",), "power": ("power_transformer",)}.get(kind, TRANSFORMER_TYPES)
    wall = datetime.now(timezone.utc)
    if (bad := resolve_zone_arg(ctx, a)) is not None:
        return bad
    zm = zone_map(ctx.db)
    rows = [r for r in live_rows(ctx, types) if zone_match(a.get("zone"), zm.get(r["org_unit_id"]))]
    excluded_stale = sum(1 for r in rows if r["ts"] is not None and is_stale(r, wall))
    live = [r for r in rows if r["ts"] is not None and not is_stale(r, wall) and r["loading_pct"] is not None and r["supply_ok"] is not False
            and not (r["v_pu"] is not None and float(r["v_pu"]) < DE_ENERGISED_PU)]
    hit = sorted([r for r in live if float(r["loading_pct"]) > thr], key=lambda r: -float(r["loading_pct"]))
    mx = max(live, key=lambda r: float(r["loading_pct"]), default=None)
    as_of = max((r["ts"] for r in live), default=None)
    label = "overloaded (above %g %%)" % thr if thr >= lo["high_max"] else "above %g %% loading" % thr
    table_rows = [{"asset_id": r["asset_id"], "type": "Distribution" if r["asset_type"] == "distribution_transformer" else "Power", "loading_pct": f1(r["loading_pct"]),
                   "rated_kva": f1(r["rated_kva"], 0), "feeder": r["feeder_id"], "substation": r["substation_id"], "temp_c": f1(r["temp_c"]), "zone": (zm.get(r["org_unit_id"]) or {}).get("zone"),
                   "updated": ist(r["ts"])} for r in hit]
    cols = [C.col("asset_id", "Transformer", link="asset"), C.col("type", "Type"), C.col("loading_pct", "Loading %", "float:1"), C.col("rated_kva", "Rated kVA", "int"),
            C.col("feeder", "Feeder", link="asset"), C.col("substation", "Substation", link="asset"), C.col("temp_c", "Oil temp °C", "float:1"), C.col("zone", "Zone"), C.col("updated", "Updated")]
    zone_txt = f" in {a['zone']}" if a.get("zone") else ""
    notes = []
    if excluded_stale:
        notes.append(f"{excluded_stale} transformer(s) are not reporting and were left out (communication failure).")
    if not live:
        return ToolResult(status="empty", ok=True, summary="No live transformer loading data is available right now" + zone_txt + ".", notes=notes, sources=["telemetry_latest", "assets"])
    if not hit:
        mx_txt = f"The highest loading is {f1(mx['loading_pct'])} % on {mx['asset_id']}." if mx else ""
        return ToolResult(status="empty", summary=f"No transformer{zone_txt} is {label} right now ({len(live)} reporting). {mx_txt}", as_of=str(as_of), notes=notes,
                          sources=["telemetry_latest", "assets"], assets=[ref(mx)] if mx else [], data={"count": 0, "threshold": thr, "reporting": len(live)},
                          context={"rows": [], "threshold": thr}, followups=["Identify transformers operating above 80% capacity"])
    n_over = sum(1 for r in hit if float(r["loading_pct"]) > lo["high_max"])
    top = ", ".join(f"{r['asset_id']} ({f1(r['loading_pct'])} %)" for r in hit[:5])
    summ = f"**{len(hit)}** transformer(s){zone_txt} {label} as of {ist(as_of)}: {top}" + (" …" if len(hit) > 5 else ".")
    if thr < lo["high_max"]:
        summ += f" Of these, {n_over} exceed the overload limit ({lo['high_max']:g} %)."
    chart = C.chart_card("Loading of listed transformers", C.bar_option([r["asset_id"] for r in hit[:25]], [f1(r["loading_pct"]) for r in hit[:25]], name="Loading", unit="%",
                                                                       colors=[C.class_color(loading_class(float(r["loading_pct"]), lo)) for r in hit[:25]],
                                                                       limit_lines=[("Overload", float(lo["high_max"]), C.COLORS["critical"])]))
    return ToolResult(summary=summ, cards=[C.table_card("Transformers " + label, cols, table_rows, export_name="transformers_loading"), chart], assets=[ref(r) for r in hit], as_of=str(as_of),
                      notes=notes, sources=["telemetry_latest", "assets"], data={"count": len(hit), "overloaded": n_over, "threshold": thr, "ids": [r["asset_id"] for r in hit]},
                      method=f"Live loading_pct from telemetry_latest (assets silent for >{stale_after():g} s or de-energised excluded); thresholds from settings.",
                      context={"title": "Transformers " + label, "columns": cols, "rows": table_rows, "asset_ids": [r["asset_id"] for r in hit], "metric": "loading_pct"},
                      followups=[f"Investigate the overload on {hit[0]['asset_id']}", "Show only those in Zone 2", "Generate a report for all critical grid events"])


# ------------------------------------------------------------------------------------------------ 3. voltage violations
@tool("grid.voltage_violations", "read", DASH, "Feeders (and their buses/transformers) whose live voltage is outside the configured normal band.",
      {"zone": {"type": "string"}, "direction": {"type": "string", "enum": ["any", "low", "high"]}})
def voltage_violations(ctx: ToolContext, a: dict[str, Any]) -> ToolResult:
    th = ss.thresholds()
    vt = th["voltage"]
    direction = a.get("direction") or "any"
    wall = datetime.now(timezone.utc)
    if (bad := resolve_zone_arg(ctx, a)) is not None:
        return bad
    zm = zone_map(ctx.db)
    types = ("substation", "feeder", "distribution_transformer", "smart_meter")
    rows = [r for r in live_rows(ctx, types) if zone_match(a.get("zone"), zm.get(r["org_unit_id"]))]
    viol: dict[str, dict[str, Any]] = {}
    n_assets = 0
    as_of = None
    for r in rows:
        if r["ts"] is None or is_stale(r, wall) or r["v_pu"] is None:
            continue
        v = float(r["v_pu"])
        if v < DE_ENERGISED_PU or r["supply_ok"] is False:
            continue
        cls = volt_class(v, vt)
        if cls == "normal":
            continue
        low = v < vt["normal_low"]
        if (direction == "low" and not low) or (direction == "high" and low):
            continue
        n_assets += 1
        as_of = max(as_of, r["ts"]) if as_of else r["ts"]
        fid = r["feeder_id"] or (r["asset_id"] if r["asset_type"] == "feeder" else None)
        key = fid or r["substation_id"] or r["asset_id"]
        g = viol.setdefault(key, {"feeder": key, "substation": r["substation_id"], "count": 0, "worst_v": v, "worst_asset": r["asset_id"], "class": cls, "types": set()})
        g["count"] += 1
        g["types"].add(r["asset_type"])
        worse = abs(v - 1.0) > abs(g["worst_v"] - 1.0)
        if worse:
            g["worst_v"], g["worst_asset"] = v, r["asset_id"]
        if cls == "critical":
            g["class"] = "critical"
    groups = sorted(viol.values(), key=lambda g: (g["class"] != "critical", -abs(g["worst_v"] - 1.0)))
    if not groups:
        return ToolResult(status="empty", summary=f"No voltage violations right now: all reporting buses are within {vt['normal_low']:g}–{vt['normal_high']:g} pu.", sources=["telemetry_latest"],
                          data={"count": 0}, as_of=str(as_of) if as_of else None, context={"rows": []})
    trows = [{"feeder": g["feeder"], "substation": g["substation"], "violations": g["count"], "worst_v_pu": round(g["worst_v"], 4), "worst_asset": g["worst_asset"],
              "level": g["class"], "at": ", ".join(sorted(t.replace("_", " ") for t in g["types"]))} for g in groups]
    cols = [C.col("feeder", "Feeder", link="asset"), C.col("substation", "Substation", link="asset"), C.col("violations", "Locations", "int"), C.col("worst_v_pu", "Worst V (pu)", "float:4"),
            C.col("worst_asset", "Worst at", link="asset"), C.col("level", "Level"), C.col("at", "Asset types")]
    n_low = sum(1 for g in groups if g["worst_v"] < vt["normal_low"])
    top = ", ".join(f"{g['feeder']} ({g['worst_v']:.3f} pu)" for g in groups[:5])
    summ = (f"**{len(groups)}** feeder(s) have voltage outside {vt['normal_low']:g}–{vt['normal_high']:g} pu ({n_assets} locations; {n_low} low, {len(groups) - n_low} high) as of {ist(as_of)}: {top}"
            + (" …" if len(groups) > 5 else "."))
    chart = C.chart_card("Worst voltage per feeder", C.bar_option([g["feeder"] for g in groups[:20]], [round(g["worst_v"], 4) for g in groups[:20]], name="Worst V", unit="pu",
                                                                  colors=[C.class_color(g["class"]) for g in groups[:20]],
                                                                  limit_lines=[("Low", vt["normal_low"], C.COLORS["warning"]), ("High", vt["normal_high"], C.COLORS["warning"])]))
    return ToolResult(summary=summ, cards=[C.table_card("Feeders with voltage violations", cols, trows, export_name="voltage_violations"), chart],
                      assets=[{"asset_id": g["feeder"], "asset_type": "feeder", "name": None} for g in groups], as_of=str(as_of), sources=["telemetry_latest", "assets"],
                      data={"count": len(groups), "locations": n_assets, "ids": [g["feeder"] for g in groups]}, method="Live v_pu of substation, feeder, DT-secondary and meter buses grouped by feeder; de-energised (<0.2 pu) and silent assets excluded.",
                      context={"title": "Feeders with voltage violations", "columns": cols, "rows": trows, "asset_ids": [g["feeder"] for g in groups]},
                      followups=["Run a load flow for " + groups[0]["feeder"], "Investigate voltage violations"])


# ------------------------------------------------------------------------------------------------ 12. communication failures
@tool("grid.communication", "read", DASH, "Assets that are not communicating (silent longer than the stale limit, comm_ok=false, or never reported), grouped by substation.", {"zone": {"type": "string"}})
def communication(ctx: ToolContext, a: dict[str, Any]) -> ToolResult:
    wall = datetime.now(timezone.utc)
    if (bad := resolve_zone_arg(ctx, a)) is not None:
        return bad
    zm = zone_map(ctx.db)
    rows = [r for r in live_rows(ctx, ("substation", "power_transformer", "feeder", "distribution_transformer", "smart_meter", "solar_pv", "bess", "wind", "other_der"))
            if zone_match(a.get("zone"), zm.get(r["org_unit_id"]))]
    bad = []
    for r in rows:
        if r["ts"] is None:
            bad.append((r, "never reported", None))
        elif is_stale(r, wall):
            bad.append((r, "no data", (wall - r["last_seen_at"]).total_seconds()))
        elif r["comm_ok"] is False:
            bad.append((r, "comm_ok=false", 0.0))
    if not bad:
        return ToolResult(status="empty", summary=f"No communication failures: all {len(rows)} reporting assets sent data within the last {stale_after():g} s.", sources=["telemetry_latest"], data={"count": 0})
    by_sub: dict[str, dict[str, Any]] = {}
    for r, why, age in bad:
        sub = r["substation_id"] or (r["asset_id"] if r["asset_type"] == "substation" else "unassigned")
        g = by_sub.setdefault(sub, {"substation": sub, "assets": 0, "types": {}, "oldest_age_s": 0.0, "never": 0, "assets_list": []})
        g["assets"] += 1
        g["types"][r["asset_type"]] = g["types"].get(r["asset_type"], 0) + 1
        g["oldest_age_s"] = max(g["oldest_age_s"], age or 0.0)
        g["never"] += 1 if why == "never reported" else 0
        g["assets_list"].append(r["asset_id"])
    groups = sorted(by_sub.values(), key=lambda g: -g["assets"])
    trows = [{"substation": g["substation"], "assets": g["assets"], "types": ", ".join(f"{n} {t.replace('_', ' ')}" for t, n in sorted(g["types"].items(), key=lambda x: -x[1])),
              "never": g["never"], "oldest_silence_min": round(g["oldest_age_s"] / 60, 1)} for g in groups]
    cols = [C.col("substation", "Substation", link="asset"), C.col("assets", "Silent assets", "int"), C.col("types", "Asset types"), C.col("never", "Never reported", "int"),
            C.col("oldest_silence_min", "Longest silence (min)", "float:1")]
    summ = f"**{len(bad)}** asset(s) across **{len(groups)}** substation(s) are not communicating: " + ", ".join(f"{g['substation']} ({g['assets']})" for g in groups[:6]) + (" …" if len(groups) > 6 else ".")
    return ToolResult(summary=summ, cards=[C.table_card("Communication failures by substation", cols, trows, export_name="communication_failures")],
                      assets=[{"asset_id": g["substation"], "asset_type": "substation", "name": None} for g in groups if g["substation"] != "unassigned"], sources=["telemetry_latest", "assets"],
                      data={"count": len(bad), "substations": len(groups)}, as_of=wall.isoformat(), method=f"An asset is silent when its last message is older than {stale_after():g} s, it reports comm_ok=false, or it never reported.",
                      context={"title": "Communication failures", "columns": cols, "rows": trows, "asset_ids": [g["substation"] for g in groups]})


# ------------------------------------------------------------------------------------------------ 11. solar generation
@tool("grid.solar", "read", DASH, "Current solar (and other DER) generation per plant and in total, with irradiance and availability.")
def solar(ctx: ToolContext, a: dict[str, Any]) -> ToolResult:
    wall = datetime.now(timezone.utc)
    rows = live_rows(ctx, ("solar_pv", "wind", "other_der"))
    if not rows:
        return ToolResult(status="empty", summary="No solar or other DER installations are registered in your data scope.", sources=["assets"])
    live = [r for r in rows if r["ts"] is not None and not is_stale(r, wall)]
    def rated(r: dict[str, Any]) -> float:
        at = r.get("attrs") or {}
        return float(r["rated_kw"] or at.get("rated_kw") or r["rated_kva"] or 0.0)

    total = sum(float(r["p_kw"] or 0.0) for r in live)
    cap = sum(rated(r) for r in rows)
    as_of = max((r["ts"] for r in live), default=None)
    trows = [{"asset_id": r["asset_id"], "type": r["asset_type"].replace("_", " "), "output_kw": f1(r["p_kw"]), "rated_kw": f1(rated(r), 0), "irradiance": f1(r["irradiance_wm2"], 0),
              "availability": f1(r["availability_pct"], 0), "status": ("silent" if (r["ts"] is None or is_stale(r, wall)) else "reporting"), "updated": ist(r["ts"])}
             for r in sorted(rows, key=lambda r: -(float(r["p_kw"] or 0.0)))]
    cols = [C.col("asset_id", "Plant", link="asset"), C.col("type", "Type"), C.col("output_kw", "Output kW", "float:1"), C.col("rated_kw", "Rated kW", "int"), C.col("irradiance", "Irradiance W/m²", "int"),
            C.col("availability", "Availability %", "int"), C.col("status", "Status"), C.col("updated", "Updated")]
    hour = (as_of or wall).astimezone(IST).hour
    summ = f"Current DER generation is **{total / 1000:.2f} MW** ({total:,.0f} kW) from {len(live)} of {len(rows)} reporting plant(s) (installed {cap / 1000:.2f} MW) as of {ist(as_of)}."
    notes = []
    if total <= 0.5 and (hour < 7 or hour >= 18):
        notes.append(f"Output is ~0 because it is night/low-sun at {ist(as_of)} — expected for solar, not a fault.")
    if len(live) < len(rows):
        notes.append(f"{len(rows) - len(live)} plant(s) are silent; their output is not included in the total.")
    return ToolResult(summary=summ, cards=[C.table_card("DER generation by plant", cols, trows, export_name="der_generation")], assets=[ref(r) for r in rows], as_of=str(as_of) if as_of else None, notes=notes,
                      sources=["telemetry_latest", "assets"], data={"total_kw": round(total, 1), "plants_reporting": len(live), "plants": len(rows), "installed_kw": round(cap, 1)},
                      method="Σ p_kw of solar/wind/other-DER plants from telemetry_latest (silent plants excluded).", context={"title": "DER generation by plant", "columns": cols, "rows": trows, "asset_ids": [r['asset_id'] for r in rows]})


# ------------------------------------------------------------------------------------------------ 6. peak demand
@tool("grid.peak_demand", "read", DASH, "Peak system demand (MW) for today, yesterday or the last 24 h, with the time it occurred.",
      {"day": {"type": "string", "enum": ["today", "yesterday", "last_24h"]}})
def peak_demand(ctx: ToolContext, a: dict[str, Any]) -> ToolResult:
    now = anchor(ctx)
    day = a.get("day") or "today"
    mid = ist_midnight(now)
    start, end, label = {"today": (mid, now, "today (since 00:00 IST)"), "yesterday": (mid - timedelta(days=1), mid, "yesterday (IST)"),
                         "last_24h": (now - timedelta(hours=24), now, "the last 24 h")}.get(day, (mid, now, "today (since 00:00 IST)"))
    sp = scope_params(ctx.db, ctx.user)
    r = dash.range_electrical(ctx.db, sp, _window(ctx, start, end))
    pk = r.get("peak_kw")
    if pk is None:
        return ToolResult(status="empty", summary=f"There is not enough complete demand data to determine the peak for {label}.", sources=["telemetry"], notes=[f"Window {ist(start)} – {ist(end)}"])
    avg = r.get("avg_kw")
    series = [[p["ts"].isoformat() if hasattr(p["ts"], "isoformat") else p["ts"], round(p["kw"] / 1000, 3)] for p in (r.get("demand_series") or [])]
    cards = [C.kpi_card("Peak demand", [{"label": "Peak demand", "value": round(pk / 1000, 2), "unit": "MW", "route": "/rms"},
                                       {"label": "Average demand", "value": round(avg / 1000, 2) if avg is not None else None, "unit": "MW"},
                                       {"label": "Load factor", "value": f1(r.get("load_factor"), 3)}])]
    if series:
        cards.append(C.chart_card("System demand", C.line_option([{"name": "Demand (MW)", "points": series}], unit="MW"), "line"))
    cov = (r.get("coverage") or {}).get("covered_pct")
    summ = f"Peak demand {label} was **{pk / 1000:.2f} MW** at {ist(r.get('peak_ts'))}" + (f" (average {avg / 1000:.2f} MW, load factor {r['load_factor']:.2f})." if avg and r.get("load_factor") else ".")
    return ToolResult(summary=summ, cards=cards, sources=["telemetry (substation demand)"], as_of=ist(end), data={"peak_mw": round(pk / 1000, 3), "peak_ts": str(r.get("peak_ts")), "avg_mw": round(avg / 1000, 3) if avg else None,
                                                                                                     "window": [start.isoformat(), end.isoformat()]},
                      method="Maximum over time buckets of Σ(per-substation average kW); incomplete buckets ignored.", notes=([f"Data coverage in the window: {cov} %."] if cov is not None and cov < 95 else []),
                      followups=["Compare power consumption between yesterday and today", "Show hourly load profile for substation SS01"])


# ------------------------------------------------------------------------------------------------ 8. compare consumption
@tool("grid.compare_energy", "read", DASH, "Compare energy consumption (MWh) and the demand curve between today so far and the same period yesterday (and the full day yesterday).")
def compare_energy(ctx: ToolContext, a: dict[str, Any]) -> ToolResult:
    now = anchor(ctx)
    mid = ist_midnight(now)
    sp = scope_params(ctx.db, ctx.user)
    el = now - mid
    windows = {"today": (mid, now), "yesterday_same": (mid - timedelta(days=1), mid - timedelta(days=1) + el), "yesterday_full": (mid - timedelta(days=1), mid)}
    res: dict[str, dict[str, Any]] = {}
    for k_, (s_, e_) in windows.items():
        try:
            r = dash.range_electrical(ctx.db, sp, _window(ctx, s_, e_))
        except ApiError:
            r = {}
        en = (r or {}).get("energy") or {}
        res[k_] = {"mwh": en.get("gross_consumption_mwh"), "grid_mwh": en.get("grid_import_mwh"), "peak_mw": (r.get("peak_kw") / 1000) if r.get("peak_kw") else None,
                   "series": r.get("demand_series") or [], "window": (s_, e_)}
    t, y = res["today"]["mwh"], res["yesterday_same"]["mwh"]
    if t is None or y is None:
        return ToolResult(status="empty", summary="I could not compare the two days: energy register data is missing for " + ("today" if t is None else "yesterday") + " in the stored history.",
                          sources=["telemetry registers"], notes=["History may still be loading — try again in a few minutes."], data={"today_mwh": t, "yesterday_same_period_mwh": y})
    diff = t - y
    pct = (diff / y * 100.0) if y else None
    yfull = res["yesterday_full"]["mwh"]
    summ = (f"Today so far ({ist(mid)} – {ist(now)}) consumption is **{t:.1f} MWh** versus **{y:.1f} MWh** over the same period yesterday: "
            f"{'+' if diff >= 0 else ''}{diff:.1f} MWh" + (f" ({'+' if pct >= 0 else ''}{pct:.1f} %)." if pct is not None else ".")
            + (f" Yesterday's full-day total was {yfull:.1f} MWh." if yfull is not None else ""))
    bars = C.bar_option(["Yesterday (same period)", "Today so far"] + (["Yesterday (full day)"] if yfull is not None else []), [round(y, 1), round(t, 1)] + ([round(yfull, 1)] if yfull is not None else []),
                        name="Energy", unit="MWh", colors=[C.COLORS["grey"], C.COLORS["info"], C.COLORS["grey"]])

    def pts(key: str, shift_h: float) -> list[list[float]]:
        s0 = windows[key][0]
        return [[round(((p["ts"] - s0).total_seconds()) / 3600.0, 3), round(p["kw"] / 1000, 3)] for p in res[key]["series"] if hasattr(p["ts"], "isoformat")]

    cards = [C.chart_card("Consumption comparison", bars, "bar"),
             C.chart_card("Demand by hour of day (IST)", C.line_option([{"name": "Today", "points": pts("today", 0)}, {"name": "Yesterday", "points": pts("yesterday_full", 0)}], unit="MW", x_type="value"), "line")]
    return ToolResult(summary=summ, cards=cards, sources=["telemetry (cumulative energy registers)"], as_of=ist(now), data={"today_mwh": round(t, 2), "yesterday_same_period_mwh": round(y, 2), "delta_mwh": round(diff, 2), "delta_pct": round(pct, 2) if pct is not None else None, "yesterday_full_mwh": yfull},
                      method="Energy = increase of cumulative energy registers over the window (gross consumption = grid import + DER); today is compared with the same elapsed period yesterday.",
                      followups=["Show today's peak demand"])


# ------------------------------------------------------------------------------------------------ 5. feeder loading
@tool("grid.feeder_loading", "read", DASH, "Current loading of the 11 kV feeders (current vs rated), ranked.", {"zone": {"type": "string"}, "limit": {"type": "integer"}})
def feeder_loading(ctx: ToolContext, a: dict[str, Any]) -> ToolResult:
    th = ss.thresholds()
    lo = th["loading"]
    wall = datetime.now(timezone.utc)
    if (bad := resolve_zone_arg(ctx, a)) is not None:
        return bad
    zm = zone_map(ctx.db)
    rows = [r for r in live_rows(ctx, ("feeder",)) if zone_match(a.get("zone"), zm.get(r["org_unit_id"]))]
    # 11 kV feeders: voltage_kv 11 (registered) — fall back to all feeders if the field is missing
    f11 = [r for r in rows if r["voltage_kv"] is None or 10.0 <= float(r["voltage_kv"]) <= 12.0] or rows
    live = [r for r in f11 if r["ts"] is not None and not is_stale(r, wall) and r["loading_pct"] is not None]
    if not live:
        return ToolResult(status="empty", summary="No live feeder loading data is available.", sources=["telemetry_latest"])
    live.sort(key=lambda r: -float(r["loading_pct"]))
    vals = [float(r["loading_pct"]) for r in live]
    as_of = max(r["ts"] for r in live)
    trows = [{"asset_id": r["asset_id"], "substation": r["substation_id"], "loading_pct": f1(r["loading_pct"]), "current_a": f1(r["i_avg_a"]), "load_mw": f1((r["p_kw"] or 0) / 1000, 2),
              "v_pu": f1(r["v_pu"], 3), "level": loading_class(float(r["loading_pct"]), lo), "zone": (zm.get(r["org_unit_id"]) or {}).get("zone")} for r in live]
    cols = [C.col("asset_id", "Feeder", link="asset"), C.col("substation", "Substation", link="asset"), C.col("loading_pct", "Loading %", "float:1"), C.col("current_a", "Current A", "float:1"),
            C.col("load_mw", "Load MW", "float:2"), C.col("v_pu", "V (pu)", "float:3"), C.col("level", "Level"), C.col("zone", "Zone")]
    lim = int(a.get("limit") or 50)
    hi = [r for r in live if float(r["loading_pct"]) > lo["warning_max"]]
    summ = (f"**{len(live)}** 11 kV feeders reporting as of {ist(as_of)}: average loading {sum(vals) / len(vals):.1f} %, highest **{live[0]['asset_id']} at {vals[0]:.1f} %**, "
            f"lowest {live[-1]['asset_id']} at {vals[-1]:.1f} %. {len(hi)} feeder(s) are above {lo['warning_max']:g} %.")
    chart = C.chart_card("Feeder loading (top 25)", C.bar_option([r["asset_id"] for r in live[:25]], [round(float(r["loading_pct"]), 1) for r in live[:25]], name="Loading", unit="%",
                                                                colors=[C.class_color(loading_class(float(r["loading_pct"]), lo)) for r in live[:25]], limit_lines=[("Warning", float(lo["warning_max"]), C.COLORS["warning"])]))
    return ToolResult(summary=summ, cards=[C.table_card("11 kV feeder loading", cols, trows[:lim], export_name="feeder_loading"), chart], assets=[ref(r) for r in live[:25]], as_of=str(as_of),
                      sources=["telemetry_latest", "assets"], data={"count": len(live), "avg_pct": round(sum(vals) / len(vals), 2), "max_pct": round(vals[0], 2), "max_feeder": live[0]["asset_id"]},
                      method="Feeder loading_pct = average line current ÷ rated current (telemetry_latest).", context={"title": "11 kV feeder loading", "columns": cols, "rows": trows, "asset_ids": [r["asset_id"] for r in live], "metric": "loading_pct"},
                      followups=["Show only those in Zone 2", "Which feeders have voltage violations?"])


# ------------------------------------------------------------------------------------------------ 4. losses
@tool("grid.losses", "read", DASH, "Technical/commercial energy-loss ranking by substation or feeder over the last 24 h; flags abnormal (warning/critical) losses.",
      {"level": {"type": "string", "enum": ["substation", "feeder"]}, "top_n": {"type": "integer"}})
def losses(ctx: ToolContext, a: dict[str, Any]) -> ToolResult:
    from app.engines.losses import rank_hotspots
    from app.modules.analytics import losses as L

    level = a.get("level") or "substation"
    top_n = int(a.get("top_n") or 10)
    try:
        b = L.get_bundle(ctx.db, ctx.user, "24h", None, None)
    except ApiError as e:
        if getattr(e, "code", "") in ("no_data_in_window", "insufficient_data"):
            return ToolResult(status="empty", summary="I cannot rank losses yet: " + clean_msg(e.message), sources=["telemetry registers"],
                              notes=["Loss analysis needs energy-register history for the window; the history backfill may still be running."])
        raise
    views = [L.node_view(b, nl.id) for nl in b.analysis.nodes.values() if nl.level == level]
    key = "cumulative_loss_pct"
    views = [v for v in views if v.get(key) is not None]
    views.sort(key=lambda v: -v[key])
    abnormal = [v for v in views if v.get("severity") in ("warning", "critical")]
    if not views:
        return ToolResult(status="empty", summary=f"No {level}-level energy balance could be computed for the last 24 h (insufficient register coverage).", sources=["telemetry registers"])
    show = (abnormal or views)[:top_n]
    trows = [{"asset_id": v["id"], "name": v.get("name"), "loss_pct": f1(v[key], 2), "severity": v.get("severity"), "technical_pct": f1(v.get("technical_pct"), 2) if v.get("technical_pct") is not None else None,
              "loss_mwh": f1(v.get("loss_mwh"), 2) if v.get("loss_mwh") is not None else None} for v in show]
    cols = [C.col("asset_id", level.capitalize(), link="asset"), C.col("name", "Name"), C.col("loss_pct", "Loss %", "float:2"), C.col("severity", "Severity"), C.col("technical_pct", "Technical %", "float:2"),
            C.col("loss_mwh", "Loss MWh", "float:2")]
    th = ss.thresholds()["loss"]
    n_crit = sum(1 for v in abnormal if v.get("severity") == "critical")
    if abnormal:
        summ = (f"**{len(abnormal)}** of {len(views)} {level}(s) have abnormal energy losses over the last 24 h ({n_crit} critical, {len(abnormal) - n_crit} warning; "
                f"severity per the configured loss thresholds): " + ", ".join(f"{v['id']} ({v[key]:.1f} %)" for v in abnormal[:5]) + (" …" if len(abnormal) > 5 else "."))
    else:
        summ = f"No {level} is flagged for abnormal losses over the last 24 h. Highest: {views[0]['id']} at {views[0][key]:.2f} %."
    return ToolResult(summary=summ, cards=[C.table_card(f"{level.capitalize()} energy losses (24 h)", cols, trows, export_name="losses"),
                                           C.chart_card("Loss %", C.bar_option([r["asset_id"] for r in trows], [r["loss_pct"] for r in trows], name="Loss", unit="%",
                                                                              colors=[C.class_color({"critical": "critical", "warning": "warning"}.get(r["severity"], "normal")) for r in trows]))],
                      assets=[{"asset_id": v["id"], "asset_type": level, "name": v.get("name")} for v in show], sources=["telemetry registers", "analytics.losses"], data_class="calculated",
                      data={"abnormal": len(abnormal), "evaluated": len(views), "ids": [v["id"] for v in show]}, method="Energy balance: input energy − Σ downstream output over cumulative registers (commercial = residual after estimated technical loss).",
                      notes=list(b.warnings[:2]), context={"title": f"{level} losses", "columns": cols, "rows": trows, "asset_ids": [v["id"] for v in show]},
                      followups=["Investigate the power loss on " + show[0]["id"]])


def clean_msg(m: str) -> str:
    return (m or "")[:240]


# ------------------------------------------------------------------------------------------------ one named asset
@tool("asset.status", "read", ("dashboard:read", "telemetry:read", "assets:read"), "Current state of ONE named asset (DT-…, FDR-…, PTR-…, SS…, MTR-…): loading, voltage, power, temperature, communication, health, active alerts.",
      {"asset_id": {"type": "string"}})
def asset_status(ctx: ToolContext, a: dict[str, Any]) -> ToolResult:
    aid = str(a.get("asset_id") or "").strip().upper()
    sp = scope_params(ctx.db, ctx.user)
    row = ctx.db.execute(text(f"""
        SELECT a.asset_id, a.asset_type, a.name, a.feeder_id, a.substation_id, a.parent_asset_id, a.rated_kva, a.rated_kw, a.voltage_kv, a.health_score, a.status,
               t.ts, t.last_seen_at, t.loading_pct, t.v_pu, t.supply_ok, t.comm_ok, t.temp_c, t.p_kw, t.q_kvar, t.s_kva, t.i_avg_a, t.pf, t.freq_hz, t.soc_pct
        FROM assets a LEFT JOIN telemetry_latest t ON t.asset_id = a.asset_id
        WHERE a.deleted_at IS NULL AND upper(a.asset_id) = :aid {scope_sql(sp)}"""), {"aid": aid, **(sp or {})}).mappings().first()
    if row is None:
        return ToolResult(status="empty", summary=f"I could not find an asset '{aid}' in your data scope, so I can't report on it.", sources=["assets"], data={"found": False, "asset_id": aid})
    r = dict(row)
    wall = datetime.now(timezone.utc)
    lo, vt = ss.thresholds()["loading"], ss.thresholds()["voltage"]
    silent = r["ts"] is None or is_stale(r, wall)
    dead = r["supply_ok"] is False or (r["v_pu"] is not None and float(r["v_pu"]) < DE_ENERGISED_PU)
    items = [{"label": "Loading", "value": f1(r["loading_pct"]), "unit": "%", "status": loading_class(float(r["loading_pct"]), lo) if r["loading_pct"] is not None else None},
             {"label": "Voltage", "value": f1(r["v_pu"], 4), "unit": "pu", "status": volt_class(float(r["v_pu"]), vt) if r["v_pu"] is not None else None},
             {"label": "Active power", "value": f1(r["p_kw"]), "unit": "kW"}, {"label": "Reactive power", "value": f1(r["q_kvar"]), "unit": "kVAr"},
             {"label": "Current", "value": f1(r["i_avg_a"]), "unit": "A"}, {"label": "Power factor", "value": f1(r["pf"], 3)}, {"label": "Temperature", "value": f1(r["temp_c"]), "unit": "°C"},
             {"label": "Health score", "value": f1(r["health_score"], 0)}]
    items = [i for i in items if i["value"] is not None]
    alerts_n = None
    try:
        alerts_n = ctx.db.execute(text("SELECT count(*) FROM alerts WHERE asset_id = :a AND condition_active AND state IN ('open','acknowledged','assigned')"), {"a": aid}).scalar()
    except Exception:  # noqa: BLE001 — the alerts module may be absent
        ctx.db.rollback()
    parts = [f"**{r['asset_id']}** ({r['asset_type'].replace('_', ' ')}{', ' + r['name'] if r['name'] else ''}) on feeder {r['feeder_id'] or 'n/a'}, substation {r['substation_id'] or 'n/a'}."]
    if r["ts"] is None:
        parts.append("It has never reported telemetry.")
    elif silent:
        parts.append(f"It is **not communicating**: last data {ist(r['ts'])} (silent for more than {stale_after():g} s); the values below are last-known.")
    elif dead:
        parts.append("It is **de-energised** (no supply).")
    if r["loading_pct"] is not None:
        parts.append(f"Loading {float(r['loading_pct']):.1f} % of {f1(r['rated_kva'], 0) or '?'} kVA ({loading_class(float(r['loading_pct']), lo)}).")
    if r["v_pu"] is not None:
        parts.append(f"Voltage {float(r['v_pu']):.3f} pu.")
    if r["p_kw"] is not None:
        parts.append(f"Power {float(r['p_kw']):.1f} kW / {f1(r['q_kvar']) if r['q_kvar'] is not None else '?'} kVAr.")
    if alerts_n:
        parts.append(f"{alerts_n} active alert(s).")
    return ToolResult(summary=" ".join(parts), cards=[C.kpi_card(f"{r['asset_id']} — live values", items)] if items else [], assets=[ref(r)], as_of=str(r["ts"]) if r["ts"] else None,
                      sources=["telemetry_latest", "assets"], data={"found": True, "asset_id": r["asset_id"], "asset_type": r["asset_type"], "loading_pct": f1(r["loading_pct"]), "v_pu": f1(r["v_pu"], 4),
                                                                   "silent": bool(silent), "de_energised": bool(dead), "active_alerts": alerts_n},
                      notes=([f"Data is {int((wall - r['last_seen_at']).total_seconds())} s old."] if r["last_seen_at"] else []), context={"asset_ids": [r["asset_id"]], "source": "native"},
                      followups=[f"Investigate {r['asset_id']}", f"Run a load flow for {r['feeder_id'] or r['substation_id'] or r['asset_id']}"])


# ------------------------------------------------------------------------------------------------ 7. outages
@tool("outages.ranking", "read", ("outages:read",), "Feeders ranked by number of outages/faults in a period (default last 30 days), with durations and customers interrupted.",
      {"days": {"type": "integer"}, "top_n": {"type": "integer"}})
def outage_ranking(ctx: ToolContext, a: dict[str, Any]) -> ToolResult:
    from app.modules.outages import service as O

    days = int(a.get("days") or 30)
    now = anchor(ctx)
    frm = now - timedelta(days=days)
    f = O.faults(ctx.db, ctx.user, frm, now, top_n=int(a.get("top_n") or 10))
    rank = f.get("faulted_feeders") or []
    if not rank:
        return ToolResult(status="empty", summary=f"No outage or fault records exist for any feeder in the last {days} days (checked the outage register {ist(frm)} – {ist(now)}).",
                          sources=["outages"], data={"count": 0, "days": days}, notes=["The outage register is filled from live telemetry and SCADA/OMS events since the platform started."])
    trows = [{"feeder": r["feeder_id"], "faults": r["faults"], "total_min": r["total_duration_min"], "avg_min": r["avg_duration_min"], "customers": r.get("customers_interrupted"), "last": ist(r["last_fault_at"])} for r in rank]
    cols = [C.col("feeder", "Feeder", link="asset"), C.col("faults", "Outages", "int"), C.col("total_min", "Total min", "float:1"), C.col("avg_min", "Avg min", "float:1"), C.col("customers", "Customers interrupted", "int"), C.col("last", "Last")]
    summ = (f"In the last {days} days **{rank[0]['feeder_id']}** had the most outages (**{rank[0]['faults']}**, {rank[0]['total_duration_min']} min total). "
            "Ranking: " + ", ".join(f"{r['feeder_id']} ({r['faults']})" for r in rank[:5]) + f". Total faults recorded: {f['total_faults']}.")
    return ToolResult(summary=summ, cards=[C.table_card("Feeders by outage count", cols, trows, export_name="outage_ranking"),
                                           C.chart_card("Outages per feeder", C.bar_option([r["feeder"] for r in trows], [r["faults"] for r in trows], name="Outages", unit="count"))],
                      assets=[{"asset_id": r["feeder_id"], "asset_type": "feeder", "name": None} for r in rank], sources=["outages"], as_of=ist(now), data={"count": len(rank), "total_faults": f["total_faults"], "ids": [r["feeder_id"] for r in rank]},
                      context={"title": "Feeders by outage count", "columns": cols, "rows": trows, "asset_ids": [r["feeder_id"] for r in rank]})


@tool("outages.active", "read", ("outages:read",), "Currently active outages with affected assets and consumers.")
def outages_active(ctx: ToolContext, a: dict[str, Any]) -> ToolResult:
    from app.modules.outages import service as O

    ov = O.active_overview(ctx.db, ctx.user)
    items = ov.get("items") or ov.get("outages") or []
    n = len(items)
    if not n:
        return ToolResult(status="empty", summary="There are no active outages right now.", sources=["outages"], data={"count": 0}, as_of=ist(anchor(ctx)))
    rows = [{"outage": o.get("id"), "root": o.get("root_asset_id"), "feeder": o.get("feeder_id"), "state": o.get("state"), "started": ist(o.get("started_at")),
             "minutes": o.get("duration_min"), "consumers": o.get("customers_affected")} for o in items]
    cols = [C.col("root", "Root asset", link="asset"), C.col("feeder", "Feeder", link="asset"), C.col("state", "State"), C.col("started", "Started"), C.col("minutes", "Minutes", "float:1"), C.col("consumers", "Consumers", "int")]
    return ToolResult(summary=f"**{n}** active outage(s): " + ", ".join(str(r["root"]) for r in rows[:6]) + f". Consumers without supply: {sum(int(r['consumers'] or 0) for r in rows)}.",
                      cards=[C.table_card("Active outages", cols, rows)], assets=[{"asset_id": r["root"], "asset_type": None, "name": None} for r in rows if r["root"]], sources=["outages"], data={"count": n},
                      context={"rows": rows, "asset_ids": [r["root"] for r in rows if r["root"]]}, followups=["Investigate the outage on " + str(rows[0]["feeder"] or rows[0]["root"])])


# ------------------------------------------------------------------------------------------------ alerts
@tool("alerts.list", "read", ("alerts:read",), "List alerts by severity/state (default: active critical and high).", {"severity": {"type": "string"}, "limit": {"type": "integer"}})
def alerts_list(ctx: ToolContext, a: dict[str, Any]) -> ToolResult:
    from app.modules.alerts import service as AL

    sev = a.get("severity") or "critical,high"
    items, total = AL.list_alerts(ctx.db, ctx.user, sort="-severity", offset=0, limit=int(a.get("limit") or 25), severity=sev, active=True)
    summ_all = AL.summary(ctx.db, ctx.user)
    bysev = summ_all.get("by_severity") or {}
    if not items:
        return ToolResult(status="empty", summary=f"There are no active {sev.replace(',', '/')} alerts. Active alerts by severity: " + ", ".join(f"{k} {v}" for k, v in bysev.items() if v) + ".",
                          sources=["alerts"], data={"count": 0, "by_severity": bysev})
    rows = [{"id": x["id"], "severity": x["severity"], "category": x["category"], "asset_id": x["asset_id"], "title": clean_msg(x.get("title")), "state": x["state"], "raised": ist(x["raised_at"])} for x in items]
    cols = [C.col("id", "#", "int"), C.col("severity", "Severity"), C.col("category", "Category"), C.col("asset_id", "Asset", link="asset"), C.col("title", "Alert"), C.col("state", "State"), C.col("raised", "Raised")]
    return ToolResult(summary=f"**{total}** active {sev.replace(',', '/')} alert(s): " + "; ".join(f"{r['severity']} {r['category']} on {r['asset_id']}" for r in rows[:5]) + (" …" if total > 5 else "."),
                      cards=[C.table_card("Active alerts", cols, rows, export_name="alerts")], assets=[{"asset_id": r["asset_id"], "asset_type": None, "name": None} for r in rows], sources=["alerts"],
                      data={"count": total, "by_severity": bysev, "ids": [r["id"] for r in rows]}, context={"rows": rows, "asset_ids": [r["asset_id"] for r in rows]})
