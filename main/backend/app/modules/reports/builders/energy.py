"""Reports 9-10: Energy Consumption, DER Generation."""
from __future__ import annotations

import numpy as np
import pandas as pd
from sqlalchemy import text

from app.engines.reports import ChartSection, Column, Series, TableSection
from app.modules.reports import calc
from app.modules.reports.base import DER_TYPES, IST, Ctx, ReportOut, fnum, hours_where, integrate_kwh, iso, kpi, pct, report, segment_kwh

SRC_TEL = "SCADA/RMS + AMI telemetry (table telemetry)"


def _c(key, label, fmt=None, align=None, width=None):
    return Column(key, label, fmt, align, width)


def _ist_day(ts: pd.Series) -> pd.Series:
    return (ts + pd.Timedelta(hours=5, minutes=30)).dt.strftime("%Y-%m-%d")


def _daily(seg: pd.DataFrame) -> pd.Series:
    """kWh per IST calendar day (an interval belongs to the day of its end timestamp)."""
    if seg.empty:
        return pd.Series(dtype=float)
    return seg.groupby(_ist_day(seg["ts"]))["kwh"].sum()


# ================================================================================================ 9. ENERGY CONSUMPTION
@report("energy_consumption", "Energy Consumption Report", "Energy",
        "Energy imported and delivered, daily and hourly profiles, consumption by substation, feeder and consumer category, peak-window share and load factor.",
        options=[{"key": "peak_start_h", "label": "Peak window start (IST hour)", "type": "number", "default": 18, "min": 0, "max": 23},
                 {"key": "peak_end_h", "label": "Peak window end (IST hour, exclusive)", "type": "number", "default": 22, "min": 1, "max": 24},
                 {"key": "top_n", "label": "Rows in ranking charts", "type": "number", "default": 15, "min": 5, "max": 50}], needs=("telemetry", "assets", "consumers"))
def energy_consumption(ctx: Ctx) -> ReportOut:
    A = ctx.assets()
    subs, fdr, dts, mtr = (A[A.asset_type == t] for t in ("substation", "feeder", "distribution_transformer", "smart_meter"))
    out = ReportOut()
    ss = ctx.telemetry(subs.asset_id.tolist(), ["p_kw"])
    ft = ctx.telemetry(fdr.asset_id.tolist(), ["p_kw"])
    dt = ctx.telemetry(dts.asset_id.tolist(), ["p_kw"])
    mt = ctx.telemetry(mtr.asset_id.tolist(), ["p_kw"])
    if ss.empty and ft.empty and dt.empty and mt.empty:
        out.empty = True
        out.notes.append("No energy telemetry was found for the selected scope and window.")
    seg_ss, seg_dt, seg_m = (segment_kwh(x) for x in (ss, dt, mt))
    e_ss, e_dt, e_m = (float(s.kwh.sum()) if len(s) else 0.0 for s in (seg_ss, seg_dt, seg_m))
    # delivered energy headline: DT level when available, else feeder heads
    seg_head = seg_dt if len(seg_dt) else segment_kwh(ft)
    head_name = "distribution transformers" if len(seg_dt) else "feeder heads"
    daily_ss, daily_head, daily_m = _daily(seg_ss), _daily(seg_head), _daily(seg_m)
    days = sorted(set(daily_ss.index) | set(daily_head.index) | set(daily_m.index))
    per_day = daily_head if len(daily_head) else daily_ss
    peak_day = per_day.idxmax() if len(per_day) else None
    low_day = per_day.idxmin() if len(per_day) else None
    demand = calc.bucket_total(ss, "p_kw", len(subs), "15min")
    peak_kw = float(demand.max()) if len(demand) else None
    avg_kw = float(demand.mean()) if len(demand) else None
    p0, p1 = int(ctx.opt("peak_start_h", 18)), int(ctx.opt("peak_end_h", 22))
    peak_share = None
    if len(seg_head):
        hr = (seg_head["ts"] + pd.Timedelta(hours=5, minutes=30)).dt.hour
        inpk = (hr >= p0) & (hr < p1) if p0 < p1 else ((hr >= p0) | (hr < p1))
        tot = float(seg_head.kwh.sum())
        peak_share = pct(float(seg_head.kwh[inpk].sum()), tot) if tot > 0 else None
    out.kpis += [
        kpi("Energy imported at substations", e_ss / 1000, "MWh", "trapezoidal integral of substation active power", 3), kpi(f"Energy delivered ({head_name})", float(seg_head.kwh.sum()) / 1000 if len(seg_head) else 0.0, "MWh", "trapezoidal integral", 3),
        kpi("Energy recorded by consumer meters", e_m / 1000, "MWh", "Σ smart-meter integrals (hourly samples)", 3), kpi("Days with data (IST)", len(days), "days", "calendar days with ≥1 valid interval"),
        kpi("Average daily energy delivered", float(per_day.mean()) / 1000 if len(per_day) else None, "MWh/day", "mean over days with data (partial first/last day included)", 3),
        kpi("Highest-consumption day (IST)", None if peak_day is None else f"{peak_day}  ({per_day[peak_day] / 1000:.3f} MWh)", "", "per-day integral"),
        kpi("Lowest-consumption day (IST)", None if low_day is None else f"{low_day}  ({per_day[low_day] / 1000:.3f} MWh)", "", "per-day integral"),
        kpi("Peak demand", None if peak_kw is None else peak_kw / 1000, "MW", "max 15-min fleet total of substation kW"), kpi("Average demand", None if avg_kw is None else avg_kw / 1000, "MW", "mean 15-min fleet total"),
        kpi("Load factor", None if not peak_kw else 100 * avg_kw / peak_kw, "%", "average ÷ peak demand", 2),
        kpi(f"Share of energy in the {p0:02d}:00–{p1:02d}:00 IST window", peak_share, "%", "interval energy inside the window ÷ total", 2),
    ]
    prov = ctx.prov("calculated", "integrals of measured active power")
    dr = [{"day": d, "import_mwh": fnum(daily_ss.get(d, np.nan) / 1000, 3) if d in daily_ss.index else None, "delivered_mwh": fnum(daily_head.get(d, np.nan) / 1000, 3) if d in daily_head.index else None,
           "meters_mwh": fnum(daily_m.get(d, np.nan) / 1000, 3) if d in daily_m.index else None} for d in days]
    out.sections.append(TableSection("Daily energy (IST days)", [_c("day", "Day (IST)"), _c("import_mwh", "Imported (MWh)", "float:3", "right"), _c("delivered_mwh", f"Delivered — {head_name} (MWh)", "float:3", "right"),
                                                                 _c("meters_mwh", "Consumer meters (MWh)", "float:3", "right")], dr, provenance=prov, totals={"import_mwh": "sum", "delivered_mwh": "sum", "meters_mwh": "sum"},
                                     description="An interval belongs to the IST day of its end timestamp; the first and last day may be partial."))
    if days:
        sers = [Series("Delivered (MWh)", days, [fnum(daily_head.get(d, 0.0) / 1000, 3) or 0 for d in days])]
        if len(daily_ss):
            sers.insert(0, Series("Imported (MWh)", days, [fnum(daily_ss.get(d, 0.0) / 1000, 3) or 0 for d in days]))
        out.sections.append(ChartSection("Daily energy (MWh)", "bar", sers, "Day (IST)", "MWh", provenance=prov))
    if len(demand):
        prof = demand.groupby((demand.index + pd.Timedelta(hours=5, minutes=30)).hour).mean() / 1000
        out.sections.append(TableSection("Average demand by hour of day (IST)", [_c("hour", "Hour (IST)", "int", "right"), _c("mw", "Average demand (MW)", "float:3", "right")],
                                         [{"hour": int(h), "mw": fnum(v, 3)} for h, v in prof.items()], provenance=prov))
        out.sections.append(ChartSection("Average demand by hour of day (MW, IST)", "line", [Series("MW", [f"{int(h):02d}:00" for h in prof.index], [round(float(v), 3) for v in prof.values])], "Hour (IST)", "MW", provenance=prov))
    # by substation / feeder
    seg_by = lambda seg: seg.groupby("asset_id")["kwh"].sum() if len(seg) else pd.Series(dtype=float)
    k_ss, k_f, k_dt = seg_by(seg_ss), seg_by(segment_kwh(ft)), seg_by(seg_dt)
    sname = dict(zip(subs.asset_id, subs.name))
    srow = [{"substation_id": i, "name": sname.get(i), "zone": ctx.zone_of(subs.set_index("asset_id").loc[i, "org_unit_id"]), "mwh": fnum(v / 1000, 3), "share": fnum(pct(v, e_ss), 2)} for i, v in k_ss.sort_values(ascending=False).items()]
    if srow:
        out.sections.append(TableSection("Energy imported by substation", [_c("substation_id", "Substation"), _c("name", "Name"), _c("zone", "Zone"), _c("mwh", "Energy (MWh)", "float:3", "right"), _c("share", "Share (%)", "float:2", "right")],
                                         srow, provenance=prov, totals={"mwh": "sum", "share": "sum"}))
        out.sections.append(ChartSection("Energy imported by substation (MWh)", "bar", [Series("MWh", [r["name"] or r["substation_id"] for r in srow], [r["mwh"] for r in srow])], "Substation", "MWh", provenance=prov))
    fname = dict(zip(fdr.asset_id, fdr.name))
    fsub = dict(zip(fdr.asset_id, fdr.substation_id))
    tot_f = float(k_f.sum()) if len(k_f) else 0.0
    frow = [{"feeder_id": i, "name": fname.get(i), "substation_id": fsub.get(i), "mwh": fnum(v / 1000, 3), "share": fnum(pct(v, tot_f), 2)} for i, v in k_f.sort_values(ascending=False).items()]
    if frow:
        out.sections.append(TableSection("Energy by feeder", [_c("feeder_id", "Feeder"), _c("name", "Name"), _c("substation_id", "Substation"), _c("mwh", "Energy (MWh)", "float:3", "right"), _c("share", "Share (%)", "float:2", "right")],
                                         frow, provenance=prov, totals={"mwh": "sum", "share": "sum"}))
        n = int(ctx.opt("top_n", 15))
        out.sections.append(ChartSection(f"Top {min(n, len(frow))} feeders by energy (MWh)", "hbar", [Series("MWh", [r["feeder_id"] for r in frow[:n]], [r["mwh"] for r in frow[:n]])], "", "MWh", provenance=prov))
    # by consumer category (meters ↔ consumers.category)
    if len(seg_m):
        cat = pd.read_sql_query(text("SELECT meter_id, category FROM consumers WHERE meter_id = ANY(:ids)"), ctx.db.connection(), params={"ids": mtr.asset_id.tolist()})
        cmap = dict(zip(cat.meter_id, cat.category.fillna("unclassified"))) if len(cat) else {}
        km = seg_by(seg_m)
        dfc = pd.DataFrame({"kwh": km, "cat": [cmap.get(i, "unclassified") for i in km.index]})
        g = dfc.groupby("cat").agg(kwh=("kwh", "sum"), meters=("kwh", "size")).sort_values("kwh", ascending=False)
        tot = float(g.kwh.sum())
        out.sections.append(TableSection("Consumption by consumer category (smart meters)", [_c("category", "Category"), _c("meters", "Meters", "int", "right"), _c("mwh", "Energy (MWh)", "float:3", "right"),
                                                                                              _c("share", "Share (%)", "float:2", "right"), _c("avg", "Average per meter (kWh)", "float:1", "right")],
                                         [{"category": c, "meters": int(r.meters), "mwh": fnum(r.kwh / 1000, 3), "share": fnum(pct(r.kwh, tot), 2), "avg": fnum(r.kwh / r.meters, 1)} for c, r in g.iterrows()],
                                         provenance=ctx.prov("measured", "AMI smart-meter telemetry, category from the consumer registry"), totals={"meters": "sum", "mwh": "sum", "share": "sum"}))
        out.sections.append(ChartSection("Consumption by category", "pie", [Series("MWh", list(g.index), [round(float(x) / 1000, 3) for x in g.kwh])], provenance=ctx.prov("measured", "AMI smart-meter telemetry")))
    out.notes += ["Energy = trapezoidal integral of active power between consecutive samples ≤ 2 h apart (no extrapolation over gaps). Days are IST calendar days.",
                  "Meter energy uses the hourly AMI power samples; it is a consumption estimate by integration, not a billing-register read-out (see the Power Loss report for billing comparison).",
                  f"Peak window is configurable (default 18:00–22:00 IST); demand is the sum of substation kW per 15-minute bucket (buckets with < 50 % of substations excluded)."]
    return out


# ================================================================================================ 10. DER GENERATION
@report("der_generation", "DER Generation Report", "Energy",
        "Solar/wind/other DER generation, capacity factor, availability, BESS charge/discharge and state of charge, share of imported energy and reverse-flow exposure of feeders.",
        options=[{"key": "top_n", "label": "Rows in ranking tables", "type": "number", "default": 15, "min": 5, "max": 50}], needs=("telemetry", "assets"))
def der_generation(ctx: Ctx) -> ReportOut:
    A = ctx.assets()
    der = A[A.asset_type.isin(DER_TYPES)].copy()
    out = ReportOut()
    if der.empty:
        out.empty = True
        out.notes.append("No DER installations (solar, wind, BESS, other) in the selected scope.")
        return out
    tel = ctx.telemetry(der.asset_id.tolist(), ["p_kw", "q_kvar", "irradiance_wm2", "module_temp_c", "availability_pct", "soc_pct", "energy_kwh", "energy_charged_kwh"])
    if tel.empty:
        out.empty = True
        out.notes.append("DER assets exist but no telemetry was received in this window.")
    rated = der.rated_kw.copy()
    attr_kw = der["attrs"].apply(lambda a: (a or {}).get("rated_kw") if isinstance(a, dict) else None)
    der["rated"] = rated.fillna(pd.to_numeric(attr_kw, errors="coerce")).fillna(der.rated_kva)
    gen_ids = der[der.asset_type != "bess"].asset_id
    bess_ids = der[der.asset_type == "bess"].asset_id
    gen = integrate_kwh(tel[tel.asset_id.isin(gen_ids)], sign="pos") if not tel.empty else pd.Series(dtype=float)
    dis = integrate_kwh(tel[tel.asset_id.isin(bess_ids)], sign="pos") if not tel.empty else pd.Series(dtype=float)
    chg = integrate_kwh(tel[tel.asset_id.isin(bess_ids)], sign="neg") if not tel.empty else pd.Series(dtype=float)
    st = calc.asset_stats(tel)
    avail = tel.groupby("asset_id")["availability_pct"].mean() if "availability_pct" in tel and not tel.empty else pd.Series(dtype=float)
    irr = tel.groupby("asset_id")["irradiance_wm2"].mean() if "irradiance_wm2" in tel and not tel.empty else pd.Series(dtype=float)
    soc = tel.groupby("asset_id")["soc_pct"].agg(["min", "mean", "max"]) if "soc_pct" in tel and not tel.empty else pd.DataFrame()
    ss = ctx.telemetry(A[A.asset_type == "substation"].asset_id.tolist(), ["p_kw"])
    e_import = float(integrate_kwh(ss).sum()) if not ss.empty else 0.0
    rows = []
    for _, d in der.sort_values(["asset_type", "asset_id"]).iterrows():
        aid, is_b = d.asset_id, d.asset_type == "bess"
        r = st.loc[aid] if aid in st.index else None
        e = float(dis.get(aid, 0.0)) if is_b else float(gen.get(aid, 0.0))
        cf = None if is_b or not d.rated or not tel.shape[0] else pct(e, d.rated * ctx.hours)
        rows.append({"asset_id": aid, "type": d.asset_type, "name": d["name"], "feeder_id": d.feeder_id, "substation_id": d.substation_id, "rated_kw": fnum(d.rated, 1), "gen_kwh": fnum(e, 1),
                     "peak_kw": fnum(None if r is None else r.get("p_peak"), 1), "peak_ts": None if r is None else iso(r.get("p_peak_ts")), "cf": fnum(cf, 2), "avail": fnum(avail.get(aid), 1),
                     "irr": fnum(irr.get(aid), 0), "chg_kwh": fnum(float(chg.get(aid, 0.0)), 1) if is_b else None,
                     "rte": fnum(pct(float(dis.get(aid, 0.0)), float(chg.get(aid, 0.0))), 1) if is_b and float(chg.get(aid, 0.0)) > 0 else None,
                     "soc_min": fnum(soc.loc[aid, "min"], 1) if aid in soc.index else None, "soc_max": fnum(soc.loc[aid, "max"], 1) if aid in soc.index else None})
    e_gen = float(gen.sum()) if len(gen) else 0.0
    cfs = [r["cf"] for r in rows if r["cf"] is not None]
    fleet = calc.bucket_total(tel[tel.asset_id.isin(gen_ids)], "p_kw", len(gen_ids), "15min", min_cov=0.5) if len(gen_ids) and not tel.empty else pd.Series(dtype=float)
    # reverse flow: feeders that export (negative P) while carrying DER
    f_ids = sorted({f for f in der.feeder_id.dropna()})
    rev = []
    if f_ids:
        ft = ctx.telemetry(f_ids, ["p_kw"])
        if not ft.empty:
            h = hours_where(ft, ft.p_kw < 0)
            ex = integrate_kwh(ft, sign="neg")
            fn = dict(zip(A.asset_id, A.name))
            for fid in f_ids:
                if fid in h.index and h[fid] > 0:
                    rev.append({"feeder_id": fid, "name": fn.get(fid), "hours": fnum(h[fid], 2), "export_kwh": fnum(ex.get(fid, 0.0), 1), "peak_export_kw": fnum(-ft[ft.asset_id == fid].p_kw.min(), 1)})
    out.kpis += [
        kpi("DER installations in scope", len(der), "count", "assets"), kpi("Installed generation capacity (solar/wind/other)", float(der[der.asset_type != "bess"].rated.sum()), "kW", "rated_kw (else attrs.rated_kw, else rated kVA)", 1),
        kpi("BESS capacity (power rating)", float(der[der.asset_type == "bess"].rated.sum()), "kW", "rated_kw", 1),
        kpi("Energy generated (solar/wind/other)", e_gen / 1000, "MWh", "integral of positive DER power", 3), kpi("Peak fleet generation", float(fleet.max()) if len(fleet) else None, "kW", "max 15-min fleet total", 1),
        kpi("Average capacity factor", sum(cfs) / len(cfs) if cfs else None, "%", "energy ÷ (rated kW × window hours), generators only", 2),
        kpi("Generation as share of substation import", pct(e_gen, e_import) if e_import > 0 else None, "%", "DER energy ÷ imported energy at substations", 2),
        kpi("BESS discharged", float(dis.sum()) / 1000 if len(dis) else 0.0, "MWh", "integral of positive BESS power", 3), kpi("BESS charged", float(chg.sum()) / 1000 if len(chg) else 0.0, "MWh", "integral of negative BESS power", 3),
        kpi("BESS round-trip efficiency", pct(float(dis.sum()), float(chg.sum())) if len(chg) and float(chg.sum()) > 0 else None, "%", "discharged ÷ charged over the window (SoC change not corrected)", 1),
        kpi("Feeders with reverse power flow", len(rev), "count", "feeders with DER whose active power was negative at some sample"),
    ]
    prov = ctx.prov("measured", "DER telemetry (solar/wind/BESS) via SCADA/RMS")
    out.sections.append(TableSection("DER installations", [_c("asset_id", "Asset"), _c("type", "Type"), _c("name", "Name"), _c("feeder_id", "Feeder"), _c("substation_id", "Substation"), _c("rated_kw", "Rated (kW)", "float:1", "right"),
                                                           _c("gen_kwh", "Generated / discharged (kWh)", "float:1", "right"), _c("peak_kw", "Peak (kW)", "float:1", "right"), _c("peak_ts", "Peak time (UTC)"),
                                                           _c("cf", "Capacity factor (%)", "float:2", "right"), _c("avail", "Availability (%)", "float:1", "right"), _c("irr", "Avg irradiance (W/m²)", "float:0", "right"),
                                                           _c("chg_kwh", "BESS charged (kWh)", "float:1", "right"), _c("rte", "BESS RTE (%)", "float:1", "right"), _c("soc_min", "SoC min (%)", "float:1", "right"),
                                                           _c("soc_max", "SoC max (%)", "float:1", "right")], rows, provenance=prov, totals={"rated_kw": "sum", "gen_kwh": "sum", "chg_kwh": "sum"}))
    gs = sorted([r for r in rows if r["type"] != "bess" and r["gen_kwh"] is not None], key=lambda r: -r["gen_kwh"])
    if gs:
        out.sections.append(ChartSection("Energy generated per installation (kWh)", "bar", [Series("kWh", [r["asset_id"] for r in gs], [r["gen_kwh"] for r in gs])], "Installation", "kWh", provenance=ctx.prov("calculated", "integral of DER power")))
    if len(fleet):
        prof = fleet.groupby((fleet.index + pd.Timedelta(hours=5, minutes=30)).hour).mean()
        out.sections.append(TableSection("Fleet generation by hour of day (IST)", [_c("hour", "Hour (IST)", "int", "right"), _c("kw", "Average generation (kW)", "float:1", "right")],
                                         [{"hour": int(h), "kw": fnum(v, 1)} for h, v in prof.items()], provenance=ctx.prov("calculated", "15-min fleet totals averaged per IST hour")))
        out.sections.append(ChartSection("Average solar/wind generation by hour of day (kW, IST)", "line", [Series("kW", [f"{int(h):02d}:00" for h in prof.index], [round(float(v), 1) for v in prof.values])], "Hour (IST)", "kW",
                                         provenance=ctx.prov("calculated", "15-min fleet totals averaged per IST hour")))
        seg = segment_kwh(tel[tel.asset_id.isin(gen_ids)], sign="pos")
        dly = _daily(seg)
        if len(dly):
            out.sections.append(ChartSection("Daily generation (MWh, IST days)", "bar", [Series("MWh", list(dly.index), [round(float(v) / 1000, 3) for v in dly.values])], "Day (IST)", "MWh", provenance=ctx.prov("calculated", "integral of DER power")))
    if rev:
        out.sections.append(TableSection("Feeders with reverse power flow (DER export)", [_c("feeder_id", "Feeder"), _c("name", "Name"), _c("hours", "Hours exporting", "float:2", "right"), _c("export_kwh", "Exported (kWh)", "float:1", "right"),
                                                                                           _c("peak_export_kw", "Peak export (kW)", "float:1", "right")], sorted(rev, key=lambda r: -(r["hours"] or 0))[: int(ctx.opt("top_n", 15))],
                                         provenance=ctx.prov("calculated", "feeder telemetry (negative active power)")))
    out.notes += ["Generation = integral of the positive part of DER active power between consecutive samples ≤ 2 h apart. Capacity factor = generated kWh ÷ (rated kW × window hours); for short windows that include night hours it is naturally low.",
                  "BESS: discharged = positive power, charged = negative power; round-trip efficiency is an energy ratio over the window and ignores the change in stored energy (state of charge).",
                  "Reverse flow is reported for feeders that carry at least one DER installation and had negative active power at some sample."]
    return out
