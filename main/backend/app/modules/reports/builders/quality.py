"""Reports 6-8: Voltage Violation, Power Loss, Outage."""
from __future__ import annotations

import numpy as np
import pandas as pd
from sqlalchemy import text

from app.engines.losses import transformer_loss_kwh
from app.engines.reports import ChartSection, Column, Series, TableSection
from app.modules.reports import calc
from app.modules.reports.base import Ctx, ReportOut, fnum, hours_where, integrate_kwh, interval_weights, iso, kpi, pct, report
from app.modules.telemetry import repository as repo

SRC_TEL = "SCADA/RMS telemetry (table telemetry)"
DE_ENERGISED_PU = 0.2


def _c(key, label, fmt=None, align=None, width=None):
    return Column(key, label, fmt, align, width)


# ================================================================================================ 6. VOLTAGE VIOLATION
@report("voltage_violation", "Voltage Violation Report", "Operations",
        "Time spent outside the configured voltage band per asset (under/over, warning/critical), worst readings, voltage alerts and when violations occur.",
        options=[{"key": "include_meters", "label": "Include smart meters", "type": "boolean", "default": False},
                 {"key": "top_n", "label": "Rows in ranking charts", "type": "number", "default": 15, "min": 5, "max": 50}],
        needs=("telemetry", "assets", "alerts"))
def voltage_violation(ctx: Ctx) -> ReportOut:
    types = ["substation", "feeder", "distribution_transformer"] + (["smart_meter"] if ctx.opt("include_meters", False) in (True, "true", "1", 1) else [])
    A = ctx.assets(*types)
    out = ReportOut()
    tel = ctx.telemetry(A.asset_id.tolist(), ["v_pu"])
    if A.empty or tel.empty:
        out.empty = True
        out.notes.append("No voltage telemetry found for the selected scope and window.")
    v = ctx.th["voltage"]
    nl, nh, wl, wh = v["normal_low"], v["normal_high"], v["warning_low"], v["warning_high"]
    en = tel["v_pu"] > DE_ENERGISED_PU
    masks = {"under_warn": en & (tel.v_pu < nl) & (tel.v_pu >= wl), "under_crit": en & (tel.v_pu < wl), "over_warn": en & (tel.v_pu > nh) & (tel.v_pu <= wh), "over_crit": en & (tel.v_pu > wh)}
    hrs = {k: hours_where(tel, m) for k, m in masks.items()} if not tel.empty else {k: pd.Series(dtype=float) for k in masks}
    dead = hours_where(tel, ~en) if not tel.empty else pd.Series(dtype=float)
    monitored = hours_where(tel, pd.Series(True, index=tel.index)) if not tel.empty else pd.Series(dtype=float)
    energised = tel[en]
    g = energised.groupby("asset_id")["v_pu"]
    vmin_i = g.idxmin() if len(energised) else pd.Series(dtype=float)
    vmax_i = g.idxmax() if len(energised) else pd.Series(dtype=float)
    lat = ctx.latest(A.asset_id.tolist())
    lat_v = dict(zip(lat.asset_id, lat.v_pu)) if len(lat) and "v_pu" in lat else {}
    rows, n_samples = [], tel.groupby("asset_id").size() if not tel.empty else pd.Series(dtype=int)
    for _, a in A.sort_values("asset_id").iterrows():
        aid = a.asset_id
        if aid not in n_samples.index:
            continue
        tot = sum(float(hrs[k].get(aid, 0.0)) for k in hrs)
        r = {"asset_id": aid, "asset_type": a.asset_type, "name": a["name"], "feeder_id": a.feeder_id, "substation_id": a.substation_id, "samples": int(n_samples[aid]),
             "v_min": fnum(energised.loc[vmin_i[aid], "v_pu"], 4) if aid in vmin_i.index else None, "v_min_ts": iso(energised.loc[vmin_i[aid], "ts"]) if aid in vmin_i.index else None,
             "v_max": fnum(energised.loc[vmax_i[aid], "v_pu"], 4) if aid in vmax_i.index else None, "v_max_ts": iso(energised.loc[vmax_i[aid], "ts"]) if aid in vmax_i.index else None,
             "under_warn": fnum(hrs["under_warn"].get(aid, 0.0), 2), "under_crit": fnum(hrs["under_crit"].get(aid, 0.0), 2), "over_warn": fnum(hrs["over_warn"].get(aid, 0.0), 2),
             "over_crit": fnum(hrs["over_crit"].get(aid, 0.0), 2), "total_h": fnum(tot, 2), "pct_time": fnum(pct(tot, float(monitored.get(aid, 0.0))), 2),
             "outage_h": fnum(dead.get(aid, 0.0), 2), "now": fnum(lat_v.get(aid), 4)}
        r["now_class"] = ("de-energised" if r["now"] is not None and r["now"] <= DE_ENERGISED_PU else
                          "normal" if r["now"] is not None and nl <= r["now"] <= nh else "off-band" if r["now"] is not None else "n/a")
        rows.append(r)
    viol = sorted([r for r in rows if (r["total_h"] or 0) > 0], key=lambda r: -(r["total_h"] or 0))
    al = calc.alerts_df(ctx, categories=["undervoltage", "overvoltage", "voltage_trend"])
    worst = min((r for r in rows if r["v_min"] is not None), key=lambda r: r["v_min"], default=None)
    worst_hi = max((r for r in rows if r["v_max"] is not None), key=lambda r: r["v_max"], default=None)
    out.kpis += [
        kpi("Assets monitored (with voltage samples)", len(rows), "count", "assets of the selected types with ≥1 sample"),
        kpi("Assets with at least one violation", len(viol), "count", "any interval outside the normal band (energised samples)"),
        kpi("Assets with critical violations", sum(1 for r in viol if (r["under_crit"] or 0) + (r["over_crit"] or 0) > 0), "count", f"outside {wl:g}–{wh:g} pu"),
        kpi("Undervoltage assets", sum(1 for r in viol if (r["under_warn"] or 0) + (r["under_crit"] or 0) > 0), "count", f"below {nl:g} pu"),
        kpi("Overvoltage assets", sum(1 for r in viol if (r["over_warn"] or 0) + (r["over_crit"] or 0) > 0), "count", f"above {nh:g} pu"),
        kpi("Total violation exposure", sum(r["total_h"] or 0 for r in viol), "asset-hours", "Σ interval-weighted hours outside the normal band", 2),
        kpi("Lowest voltage", None if worst is None else worst["v_min"], "pu", None if worst is None else f"{worst['asset_id']} at {worst['v_min_ts']} UTC", 4),
        kpi("Highest voltage", None if worst_hi is None else worst_hi["v_max"], "pu", None if worst_hi is None else f"{worst_hi['asset_id']} at {worst_hi['v_max_ts']} UTC", 4),
        kpi("Voltage alerts raised", len(al), "count", "alerts table: undervoltage, overvoltage, voltage trend"),
        kpi("De-energised exposure (excluded)", sum(r["outage_h"] or 0 for r in rows), "asset-hours", f"samples ≤ {DE_ENERGISED_PU:g} pu are outages, not violations", 2),
    ]
    prov = ctx.prov("measured", SRC_TEL)
    cols = [_c("asset_id", "Asset"), _c("asset_type", "Type"), _c("name", "Name"), _c("feeder_id", "Feeder"), _c("substation_id", "Substation"), _c("samples", "Samples", "int", "right"),
            _c("v_min", "V min (pu)", "float:4", "right"), _c("v_min_ts", "V min time (UTC)"), _c("v_max", "V max (pu)", "float:4", "right"), _c("v_max_ts", "V max time (UTC)"),
            _c("under_warn", "Under warn (h)", "float:2", "right"), _c("under_crit", "Under crit (h)", "float:2", "right"), _c("over_warn", "Over warn (h)", "float:2", "right"),
            _c("over_crit", "Over crit (h)", "float:2", "right"), _c("total_h", "Off-band (h)", "float:2", "right"), _c("pct_time", "Off-band (% of time)", "float:2", "right"),
            _c("outage_h", "De-energised (h)", "float:2", "right"), _c("now", "Now (pu)", "float:4", "right"), _c("now_class", "Now")]
    out.sections.append(TableSection("Assets with voltage violations", cols, viol, provenance=prov,
                                     totals={"under_warn": "sum", "under_crit": "sum", "over_warn": "sum", "over_crit": "sum", "total_h": "sum"},
                                     description="Only assets with at least one violation interval; sorted by total off-band hours."))
    by_type: dict[str, float] = {}
    for r in viol:
        by_type[r["asset_type"]] = by_type.get(r["asset_type"], 0.0) + (r["total_h"] or 0)
    if by_type:
        out.sections.append(ChartSection("Violation exposure by asset type (hours)", "bar", [Series("hours", list(by_type), [round(x, 2) for x in by_type.values()])], "Asset type", "hours", provenance=prov))
    n = int(ctx.opt("top_n", 15))
    if viol:
        top = viol[:n]
        out.sections.append(ChartSection(f"Top {len(top)} assets by off-band hours", "hbar", [Series("hours", [r["asset_id"] for r in top], [r["total_h"] for r in top])], "", "hours", provenance=prov))
    bad = tel[en & ((tel.v_pu < nl) | (tel.v_pu > nh))]
    if not bad.empty:
        hod = (bad["ts"] + pd.Timedelta(hours=5, minutes=30)).dt.hour.value_counts().sort_index()
        out.sections.append(TableSection("Violation samples by hour of day (IST)", [_c("hour", "Hour (IST)", "int", "right"), _c("samples", "Off-band samples", "int", "right")],
                                         [{"hour": int(h), "samples": int(c)} for h, c in hod.items()], provenance=ctx.prov("calculated", "count of off-band telemetry samples"), totals={"samples": "sum"}))
        out.sections.append(ChartSection("When violations occur (off-band samples per hour of day, IST)", "bar", [Series("samples", [str(int(h)) for h in hod.index], [int(c) for c in hod.values])],
                                         "Hour (IST)", "samples", provenance=ctx.prov("calculated", "count of off-band telemetry samples")))
    if len(al):
        out.sections.append(TableSection("Voltage alerts in the window", [_c("raised", "Raised (UTC)"), _c("asset_id", "Asset"), _c("category", "Category"), _c("severity", "Severity"), _c("value", "Value", "float:3", "right"),
                                                                           _c("threshold", "Threshold", "float:3", "right"), _c("state", "State"), _c("source", "Source"), _c("data_class", "Data class")],
                                         [{"raised": iso(r.raised_at), "asset_id": r.asset_id, "category": r.category, "severity": r.severity, "value": fnum(r.value, 3), "threshold": fnum(r.threshold, 3),
                                           "state": r.state, "source": r.source, "data_class": r.data_class} for r in al.itertuples()],
                                         provenance=ctx.prov("measured", "alerts table (each alert carries its own data_class)")))
    out.notes += [f"Voltage band (configurable): normal {nl:g}–{nh:g} pu; warning outside it; critical below {wl:g} or above {wh:g} pu. Samples at or below {DE_ENERGISED_PU:g} pu are treated as de-energised and excluded.",
                  "Exposure hours are interval-weighted: each sample counts for the time until the next sample of the same asset (≤ 2 h)."]
    return out


# ================================================================================================ 7. POWER LOSS
@report("power_loss", "Power Loss Report", "Operations",
        "Stage-by-stage energy balance (substation → feeder → DT → consumer meters), feeder loss ranking against the configured limits, indicative transformer losses and billing-based commercial loss.",
        options=[{"key": "top_n", "label": "Rows in ranking tables/charts", "type": "number", "default": 15, "min": 5, "max": 50}], needs=("telemetry", "assets", "billing"))
def power_loss(ctx: Ctx) -> ReportOut:
    A = ctx.assets()
    subs, fdr, dts, mtr = (A[A.asset_type == t] for t in ("substation", "feeder", "distribution_transformer", "smart_meter"))
    out = ReportOut()

    def energy(ids):
        t = ctx.telemetry(ids, ["p_kw"])
        return (integrate_kwh(t) if not t.empty else pd.Series(dtype=float)), t

    e_ss, _ = energy(subs.asset_id.tolist())
    e_f, _ = energy(fdr.asset_id.tolist())
    e_dt, _ = energy(dts.asset_id.tolist())
    e_m, _ = energy(mtr.asset_id.tolist())
    if e_f.empty and e_dt.empty:
        out.empty = True
        out.notes.append("No feeder or distribution-transformer energy telemetry in this window — loss analysis needs at least two metering levels.")
    sum_ss, sum_f, sum_dt, sum_m = (float(x.sum()) if len(x) else 0.0 for x in (e_ss, e_f, e_dt, e_m))
    L = ctx.th["loss"]
    warn, crit = L["feeder_warn_pct"], L["feeder_critical_pct"]

    # ---- per feeder: feeder input vs Σ child DT delivered
    dt_f = dts.set_index("asset_id")["feeder_id"].to_dict()
    dts_of_feeder: dict = {}
    for i in e_dt.index:  # parent maps built once: O(n) instead of O(feeders × DTs) pandas lookups
        dts_of_feeder.setdefault(dt_f.get(i), []).append(i)
    frows, f_pairs = [], []
    for _, f in fdr.sort_values("asset_id").iterrows():
        kin = float(e_f.get(f.asset_id, np.nan))
        kids = dts_of_feeder.get(f.asset_id, [])
        kout = float(e_dt[kids].sum()) if kids else np.nan
        if kids and not np.isnan(kin):
            f_pairs.append((kin, kout))
        gap = kin - kout if (kids and not np.isnan(kin)) else np.nan
        gp = pct(gap, kin) if not np.isnan(gap) and kin > 0 else None
        frows.append({"feeder_id": f.asset_id, "name": f["name"], "substation_id": f.substation_id, "input_mwh": fnum(kin / 1000 if not np.isnan(kin) else None, 3),
                      "dt_mwh": fnum(kout / 1000 if kids else None, 3), "loss_mwh": fnum(gap / 1000 if not np.isnan(gap) else None, 3), "loss_pct": fnum(gp, 2), "dts": len(kids),
                      "severity": None if gp is None else ("critical" if gp >= crit else "warning" if gp >= warn else "normal" if gp >= 0 else "check data (negative)")})
    with_gap = [r for r in frows if r["loss_pct"] is not None]
    # ---- per DT: DT input vs Σ meters below it (LT losses + commercial)
    m_dt = mtr.set_index("asset_id")["parent_asset_id"].to_dict()
    meters_of_dt: dict = {}
    for i in e_m.index:
        meters_of_dt.setdefault(m_dt.get(i), []).append(i)
    drows, d_pairs = [], []
    for _, d in dts.iterrows():
        kin = float(e_dt.get(d.asset_id, np.nan))
        kids = meters_of_dt.get(d.asset_id, [])
        if not kids or np.isnan(kin):
            continue
        kout = float(e_m[kids].sum())
        gap = kin - kout
        d_pairs.append((kin, kout))
        drows.append({"dt_id": d.asset_id, "feeder_id": d.feeder_id, "input_kwh": fnum(kin, 1), "meters_kwh": fnum(kout, 1), "meters": len(kids), "gap_kwh": fnum(gap, 1), "gap_pct": fnum(pct(gap, kin), 2)})
    # ---- stage totals
    st_ss_f = (sum_ss - sum_f) if sum_ss and sum_f else None
    st_f_dt = None
    if f_pairs:  # exact (unrounded) stage totals: (input, input − delivered)
        in_ = sum(a for a, _ in f_pairs)
        st_f_dt = (in_, in_ - sum(b for _, b in f_pairs))
    st_dt_m = (sum(a for a, _ in d_pairs), sum(a - b for a, b in d_pairs)) if d_pairs else None

    # ---- indicative technical transformer losses (engine, typical nameplate losses)
    tech_dt = None
    if not dts.empty:
        s_tel = ctx.telemetry(dts.asset_id.tolist(), ["s_kva"])
        if not s_tel.empty:
            tot = 0.0
            rated = dts.set_index("asset_id")["rated_kva"]
            for aid, g in s_tel.groupby("asset_id"):
                rk = rated.get(aid)
                if rk and rk > 0 and len(g) > 1:
                    step = float(np.median(np.diff(g["ts"].values.astype("datetime64[s]").astype(np.int64)))) / 3600.0
                    tot += transformer_loss_kwh(g["s_kva"].dropna().values, float(rk), step_hours=step)["total_kwh"]
            tech_dt = tot
    # ---- billing (commercial) — latest billing month that is not after the window end
    bill, bill_month = None, None
    try:
        months = ctx.db.execute(text("SELECT max(month) FROM billing_records WHERE month <= :m"), {"m": f"{ctx.end:%Y-%m}"}).scalar()
        if months:
            ids = fdr.asset_id.tolist()
            q = ("SELECT feeder_id, sum(metered_kwh) AS metered, sum(billed_kwh) AS billed, count(*) AS n FROM billing_records WHERE month=:m AND feeder_id = ANY(:f) GROUP BY feeder_id")
            bill = pd.read_sql_query(text(q), ctx.db.connection(), params={"m": months, "f": ids})
            bill_month = months
    except Exception:  # table absent in a stripped-down deployment
        ctx.db.rollback()
        bill = None
    brows = []
    if bill is not None and len(bill):
        for r in bill.itertuples():
            brows.append({"feeder_id": r.feeder_id, "month": bill_month, "consumers": int(r.n), "metered_kwh": fnum(r.metered, 1), "billed_kwh": fnum(r.billed, 1),
                          "gap_kwh": fnum((r.metered or 0) - (r.billed or 0), 1), "gap_pct": fnum(pct((r.metered or 0) - (r.billed or 0), r.metered or 0), 2)})
    out.kpis += [
        kpi("Energy imported at substations", sum_ss / 1000, "MWh", "integral of substation active power", 3), kpi("Energy at feeder heads", sum_f / 1000, "MWh", "Σ feeder integrals", 3),
        kpi("Energy at distribution transformers", sum_dt / 1000, "MWh", "Σ DT integrals", 3), kpi("Energy at consumer meters", sum_m / 1000, "MWh", "Σ smart-meter integrals (hourly samples)", 3),
        kpi("Substation → feeder gap", None if st_ss_f is None else pct(st_ss_f, sum_ss), "%", "(Σ substation − Σ feeder) ÷ Σ substation; station + bus losses and DER injection"),
        kpi("Feeder → DT gap (feeders with DT data)", None if not st_f_dt else pct(st_f_dt[1], st_f_dt[0]), "%", "HV line losses (technical) ÷ feeder input"),
        kpi("DT → meter gap (DTs with meter data)", None if not st_dt_m else pct(st_dt_m[1], st_dt_m[0]), "%", "LT network + DT losses + unmetered/commercial loss ÷ DT input"),
        kpi("End-to-end gap (feeder head → meters)", pct(sum_f - sum_m, sum_f) if sum_f > 0 and sum_m > 0 and len(e_m) else None, "%", "(Σ feeder − Σ meters) ÷ Σ feeder"),
        kpi(f"Feeders at warning (≥ {warn:g} %)", sum(1 for r in with_gap if r["loss_pct"] >= warn and r["loss_pct"] < crit), "count", "configurable in Admin → Config"),
        kpi(f"Feeders at critical (≥ {crit:g} %)", sum(1 for r in with_gap if r["loss_pct"] >= crit), "count", "configurable in Admin → Config"),
        kpi("Indicative DT technical loss (iron + copper)", None if tech_dt is None else tech_dt / 1000, "MWh", "engine: nameplate-typical losses × measured loading; indicative only", 3),
    ]
    prov = ctx.prov("calculated", "integrals of measured active power at successive metering levels")
    out.sections.append(TableSection("Feeder losses (feeder input vs DT delivered)", [
        _c("feeder_id", "Feeder"), _c("name", "Name"), _c("substation_id", "Substation"), _c("dts", "DTs", "int", "right"), _c("input_mwh", "Input (MWh)", "float:3", "right"),
        _c("dt_mwh", "DT delivered (MWh)", "float:3", "right"), _c("loss_mwh", "Loss (MWh)", "float:3", "right"), _c("loss_pct", "Loss (%)", "float:2", "right"), _c("severity", "Severity")],
        sorted(frows, key=lambda r: -(r["loss_pct"] if r["loss_pct"] is not None else -1e9)), provenance=prov, totals={"dts": "sum", "input_mwh": "sum", "dt_mwh": "sum", "loss_mwh": "sum"}))
    n = int(ctx.opt("top_n", 15))
    top = sorted(with_gap, key=lambda r: -r["loss_pct"])[:n]
    if top:
        out.sections.append(ChartSection(f"Loss hotspots — top {len(top)} feeders (%)", "hbar", [Series("loss %", [r["feeder_id"] for r in top], [r["loss_pct"] for r in top])], "", "%", provenance=prov))
    if drows:
        dtop = sorted(drows, key=lambda r: -(r["gap_pct"] if r["gap_pct"] is not None else -1e9))[:n]
        out.sections.append(TableSection(f"Distribution-transformer hotspots (top {len(dtop)} by DT → meter gap)", [_c("dt_id", "DT"), _c("feeder_id", "Feeder"), _c("meters", "Meters", "int", "right"),
                                                                                                                  _c("input_kwh", "DT input (kWh)", "float:1", "right"), _c("meters_kwh", "Meters (kWh)", "float:1", "right"),
                                                                                                                  _c("gap_kwh", "Gap (kWh)", "float:1", "right"), _c("gap_pct", "Gap (%)", "float:2", "right")], dtop, provenance=prov))
    if brows:
        out.sections.append(TableSection(f"Billing vs metered energy by feeder (billing month {bill_month})", [_c("feeder_id", "Feeder"), _c("month", "Month"), _c("consumers", "Consumers", "int", "right"),
                                                                                                          _c("metered_kwh", "Metered (kWh)", "float:1", "right"), _c("billed_kwh", "Billed (kWh)", "float:1", "right"),
                                                                                                          _c("gap_kwh", "Metered − billed (kWh)", "float:1", "right"), _c("gap_pct", "Commercial gap (%)", "float:2", "right")],
                                         brows, provenance=ctx.prov("measured", "Billing/CIS + AMI (table billing_records), monthly"), totals={"consumers": "sum", "metered_kwh": "sum", "billed_kwh": "sum", "gap_kwh": "sum"}))
    # ---- Sankey of the balance (negative gaps are data-quality problems and are not drawn)
    nodes, links = [("imp", "Imported at substations")], []
    if sum_ss and sum_f:
        nodes += [("fdr", "Feeder heads"), ("g1", "Station / bus gap")]
        links += [{"source": "imp", "target": "fdr", "value": round(min(sum_f, sum_ss) / 1000, 3)}]
        if st_ss_f and st_ss_f > 0:
            links.append({"source": "imp", "target": "g1", "value": round(st_ss_f / 1000, 3)})
    if st_f_dt and st_f_dt[1] >= 0 and sum_f:
        nodes += [("dt", "Distribution transformers"), ("g2", "Feeder (HV) gap")]
        links += [{"source": "fdr", "target": "dt", "value": round((st_f_dt[0] - st_f_dt[1]) / 1000, 3)}, {"source": "fdr", "target": "g2", "value": round(st_f_dt[1] / 1000, 3)}]
    if st_dt_m and st_dt_m[1] >= 0 and st_f_dt:
        nodes += [("m", "Consumer meters"), ("g3", "LT / unmetered gap")]
        links += [{"source": "dt", "target": "m", "value": round((st_dt_m[0] - st_dt_m[1]) / 1000, 3)}, {"source": "dt", "target": "g3", "value": round(st_dt_m[1] / 1000, 3)}]
    links = [lk for lk in links if lk["value"] > 0]
    if len(links) >= 2:
        used = {lk["source"] for lk in links} | {lk["target"] for lk in links}
        out.sections.append(ChartSection("Energy balance (MWh)", "sankey", [], provenance=prov, sankey={"nodes": [{"id": i, "label": lbl} for i, lbl in nodes if i in used], "links": links},
                                         description="Flows between metering levels; negative gaps (downstream > upstream) are metering/data issues and are omitted."))
    neg = [r for r in with_gap if r["loss_pct"] < 0]
    if neg:
        out.notes.append(f"{len(neg)} feeder(s) show DT energy above feeder input (negative gap) — a metering, timing or topology data issue, not a gain; marked 'check data'.")
    out.notes += ["Gaps are differences between integrals of measured active power at consecutive metering levels. HV line loss is mostly technical; the DT → meter gap mixes LT technical losses, DT losses and commercial loss, "
                  "which cannot be separated without LT network parameters — the engine's indicative DT iron+copper estimate and the billing comparison are given as context.",
                  f"Severity limits (configurable): warning ≥ {warn:g} %, critical ≥ {crit:g} % of feeder input. Billing data is monthly and independent of the window; the latest month ≤ window end is used."]
    return out


# ================================================================================================ 8. OUTAGE
@report("outage", "Outage Report", "Operations",
        "Outage register, customer-interruption indices (SAIFI, SAIDI, CAIDI, ASAI, MTTR), worst feeders, fault causes and daily profile.",
        options=[{"key": "min_duration_min", "label": "Ignore outages shorter than (min)", "type": "number", "default": 0, "min": 0, "max": 1440},
                 {"key": "top_n", "label": "Rows in ranking tables/charts", "type": "number", "default": 10, "min": 5, "max": 50}], needs=("outages", "consumers"))
def outage(ctx: Ctx) -> ReportOut:
    out = ReportOut()
    ids = ctx.ids()
    ou = calc.outages_df(ctx)
    anchor = repo.time_anchor(ctx.db)
    end_of_time = min(ctx.end, anchor)
    s0 = pd.Timestamp(ctx.start)
    e0 = pd.Timestamp(ctx.end)
    min_d = float(ctx.opt("min_duration_min", 0) or 0)
    rows = pd.DataFrame()
    if ids:
        q = ("SELECT o.id AS outage_id, o.feeder_id, o.root_asset_id, o.started_at, r.consumers, r.restored_at FROM outages o JOIN outage_affected r ON r.outage_id = o.id "
             "WHERE r.consumers > 0 AND o.started_at < :e AND (r.restored_at IS NULL OR r.restored_at > :s) AND o.root_asset_id = ANY(:ids)")
        rows = pd.read_sql_query(text(q), ctx.db.connection(), params={"s": ctx.start, "e": ctx.end, "ids": ids})
    if len(rows):
        for c in ("started_at", "restored_at"):
            rows[c] = pd.to_datetime(rows[c], utc=True)
        st_ = rows["started_at"].clip(lower=s0)
        en_ = rows["restored_at"].fillna(pd.Timestamp(end_of_time)).clip(upper=e0)
        rows["minutes"] = (en_ - st_).dt.total_seconds() / 60.0
        rows = rows[rows.minutes > 0]
        if min_d:
            rows = rows[rows.minutes >= min_d]
        rows["cml"] = rows.consumers * rows.minutes
        rows["feeder_key"] = rows.feeder_id.fillna(rows.root_asset_id)
    # consumer base N = active consumers in scope (all active consumers when nothing restricts the scope — same definition as the alerts module)
    if ctx.unrestricted:
        n_base = ctx.db.execute(text("SELECT count(*) FROM consumers WHERE status='active'")).scalar() or 0
    else:
        fids = ctx.ids("feeder")
        n_base = ctx.db.execute(text("SELECT count(*) FROM consumers WHERE status='active' AND feeder_id = ANY(:f)"), {"f": fids}).scalar() if fids else 0
    ci = float(rows.consumers.sum()) if len(rows) else 0.0
    cml = float(rows.cml.sum()) if len(rows) else 0.0
    period_min = ctx.hours * 60.0
    mttr = None
    if len(ou):
        rest = ou[(ou.state == "restored") & ou.restored_at.notna() & (ou.restored_at >= s0) & (ou.restored_at <= e0) & (ou.duration_min > 0)]
        mttr = float(rest.duration_min.mean()) if len(rest) else None
    n_out = int(rows.outage_id.nunique()) if len(rows) else 0
    if ou.empty:
        out.empty = True
        out.notes.append("No outages overlap the selected window and scope.")
    longest = None
    if len(ou):
        dur = [(min(r.restored_at if pd.notna(r.restored_at) else pd.Timestamp(end_of_time), e0) - max(r.started_at, s0)).total_seconds() / 60.0 for r in ou.itertuples()]
        longest = max(dur) if dur else None
    out.kpis += [
        kpi("Outages overlapping the window", len(ou), "count", "outages whose root asset is in scope"),
        kpi("Outages with interrupted customers", n_out, "count", f"after the {min_d:g}-min duration filter" if min_d else "customers_affected > 0"),
        kpi("Active (unrestored) outages", int((ou.state != "restored").sum()) if len(ou) else 0, "count", "state ≠ restored"),
        kpi("Customers served (base N)", int(n_base), "count", "active consumers in scope"), kpi("Customer interruptions (CI)", int(ci), "count", "Σ consumers affected"),
        kpi("Customer minutes lost (CML)", cml, "min", "Σ consumers × minutes, clipped to the window", 1),
        kpi("SAIFI", ci / n_base if n_base else None, "interruptions / customer", "CI ÷ N", 4), kpi("SAIDI", cml / n_base if n_base else None, "min / customer", "CML ÷ N", 3),
        kpi("CAIDI", cml / ci if ci else None, "min / interruption", "CML ÷ CI", 3), kpi("ASAI", (1 - cml / (n_base * period_min)) * 100 if n_base and period_min else None, "%", "1 − CML ÷ (N × window minutes)", 5),
        kpi("MTTR", mttr, "min", "mean duration of outages restored inside the window", 2), kpi("Longest outage in window", longest, "min", "clipped to the window", 1),
        kpi("Lost load (last measured, Σ)", float(ou.lost_load_kw.sum()) if len(ou) and ou.lost_load_kw.notna().any() else None, "kW", "outages.lost_load_kw"),
    ]
    prov = ctx.prov("measured", "outages + outage_affected tables (telemetry/SCADA/OMS detected)")
    reg = []
    for r in ou.sort_values("started_at").itertuples():
        s_, e_ = max(r.started_at, s0), min(r.restored_at if pd.notna(r.restored_at) else pd.Timestamp(end_of_time), e0)
        reg.append({"id": int(r.id), "kind": r.kind, "root": r.root_asset_id, "feeder_id": r.feeder_id, "substation_id": r.substation_id, "fault_type": r.fault_type, "started": iso(r.started_at),
                    "restored": iso(r.restored_at), "minutes": fnum((e_ - s_).total_seconds() / 60.0, 1), "customers": int(r.customers_affected or 0), "dts": int(r.dt_count or 0),
                    "state": r.state, "method": r.restoration_method, "cause": r.cause})
    out.sections.append(TableSection("Outage register", [_c("id", "ID", "int", "right"), _c("kind", "Kind"), _c("root", "Origin asset"), _c("feeder_id", "Feeder"), _c("substation_id", "Substation"),
                                                         _c("fault_type", "Fault type"), _c("started", "Started (UTC)"), _c("restored", "Restored (UTC)"), _c("minutes", "Duration in window (min)", "float:1", "right"),
                                                         _c("customers", "Customers", "int", "right"), _c("dts", "DTs", "int", "right"), _c("state", "State"), _c("method", "Restoration"), _c("cause", "Cause")],
                                     reg, provenance=prov, totals={"customers": "sum", "dts": "sum"}))
    n = int(ctx.opt("top_n", 10))
    if len(rows):
        wf = rows.groupby("feeder_key").agg(outages=("outage_id", "nunique"), ci=("consumers", "sum"), cml=("cml", "sum")).sort_values("cml", ascending=False).head(n)
        names = ctx.name_of()
        out.sections.append(TableSection(f"Worst feeders (top {len(wf)} by customer-minutes lost)", [_c("feeder_id", "Feeder"), _c("name", "Name"), _c("outages", "Outages", "int", "right"),
                                                                                                      _c("ci", "Customers interrupted", "int", "right"), _c("cml", "Customer minutes", "float:1", "right"),
                                                                                                      _c("saidi", "SAIDI contribution (min)", "float:3", "right")],
                                         [{"feeder_id": i, "name": names.get(i), "outages": int(r.outages), "ci": int(r.ci), "cml": fnum(r.cml, 1), "saidi": fnum(r.cml / n_base, 3) if n_base else None} for i, r in wf.iterrows()],
                                         provenance=ctx.prov("calculated", "IEEE-1366 style from outage_affected"), totals={"outages": "sum", "ci": "sum", "cml": "sum"}))
        out.sections.append(ChartSection(f"Customer minutes lost — top {len(wf)} feeders", "hbar", [Series("customer-minutes", list(wf.index), [round(float(x), 1) for x in wf.cml])], "", "customer-min", provenance=prov))
        day = rows.assign(day=rows.started_at.dt.strftime("%Y-%m-%d")).groupby("day").agg(outages=("outage_id", "nunique"), ci=("consumers", "sum"), cml=("cml", "sum"))
        out.sections.append(TableSection("Daily profile (by outage start day)", [_c("day", "Day (UTC)"), _c("outages", "Outages", "int", "right"), _c("ci", "Customers interrupted", "int", "right"),
                                                                                  _c("cml", "Customer minutes", "float:1", "right")],
                                         [{"day": d, "outages": int(r.outages), "ci": int(r.ci), "cml": fnum(r.cml, 1)} for d, r in day.iterrows()], provenance=ctx.prov("calculated", "outage_affected"), totals={"outages": "sum", "ci": "sum", "cml": "sum"}))
        out.sections.append(ChartSection("Customers interrupted per day", "bar", [Series("customers", list(day.index), [int(x) for x in day.ci])], "Day (UTC)", "customers", provenance=prov))
    if len(ou):
        ft = ou.fault_type.fillna("unknown").value_counts()
        out.sections.append(TableSection("Outages by fault type", [_c("fault_type", "Fault type"), _c("count", "Outages", "int", "right")], [{"fault_type": k, "count": int(v)} for k, v in ft.items()], provenance=prov, totals={"count": "sum"}))
        out.sections.append(ChartSection("Outages by fault type", "pie", [Series("outages", list(ft.index), [int(v) for v in ft.values])], provenance=prov))
    out.notes += ["Indices follow the IEEE-1366 style used by the Outages module: SAIFI = ΣCI/N, SAIDI = ΣCML/N, CAIDI = SAIDI/SAIFI; durations are clipped to the window and unrestored outages run to the latest telemetry time.",
                  "N = active consumers in the selected scope. Outages are included when their origin asset lies in the scope."]
    return out
