"""Reports 1-4: Grid Performance, Substation Performance, Feeder Performance, Transformer Loading."""
from __future__ import annotations

import pandas as pd

from app.engines.reports import ChartSection, Column, Series, TableSection
from app.modules.reports import calc
from app.modules.reports.base import DER_TYPES, Ctx, ReportOut, class_of_voltage, fnum, hours_where, integrate_kwh, iso, kpi, loading_class, pct, report

SRC_TEL = "SCADA/RMS telemetry (table telemetry, origin as ingested)"
SRC_DB = "Asset registry, alerts and outages tables"


def _col(key, label, fmt=None, align=None, width=None):
    return Column(key, label, fmt, align, width)


def _g(row, key):
    v = row.get(key) if hasattr(row, "get") else row[key]
    return fnum(v) if isinstance(v, (int, float)) else v


def _pull(ctx: Ctx, types: tuple[str, ...], cols: list[str]):
    a = ctx.assets(*types)
    tel = ctx.telemetry(a.asset_id.tolist(), cols)
    if "loading_pct" in cols:
        tel = calc.ensure_loading(tel, a)
    return a, tel


def _alert_counts(al: pd.DataFrame, key: str) -> dict:
    if al.empty:
        return {}
    return al.groupby(key).size().to_dict()


def _crit_counts(al: pd.DataFrame, key: str) -> dict:
    if al.empty:
        return {}
    return al[al.severity == "critical"].groupby(key).size().to_dict()


def _hours(tel: pd.DataFrame, thr: float) -> pd.Series:
    if tel.empty:
        return pd.Series(dtype=float)
    return hours_where(tel, tel["loading_pct"] > thr)


# ================================================================================================ 1. GRID PERFORMANCE
@report("grid_performance", "Grid Performance Report", "Grid",
        "Network-wide demand, energy, voltage, frequency, power factor, DER contribution, losses, alerts and outages for the selected window.",
        scope_types=("network", "region", "zone", "circle", "division", "subdivision", "substation"), needs=("telemetry", "assets", "alerts", "outages"))
def grid_performance(ctx: Ctx) -> ReportOut:
    A = ctx.assets()
    typ = A.asset_type
    subs, feeders, dts, meters = (A[typ == t] for t in ("substation", "feeder", "distribution_transformer", "smart_meter"))
    der = A[typ.isin(DER_TYPES)]
    out = ReportOut()
    if subs.empty:
        out.empty = True
        out.notes.append("No substations found in the selected scope — grid-level demand cannot be computed.")
    ss_tel = ctx.telemetry(subs.asset_id.tolist(), ["p_kw", "q_kvar", "s_kva", "pf", "v_pu", "freq_hz", "loading_pct"])
    if not subs.empty and ss_tel.empty:
        out.empty = True
        out.notes.append("No substation telemetry was received in this window.")
    st = calc.asset_stats(ss_tel)
    freq = calc.display_freq(ctx.hours)
    demand = calc.bucket_total(ss_tel, "p_kw", len(subs), "15min")
    disp = calc.bucket_total(ss_tel, "p_kw", len(subs), freq)

    e_sub = float(st["kwh"].sum()) if "kwh" in st else 0.0
    kvah = float(st["kvah"].sum()) if "kvah" in st else 0.0
    der_tel = ctx.telemetry(der.asset_id.tolist(), ["p_kw"])
    gen_types = der[der.asset_type != "bess"].asset_id.tolist()
    bess_ids = der[der.asset_type == "bess"].asset_id.tolist()
    e_gen = float(integrate_kwh(der_tel[der_tel.asset_id.isin(gen_types)]).sum()) if not der_tel.empty else 0.0
    b = der_tel[der_tel.asset_id.isin(bess_ids)]
    e_dis, e_chg = (float(integrate_kwh(b, sign="pos").sum()), float(integrate_kwh(b, sign="neg").sum())) if not b.empty else (0.0, 0.0)
    dt_tel = ctx.telemetry(dts.asset_id.tolist(), ["p_kw"])
    e_dt = float(integrate_kwh(dt_tel).sum()) if not dt_tel.empty else 0.0
    supply = e_sub + e_gen + e_dis - e_chg
    ptr, ptr_tel = _pull(ctx, ("power_transformer",), ["loading_pct", "s_kva"])
    ptr_stats = calc.asset_stats(ptr_tel)
    al = calc.alerts_df(ctx)
    ou = calc.outages_df(ctx)

    peak = float(demand.max()) if len(demand) else None
    avg = float(demand.mean()) if len(demand) else None
    peak_ts = demand.idxmax() if len(demand) else None
    v = ss_tel["v_pu"].dropna() if "v_pu" in ss_tel else pd.Series(dtype=float)
    f = ss_tel["freq_hz"].dropna() if "freq_hz" in ss_tel else pd.Series(dtype=float)
    loss_pct = pct(supply - e_dt, supply) if (e_dt > 0 and supply > 0) else None
    out.kpis += [
        kpi("Substations in scope", len(subs), "count", "assets"), kpi("Feeders in scope", len(feeders), "count", "assets"),
        kpi("Distribution transformers in scope", len(dts), "count", "assets"), kpi("Smart meters in scope", len(meters), "count", "assets"),
        kpi("DER installations in scope", len(der), "count", "assets"),
        kpi("Peak demand", None if peak is None else peak / 1000, "MW", "max of 15-min fleet totals (sum of substation mean kW per bucket; buckets with <50% of substations reporting excluded)"),
        kpi("Peak demand time", iso(peak_ts), "UTC", "bucket start of the peak"),
        kpi("Average demand", None if avg is None else avg / 1000, "MW", "mean of the 15-min fleet totals"),
        kpi("Load factor", None if not peak else 100 * avg / peak, "%", "average demand ÷ peak demand"),
        kpi("Energy imported at substations", e_sub / 1000, "MWh", "trapezoidal integral of substation active power"),
        kpi("Energy delivered at distribution transformers", e_dt / 1000, "MWh", "trapezoidal integral of DT active power"),
        kpi("DER generation (solar/wind/other)", e_gen / 1000, "MWh", "integral of DER active power"),
        kpi("BESS net discharge", (e_dis - e_chg) / 1000, "MWh", "discharge − charge"),
        kpi("Substation-to-DT energy gap", None if loss_pct is None else loss_pct, "%", "(imports + DER + BESS net − DT delivered) ÷ supply; technical + commercial, indicative"),
        kpi("Average voltage (substations)", None if v.empty else v.mean(), "pu", "mean of all samples", 4),
        kpi("Minimum / maximum voltage", None if v.empty else f"{v.min():.4f} / {v.max():.4f}", "pu", "extremes of all samples"),
        kpi("Average frequency", None if f.empty else f.mean(), "Hz", "mean of all samples", 4),
        kpi("Frequency min / max", None if f.empty else f"{f.min():.3f} / {f.max():.3f}", "Hz", "extremes"),
        kpi("Average power factor", None if kvah <= 0 else e_sub / kvah, "", "energy-weighted: kWh ÷ kVAh", 4),
        kpi("Highest power-transformer loading", None if ptr_stats.empty or "load_peak" not in ptr_stats else ptr_stats["load_peak"].max(), "%", "peak of PTR loading samples"),
        kpi("Alerts raised", len(al), "count", "alerts table, raised in window"), kpi("Critical alerts", int((al.severity == "critical").sum()) if len(al) else 0, "count", "alerts table"),
        kpi("Outages overlapping the window", len(ou), "count", "outages table"),
        kpi("Customers interrupted", int(ou.customers_affected.sum()) if len(ou) else 0, "count", "sum of customers_affected of those outages"),
    ]
    name = dict(zip(subs.asset_id, subs.name))
    rows = []
    for aid in subs.asset_id:
        r = st.loc[aid] if aid in st.index else None
        feeds = feeders[feeders.substation_id == aid]
        ndt = int((dts.substation_id == aid).sum())
        rows.append({"substation_id": aid, "name": name[aid], "zone": ctx.zone_of(subs.set_index("asset_id").loc[aid, "org_unit_id"]),
                     "peak_mw": None if r is None else fnum(r.get("p_peak", float("nan")) / 1000), "avg_mw": None if r is None else fnum(r.get("p_avg", float("nan")) / 1000),
                     "energy_mwh": None if r is None else fnum(r.get("kwh", float("nan")) / 1000), "pf": None if r is None else fnum(r.get("pf", float("nan")), 4),
                     "v_min": None if r is None else fnum(r.get("v_min", float("nan")), 4), "v_max": None if r is None else fnum(r.get("v_max", float("nan")), 4),
                     "feeders": len(feeds), "dts": ndt, "alerts": int(_alert_counts(al, "substation_id").get(aid, 0)),
                     "outages": int((ou.substation_id == aid).sum()) if len(ou) else 0})
    prov = ctx.prov("measured", SRC_TEL)
    out.sections.append(TableSection("Substation summary", [
        _col("substation_id", "Substation"), _col("name", "Name"), _col("zone", "Zone"), _col("peak_mw", "Peak (MW)", "float:3", "right"), _col("avg_mw", "Avg (MW)", "float:3", "right"),
        _col("energy_mwh", "Energy (MWh)", "float:2", "right"), _col("pf", "PF", "float:3", "right"), _col("v_min", "V min (pu)", "float:4", "right"), _col("v_max", "V max (pu)", "float:4", "right"),
        _col("feeders", "Feeders", "int", "right"), _col("dts", "DTs", "int", "right"), _col("alerts", "Alerts", "int", "right"), _col("outages", "Outages", "int", "right")],
        rows, provenance=prov, totals={"energy_mwh": "sum", "feeders": "sum", "dts": "sum", "alerts": "sum", "outages": "sum"}))
    if len(disp):
        out.sections.append(ChartSection(f"Network demand ({freq} buckets)", "line", [calc.to_series("Demand (MW)", disp, 0.001)], "Time (UTC)", "MW", provenance=prov))
        out.sections.append(TableSection("Demand time series", [_col("ts", "Bucket start (UTC)"), _col("value", "Demand (MW)", "float:3", "right")], calc.ts_table_rows(disp, 0.001),
                                         provenance=ctx.prov("calculated", "derived from substation telemetry"), description=f"{freq} buckets; same points as the chart."))
    if len(st) and "kwh" in st:
        e = (st["kwh"] / 1000).sort_values(ascending=False)
        out.sections.append(ChartSection("Energy imported by substation (MWh)", "bar", [Series("MWh", [name.get(i, i) for i in e.index], [round(float(x), 2) for x in e.values])],
                                         "Substation", "MWh", provenance=ctx.prov("calculated", "integral of substation telemetry")))
    if len(al):
        sev = calc.counts_by(al, "severity", ["critical", "high", "medium", "low"])
        out.sections.append(TableSection("Alerts by severity", [_col("severity", "Severity"), _col("count", "Alerts", "int", "right")], [{"severity": k, "count": v} for k, v in sev.items()],
                                         provenance=ctx.prov("measured", "alerts table (rule engine + SCADA + analytics, labelled per alert)"), totals={"count": "sum"}))
        out.sections.append(ChartSection("Alerts by severity", "pie", [Series("alerts", list(sev), list(sev.values()))], provenance=ctx.prov("measured", "alerts table")))
    out.notes += [
        "Demand = Σ over substations of the mean kW inside each 15-minute bucket; buckets in which fewer than half of the substations reported are excluded.",
        "Energy = trapezoidal integral of active power between consecutive samples ≤ 2 h apart; data gaps are not extrapolated.",
        "The substation-to-DT energy gap mixes technical and commercial losses and metering differences; see the Power Loss report for the breakdown.",
    ]
    return out


# ================================================================================================ 2. SUBSTATION PERFORMANCE
@report("substation_performance", "Substation Performance Report", "Grid",
        "Per-substation demand, energy, voltage, power-factor, power-transformer loading, feeder status, alerts and outages.",
        scope_types=("network", "region", "zone", "circle", "division", "subdivision", "substation"), needs=("telemetry", "assets", "alerts", "outages"))
def substation_performance(ctx: Ctx) -> ReportOut:
    A = ctx.assets()
    subs = A[A.asset_type == "substation"]
    out = ReportOut()
    if subs.empty:
        out.empty = True
        out.notes.append("No substations found in the selected scope.")
        return out
    ss_tel = ctx.telemetry(subs.asset_id.tolist(), ["p_kw", "q_kvar", "s_kva", "v_pu", "freq_hz", "loading_pct"])
    st = calc.asset_stats(ss_tel)
    ptr, ptr_tel = _pull(ctx, ("power_transformer",), ["loading_pct", "s_kva", "temp_c"])
    pst = calc.asset_stats(ptr_tel)
    fdr, f_tel = _pull(ctx, ("feeder",), ["loading_pct", "s_kva", "i_avg_a"])
    fst = calc.asset_stats(f_tel)
    dts = A[A.asset_type == "distribution_transformer"]
    al = calc.alerts_df(ctx)
    ou = calc.outages_df(ctx)
    th = ctx.th["loading"]
    rows = []
    for _, s in subs.iterrows():
        r = st.loc[s.asset_id] if s.asset_id in st.index else None
        ps = ptr[ptr.substation_id == s.asset_id]
        pmax = [pst.loc[i, "load_peak"] for i in ps.asset_id if i in pst.index and "load_peak" in pst.columns]
        fs = fdr[fdr.substation_id == s.asset_id]
        fpeaks = [fst.loc[i, "load_peak"] for i in fs.asset_id if i in fst.index and "load_peak" in fst.columns]
        peak, avg = (None, None) if r is None else (r.get("p_peak"), r.get("p_avg"))
        rows.append({"substation_id": s.asset_id, "name": s["name"], "zone": ctx.zone_of(s.org_unit_id),
                     "peak_mw": fnum(None if peak is None else peak / 1000), "peak_ts": None if r is None else iso(r.get("p_peak_ts")), "avg_mw": fnum(None if avg is None else avg / 1000),
                     "load_factor": fnum(None if not peak else 100 * avg / peak, 1), "energy_mwh": fnum(None if r is None else r.get("kwh", float("nan")) / 1000, 2),
                     "pf": fnum(None if r is None else r.get("pf", float("nan")), 4), "v_min": fnum(None if r is None else r.get("v_min", float("nan")), 4),
                     "v_max": fnum(None if r is None else r.get("v_max", float("nan")), 4), "ptrs": len(ps), "ptr_mva": fnum(ps.rated_kva.sum() / 1000, 2) if len(ps) else None,
                     "ptr_peak_loading": fnum(max(pmax), 1) if pmax else None, "feeders": len(fs), "feeders_over": int(sum(1 for x in fpeaks if x > th["high_max"])),
                     "dts": int((dts.substation_id == s.asset_id).sum()), "alerts": int(_alert_counts(al, "substation_id").get(s.asset_id, 0)),
                     "critical": int(_crit_counts(al, "substation_id").get(s.asset_id, 0)), "outages": int((ou.substation_id == s.asset_id).sum()) if len(ou) else 0})
    prov = ctx.prov("measured", SRC_TEL)
    calc_prov = ctx.prov("calculated", "integrals / statistics of telemetry")
    out.kpis += [
        kpi("Substations reported", len(rows), "count", "assets in scope"), kpi("Substations with telemetry", int((st["n"] > 0).sum()) if len(st) else 0, "count", "≥1 sample in window"),
        kpi("Total energy imported", sum(r["energy_mwh"] or 0 for r in rows), "MWh", "Σ substation integrals", 2),
        kpi("Highest substation peak", max((r["peak_mw"] for r in rows if r["peak_mw"] is not None), default=None), "MW", "max of substation peak p_kw"),
        kpi("Highest PTR peak loading", max((r["ptr_peak_loading"] for r in rows if r["ptr_peak_loading"] is not None), default=None), "%", "max over power transformers"),
        kpi("Power transformers above 100 % at peak", int(sum(1 for i in pst.index if "load_peak" in pst.columns and pst.loc[i, "load_peak"] > th["high_max"])) if len(pst) else 0, "count", "peak loading > overload limit"),
        kpi("Feeders above 100 % at peak", sum(r["feeders_over"] for r in rows), "count", "peak loading > overload limit"),
        kpi("Alerts raised", len(al), "count", "alerts table"), kpi("Outages overlapping the window", len(ou), "count", "outages table"),
    ]
    out.sections.append(TableSection("Substation performance", [
        _col("substation_id", "Substation"), _col("name", "Name"), _col("zone", "Zone"), _col("peak_mw", "Peak (MW)", "float:3", "right"), _col("peak_ts", "Peak time (UTC)"),
        _col("avg_mw", "Avg (MW)", "float:3", "right"), _col("load_factor", "Load factor (%)", "float:1", "right"), _col("energy_mwh", "Energy (MWh)", "float:2", "right"),
        _col("pf", "PF", "float:3", "right"), _col("v_min", "V min (pu)", "float:4", "right"), _col("v_max", "V max (pu)", "float:4", "right"), _col("ptrs", "PTRs", "int", "right"),
        _col("ptr_mva", "PTR MVA", "float:2", "right"), _col("ptr_peak_loading", "PTR peak load (%)", "float:1", "right"), _col("feeders", "Feeders", "int", "right"),
        _col("feeders_over", "Feeders >100%", "int", "right"), _col("dts", "DTs", "int", "right"), _col("alerts", "Alerts", "int", "right"), _col("critical", "Critical", "int", "right"),
        _col("outages", "Outages", "int", "right")], rows, provenance=prov, totals={"energy_mwh": "sum", "ptrs": "sum", "feeders": "sum", "feeders_over": "sum", "dts": "sum", "alerts": "sum", "critical": "sum", "outages": "sum"}))
    if len(ptr):
        h80, h100 = _hours(ptr_tel, th["normal_max"]), _hours(ptr_tel, th["high_max"])
        prow = []
        for _, p in ptr.sort_values(["substation_id", "asset_id"]).iterrows():
            r = pst.loc[p.asset_id] if p.asset_id in pst.index else None
            prow.append({"asset_id": p.asset_id, "substation_id": p.substation_id, "rated_mva": fnum(p.rated_kva / 1000, 2) if pd.notna(p.rated_kva) else None,
                         "peak": fnum(None if r is None else r.get("load_peak", float("nan")), 1), "avg": fnum(None if r is None else r.get("load_avg", float("nan")), 1),
                         "h80": fnum(h80.get(p.asset_id), 2), "h100": fnum(h100.get(p.asset_id), 2), "temp_max": fnum(None if r is None else r.get("temp_max", float("nan")), 1)})
        out.sections.append(TableSection("Power transformers", [_col("asset_id", "PTR"), _col("substation_id", "Substation"), _col("rated_mva", "Rated (MVA)", "float:2", "right"),
                                                               _col("peak", "Peak loading (%)", "float:1", "right"), _col("avg", "Avg loading (%)", "float:1", "right"),
                                                               _col("h80", f"Hours >{th['normal_max']:g}%", "float:2", "right"), _col("h100", f"Hours >{th['high_max']:g}%", "float:2", "right"),
                                                               _col("temp_max", "Max oil temp (°C)", "float:1", "right")], prow, provenance=prov))
        top = sorted([r for r in prow if r["peak"] is not None], key=lambda r: -r["peak"])[:15]
        if top:
            out.sections.append(ChartSection("Power-transformer peak loading (top 15, %)", "hbar", [Series("peak loading %", [r["asset_id"] for r in top], [r["peak"] for r in top])],
                                             "", "%", provenance=prov))
    es = [(r["name"], r["energy_mwh"]) for r in rows if r["energy_mwh"] is not None]
    if es:
        es.sort(key=lambda t: -t[1])
        out.sections.append(ChartSection("Energy imported by substation (MWh)", "bar", [Series("MWh", [n for n, _ in es], [e for _, e in es])], "Substation", "MWh", provenance=calc_prov))
        top5 = [r["substation_id"] for r in sorted(rows, key=lambda r: -(r["energy_mwh"] or 0))[:5]]
        h = ss_tel[ss_tel.asset_id.isin(top5)]
        if not h.empty:
            freq = calc.display_freq(ctx.hours)
            ser = []
            for sid in top5:
                s_ = calc.bucket_total(h[h.asset_id == sid], "p_kw", 1, freq, min_cov=0)
                if len(s_):
                    ser.append(calc.to_series(sid, s_, 0.001))
            if ser:
                out.sections.append(ChartSection(f"Demand of the five largest substations ({freq} buckets, MW)", "line", ser, "Time (UTC)", "MW", provenance=calc_prov))
    out.notes += ["Peak, average and energy use the substation active-power telemetry (SCADA/RMS) of the window; PF is energy-weighted (kWh ÷ kVAh).",
                  "Loading hours are interval-weighted: each sample counts for the time until the next sample (≤ 2 h).",
                  f"Loading thresholds (configurable in Admin → Config): normal ≤ {th['normal_max']:g} %, warning ≤ {th['warning_max']:g} %, high ≤ {th['high_max']:g} %, overloaded above."]
    return out


# ================================================================================================ 3. FEEDER PERFORMANCE
@report("feeder_performance", "Feeder Performance Report", "Network",
        "Per-feeder demand, energy, loading, voltage quality, power factor, losses (feeder input vs DT output), alerts and outages.",
        options=[{"key": "top_n", "label": "Rows in ranking charts", "type": "number", "default": 15, "min": 5, "max": 50}], needs=("telemetry", "assets", "alerts", "outages"))
def feeder_performance(ctx: Ctx) -> ReportOut:
    A = ctx.assets()
    fdr, f_tel = _pull(ctx, ("feeder",), ["p_kw", "q_kvar", "s_kva", "pf", "v_pu", "loading_pct", "i_avg_a"])
    out = ReportOut()
    if fdr.empty:
        out.empty = True
        out.notes.append("No feeders found in the selected scope.")
        return out
    fst = calc.asset_stats(f_tel)
    dts = A[A.asset_type == "distribution_transformer"]
    dt_tel = ctx.telemetry(dts.asset_id.tolist(), ["p_kw"])
    dt_e = integrate_kwh(dt_tel) if not dt_tel.empty else pd.Series(dtype=float)
    dt_by_f = dts.set_index("asset_id")["feeder_id"]
    th = ctx.th
    h80, h100 = _hours(f_tel, th["loading"]["normal_max"]), _hours(f_tel, th["loading"]["high_max"])
    vq = pd.Series(dtype=float)
    if not f_tel.empty:
        live = f_tel[f_tel.v_pu > 0.2]
        cls = class_of_voltage(live["v_pu"], th)
        vq = hours_where(live, cls != "normal")
    al = calc.alerts_df(ctx)
    ou = calc.outages_df(ctx)
    ou_min = {}
    if len(ou):
        for _, o in ou.iterrows():
            s = max(o.started_at, pd.Timestamp(ctx.start))
            e = min(o.restored_at if pd.notna(o.restored_at) else pd.Timestamp(ctx.end), pd.Timestamp(ctx.end))
            ou_min[o.feeder_id or o.root_asset_id] = ou_min.get(o.feeder_id or o.root_asset_id, 0.0) + max(0.0, (e - s).total_seconds() / 60.0)
    rows = []
    for _, f in fdr.sort_values("asset_id").iterrows():
        r = fst.loc[f.asset_id] if f.asset_id in fst.index else None
        kin = None if r is None else r.get("kwh")
        kout = float(dt_e[[i for i in dt_e.index if dt_by_f.get(i) == f.asset_id]].sum()) if len(dt_e) else None
        has_out = kout is not None and kout > 0
        loss_kwh = (kin - kout) if (has_out and kin is not None and not pd.isna(kin)) else None
        rows.append({"feeder_id": f.asset_id, "name": f["name"], "substation_id": f.substation_id, "rated_a": fnum(f.rated_a, 0),
                     "peak_kw": fnum(None if r is None else r.get("p_peak"), 1), "avg_kw": fnum(None if r is None else r.get("p_avg"), 1), "energy_mwh": fnum(None if kin is None else kin / 1000, 3),
                     "load_peak": fnum(None if r is None else r.get("load_peak"), 1), "load_avg": fnum(None if r is None else r.get("load_avg"), 1),
                     "h80": fnum(h80.get(f.asset_id, 0.0), 2), "h100": fnum(h100.get(f.asset_id, 0.0), 2), "v_min": fnum(None if r is None else r.get("v_min"), 4),
                     "v_avg": fnum(None if r is None else r.get("v_avg"), 4), "v_hours": fnum(vq.get(f.asset_id, 0.0), 2), "pf": fnum(None if r is None else r.get("pf"), 4),
                     "dts": int((dt_by_f == f.asset_id).sum()), "dt_mwh": fnum(None if not has_out else kout / 1000, 3),
                     "loss_pct": fnum(None if loss_kwh is None else pct(loss_kwh, kin), 2), "alerts": int(_alert_counts(al, "feeder_id").get(f.asset_id, 0)),
                     "outages": int(((ou.feeder_id == f.asset_id) | (ou.root_asset_id == f.asset_id)).sum()) if len(ou) else 0, "outage_min": fnum(ou_min.get(f.asset_id, 0.0), 1)})
    lim = th["loading"]["high_max"]
    lw, lc = th["loss"]["feeder_warn_pct"], th["loss"]["feeder_critical_pct"]
    peaks = [r["load_peak"] for r in rows if r["load_peak"] is not None]
    e_in = sum(r["energy_mwh"] or 0 for r in rows)
    e_out = sum(r["dt_mwh"] or 0 for r in rows)
    out.kpis += [
        kpi("Feeders in scope", len(rows), "count", "assets"), kpi("Feeders with telemetry", len(fst), "count", "≥1 sample"),
        kpi("Total feeder input energy", e_in, "MWh", "Σ trapezoidal integral of feeder kW", 3),
        kpi("Feeders above 100 % at peak", sum(1 for x in peaks if x > lim), "count", f"peak loading > {lim:g} %"),
        kpi("Highest feeder peak loading", max(peaks) if peaks else None, "%", "max of loading samples"),
        kpi("Feeders with voltage outside the normal band", sum(1 for r in rows if (r["v_hours"] or 0) > 0), "count", "any interval outside normal band (energised samples only)"),
        kpi("Feeder loss warning / critical", f"{sum(1 for r in rows if lw <= (r['loss_pct'] or 0) < lc)} / {sum(1 for r in rows if (r['loss_pct'] or 0) >= lc)}", "count",
            f"warning: {lw:g} % ≤ loss < {lc:g} %; critical: loss ≥ {lc:g} % of input energy (configurable)"),
        kpi("Feeder-to-DT energy gap (feeders with DT data)", pct(sum((r["energy_mwh"] or 0) - (r["dt_mwh"] or 0) for r in rows if r["dt_mwh"]), sum(r["energy_mwh"] or 0 for r in rows if r["dt_mwh"])),
            "%", "(Σ feeder input − Σ DT delivered) ÷ Σ feeder input"),
        kpi("Alerts raised", len(al), "count", "alerts table"), kpi("Outage minutes (feeder level)", sum(r["outage_min"] or 0 for r in rows), "min", "outage durations clipped to the window", 1),
    ]
    prov = ctx.prov("measured", SRC_TEL)
    out.sections.append(TableSection("Feeder performance", [
        _col("feeder_id", "Feeder"), _col("name", "Name"), _col("substation_id", "Substation"), _col("rated_a", "Rated (A)", "int", "right"), _col("peak_kw", "Peak (kW)", "float:1", "right"),
        _col("avg_kw", "Avg (kW)", "float:1", "right"), _col("energy_mwh", "Energy (MWh)", "float:3", "right"), _col("load_peak", "Peak load (%)", "float:1", "right"),
        _col("load_avg", "Avg load (%)", "float:1", "right"), _col("h80", f"Hours >{th['loading']['normal_max']:g}%", "float:2", "right"), _col("h100", f"Hours >{lim:g}%", "float:2", "right"),
        _col("v_min", "V min (pu)", "float:4", "right"), _col("v_avg", "V avg (pu)", "float:4", "right"), _col("v_hours", "Hours off-band", "float:2", "right"), _col("pf", "PF", "float:4", "right"),
        _col("dts", "DTs", "int", "right"), _col("dt_mwh", "DT energy (MWh)", "float:3", "right"), _col("loss_pct", "Loss (%)", "float:2", "right"), _col("alerts", "Alerts", "int", "right"),
        _col("outages", "Outages", "int", "right"), _col("outage_min", "Outage (min)", "float:1", "right")], rows, provenance=prov,
        totals={"energy_mwh": "sum", "dts": "sum", "dt_mwh": "sum", "alerts": "sum", "outages": "sum", "outage_min": "sum"}))
    n = int(ctx.opt("top_n", 15))
    top = sorted([r for r in rows if r["load_peak"] is not None], key=lambda r: -r["load_peak"])[:n]
    if top:
        out.sections.append(ChartSection(f"Peak loading — top {len(top)} feeders (%)", "hbar", [Series("peak loading %", [r["feeder_id"] for r in top], [r["load_peak"] for r in top])], "", "%", provenance=prov))
    lt = sorted([r for r in rows if r["loss_pct"] is not None], key=lambda r: -r["loss_pct"])[:n]
    if lt:
        out.sections.append(ChartSection(f"Feeder-to-DT energy gap — top {len(lt)} feeders (%)", "hbar", [Series("gap %", [r["feeder_id"] for r in lt], [r["loss_pct"] for r in lt])], "", "%",
                                         provenance=ctx.prov("calculated", "feeder input vs Σ child DT energy")))
    out.notes += ["Feeder energy and DT energy are trapezoidal integrals of their active-power telemetry; Loss (%) = (feeder input − Σ DT delivered) ÷ feeder input and is blank when the feeder has no DT telemetry.",
                  "Hours >X % are interval-weighted exposure (time until the next sample, ≤ 2 h). Voltage off-band uses the configured normal band, energised samples only (V > 0.2 pu).",
                  "Outages are counted when the feeder (or its root asset) is the outage origin; minutes are clipped to the window."]
    return out


# ================================================================================================ 4. TRANSFORMER LOADING
@report("transformer_loading", "Transformer Loading Report", "Network",
        "Loading statistics, exposure hours above the configured limits, oil temperature and current state of power and distribution transformers.",
        options=[{"key": "kind", "label": "Transformers", "type": "select", "default": "all", "options": ["all", "power", "distribution"]},
                 {"key": "top_n", "label": "Rows in ranking charts", "type": "number", "default": 15, "min": 5, "max": 50}], needs=("telemetry", "assets"))
def transformer_loading(ctx: Ctx) -> ReportOut:
    kind = ctx.opt("kind", "all")
    types = {"all": ("power_transformer", "distribution_transformer"), "power": ("power_transformer",), "distribution": ("distribution_transformer",)}.get(kind)
    out = ReportOut()
    if types is None:
        out.empty = True
        out.notes.append(f"Unknown option kind={kind!r}")
        return out
    T, tel = _pull(ctx, types, ["p_kw", "s_kva", "loading_pct", "temp_c", "v_pu"])
    if T.empty:
        out.empty = True
        out.notes.append("No transformers found in the selected scope.")
        return out
    st = calc.asset_stats(tel)
    L = ctx.th["loading"]
    h80, h90, h100 = (_hours(tel, L[k]) for k in ("normal_max", "warning_max", "high_max"))
    lat = ctx.latest(T.asset_id.tolist())
    lat_load = {}
    if not lat.empty:
        lat = calc.ensure_loading(lat.copy(), T)
        lat_load = dict(zip(lat.asset_id, lat.loading_pct))
    rows = []
    for _, t in T.sort_values(["asset_type", "asset_id"]).iterrows():
        r = st.loc[t.asset_id] if t.asset_id in st.index else None
        peak = None if r is None else r.get("load_peak")
        rows.append({"asset_id": t.asset_id, "kind": "Power" if t.asset_type == "power_transformer" else "Distribution", "name": t["name"], "substation_id": t.substation_id,
                     "feeder_id": t.feeder_id, "rated_kva": fnum(t.rated_kva, 0), "peak": fnum(peak, 1), "peak_ts": None if r is None else iso(r.get("load_peak_ts")),
                     "avg": fnum(None if r is None else r.get("load_avg"), 1), "peak_class": loading_class(peak, ctx.th) if peak is not None and pd.notna(peak) else "n/a",
                     "h80": fnum(h80.get(t.asset_id, 0.0), 2), "h90": fnum(h90.get(t.asset_id, 0.0), 2), "h100": fnum(h100.get(t.asset_id, 0.0), 2),
                     "now": fnum(lat_load.get(t.asset_id), 1), "now_class": loading_class(lat_load.get(t.asset_id), ctx.th) if t.asset_id in lat_load else "n/a",
                     "temp_max": fnum(None if r is None else r.get("temp_max"), 1), "temp_avg": fnum(None if r is None else r.get("temp_avg"), 1)})
    have = [r for r in rows if r["peak"] is not None]
    over = [r for r in have if r["peak"] > L["high_max"]]
    spare = sum((t.rated_kva or 0) * (1 - (r["peak"] / 100.0)) for (_, t), r in zip(T.sort_values(["asset_type", "asset_id"]).iterrows(), rows) if r["peak"] is not None and pd.notna(t.rated_kva))
    out.kpis += [
        kpi("Transformers in scope", len(rows), "count", "assets"), kpi("Transformers with loading data", len(have), "count", "≥1 loading sample"),
        kpi(f"Overloaded at peak (> {L['high_max']:g} %)", len(over), "count", "peak loading above the overload limit"),
        kpi(f"High at peak ({L['warning_max']:g}–{L['high_max']:g} %)", sum(1 for r in have if L["warning_max"] < r["peak"] <= L["high_max"]), "count", "configurable limits"),
        kpi(f"Warning at peak ({L['normal_max']:g}–{L['warning_max']:g} %)", sum(1 for r in have if L["normal_max"] < r["peak"] <= L["warning_max"]), "count", "configurable limits"),
        kpi("Overloaded right now", sum(1 for r in rows if r["now"] is not None and r["now"] > L["high_max"]), "count", "latest telemetry"),
        kpi("Average of peak loadings", sum(r["peak"] for r in have) / len(have) if have else None, "%", "mean over transformers", 2),
        kpi("Total overload exposure", sum(r["h100"] or 0 for r in rows), "transformer-hours", f"Σ hours above {L['high_max']:g} %", 2),
        kpi("Spare capacity at peak", spare / 1000.0, "MVA", "Σ rated × (1 − peak loading)", 2), kpi("Highest oil temperature", max((r["temp_max"] for r in rows if r["temp_max"] is not None), default=None), "°C", "max of temp_c samples"),
    ]
    prov = ctx.prov("measured", SRC_TEL)
    out.sections.append(TableSection("Transformer loading", [
        _col("asset_id", "Transformer"), _col("kind", "Kind"), _col("name", "Name"), _col("substation_id", "Substation"), _col("feeder_id", "Feeder"), _col("rated_kva", "Rated (kVA)", "int", "right"),
        _col("peak", "Peak (%)", "float:1", "right"), _col("peak_ts", "Peak time (UTC)"), _col("avg", "Avg (%)", "float:1", "right"), _col("peak_class", "Peak class"),
        _col("h80", f"Hours >{L['normal_max']:g}%", "float:2", "right"), _col("h90", f"Hours >{L['warning_max']:g}%", "float:2", "right"), _col("h100", f"Hours >{L['high_max']:g}%", "float:2", "right"),
        _col("now", "Now (%)", "float:1", "right"), _col("now_class", "Now class"), _col("temp_max", "Max oil T (°C)", "float:1", "right"), _col("temp_avg", "Avg oil T (°C)", "float:1", "right")],
        rows, provenance=prov, totals={"h80": "sum", "h90": "sum", "h100": "sum"}))
    classes = ["normal", "warning", "high", "overloaded"]
    cc = {c: sum(1 for r in have if r["peak_class"] == c) for c in classes}
    out.sections.append(ChartSection("Transformers by peak-loading class", "bar", [Series("transformers", classes, [cc[c] for c in classes])], "Class", "count", provenance=prov))
    n = int(ctx.opt("top_n", 15))
    top = sorted(have, key=lambda r: -r["peak"])[:n]
    if top:
        out.sections.append(ChartSection(f"Peak loading — top {len(top)} transformers (%)", "hbar", [Series("peak loading %", [r["asset_id"] for r in top], [r["peak"] for r in top])], "", "%", provenance=prov))
        sel = [r["asset_id"] for r in top[:5]]
        h = tel[tel.asset_id.isin(sel)]
        freq = calc.display_freq(ctx.hours)
        ser = []
        for aid in sel:
            d = h[h.asset_id == aid].dropna(subset=["loading_pct"])
            if d.empty:
                continue
            s_ = d.set_index("ts")["loading_pct"].resample(freq).mean().dropna()
            if len(s_):
                ser.append(calc.to_series(aid, s_, 1.0, 2))
        if ser:
            out.sections.append(ChartSection(f"Loading of the five most loaded transformers ({freq} mean, %)", "line", ser, "Time (UTC)", "%", provenance=ctx.prov("measured", SRC_TEL)))
    out.notes += [f"Loading = reported loading_pct, else S ÷ rated kVA × 100. Classes use the configured limits: normal ≤ {L['normal_max']:g} %, warning ≤ {L['warning_max']:g} %, high ≤ {L['high_max']:g} %, overloaded above.",
                  "Exposure hours are interval-weighted (each sample counts for the time until the next sample, ≤ 2 h). 'Now' is the latest telemetry value, independent of the window.",
                  "Oil temperature is the measured top-oil temperature where the transformer reports it."]
    return out
