"""Suspected theft / metering-error screens (RFP network analysis items 8-11) built on the loss bundle.

Four transparent, rule-based screens (all `ai_inferred`: they point at places to inspect, they do not prove theft):
  1. billing shortfall  - consumers whose billed/metered energy ratio is below `analytics.theft.billing_ratio_min`
  2. DT unexplained loss - DT energy minus its meters' energy exceeds the nameplate-based technical estimate by more than
                           `analytics.theft.dt_unexplained_pp` points (LT theft / unmetered load / metering error); a large NEGATIVE
                           excess (meters register more than the DT supplied) is a data-quality flag (CT/PT, phasing, time sync)
  3. low consumption     - meter energy below `analytics.theft.low_utilisation_pct` of connected load over the window, or a low outlier
                           (robust z <= -`analytics.theft.peer_z`) against same-category meters on the same feeder
  4. flat / dead meter   - non-zero energy with an almost constant hourly profile (stuck/estimated readings) or many zero hours
"""
from __future__ import annotations

import math
from typing import Any, Optional

import numpy as np
import pandas as pd

from app.core import settings_service as ss
from app.modules.analytics.losses import LossBundle

DATA_CLASS = "ai_inferred"
MAD_SCALE = 1.4826


def _f(v: Any, nd: int = 2) -> Optional[float]:
    return None if v is None or (isinstance(v, float) and (math.isnan(v) or math.isinf(v))) else round(float(v), nd)


def theft_screens(b: LossBundle, limit: int = 100) -> dict:
    g = ss.get_setting
    ratio_min = float(g("analytics.theft.billing_ratio_min", 0.90))
    low_util = float(g("analytics.theft.low_utilisation_pct", 5)) / 100.0
    dt_pp = float(g("analytics.theft.dt_unexplained_pp", 3))
    peer_z = float(g("analytics.theft.peer_z", 3.5))
    hours = b.window.hours
    mt = b.meter_table if b.meter_table is not None else pd.DataFrame()

    # 1 ---- billing shortfall vs AMI
    shortfall = []
    if not mt.empty:
        d = mt.dropna(subset=["ratio", "kwh"]).copy()
        d["unbilled_kwh"] = d["kwh"] * (1.0 - d["ratio"])
        for r in d[d["ratio"] < ratio_min].sort_values("unbilled_kwh", ascending=False).head(limit).itertuples():
            sev = "critical" if r.ratio < ratio_min - 0.05 else "warning"
            shortfall.append({"consumer_id": r.consumer_id, "meter_id": r.meter_id, "dt_id": r.dt_id, "feeder_id": r.feeder_id, "category": r.category,
                              "metered_kwh_window": _f(r.kwh, 1), "billing_ratio": _f(r.ratio, 3), "unbilled_kwh_window": _f(r.unbilled_kwh, 1), "severity": sev,
                              "evidence": f"Billed {r.ratio * 100:.1f}% of the AMI-metered energy (limit {ratio_min * 100:.0f}%): about {r.unbilled_kwh:,.0f} kWh of the window unbilled.",
                              "action": "Reconcile the billing reading with AMI interval data; inspect the meter/CT ratio and the billing multiplier."})
    n_short = int((mt["ratio"] < ratio_min).sum()) if not mt.empty and "ratio" in mt else 0

    # 2 ---- DT stage loss unexplained by the technical estimate
    dt_flags, dt_interrupted = [], []
    for d, node in ((k, v) for k, v in b.nodes.items() if v.level == "dt"):
        nl = b.analysis.nodes[d]
        ex = b.extra.get(d, {})
        if nl.technical_own_kwh is None or nl.input_kwh < b.cfg.min_input_kwh or ex.get("meters_raw_kwh") is None:
            continue
        raw_stage = nl.input_kwh - ex["meters_raw_kwh"]            # uncapped: what the registers actually say
        if ex.get("dead_hours", 0) > 0 or ex.get("missing_hours", 0) > 0:
            # supply interruption / data gap in the window: the balance is not meaningful, do not rank it as theft
            dt_interrupted.append({"dt_id": d, "name": b.net.name(d), "feeder_id": ex.get("feeder_id"), "dead_hours": ex.get("dead_hours"), "missing_hours": ex.get("missing_hours"),
                                   "input_kwh": _f(nl.input_kwh, 1), "meters_kwh": _f(ex["meters_raw_kwh"], 1),
                                   "evidence": f"No load/samples for {ex.get('dead_hours', 0)} h (dead) + {ex.get('missing_hours', 0)} h (missing) in the window; DT input {nl.input_kwh:,.0f} kWh vs meters {ex['meters_raw_kwh']:,.0f} kWh.",
                                   "action": "Treated as a supply interruption/data gap, not as suspected theft. If meters kept counting while the DT was dead, check meter register/communication handling."})
            continue
        excess_pp = (raw_stage - nl.technical_own_kwh) / nl.input_kwh * 100.0
        if excess_pp > dt_pp:
            kind, sev = "unexplained_loss", "critical" if excess_pp > 2 * dt_pp else "warning"
            ev = (f"DT input {nl.input_kwh:,.0f} kWh vs meters {ex['meters_raw_kwh']:,.0f} kWh: stage loss {raw_stage / nl.input_kwh * 100:.1f}% against a technical estimate of "
                  f"{nl.technical_own_kwh / nl.input_kwh * 100:.1f}% ({excess_pp:+.1f} pp unexplained).")
            act = "Check for LT bypass/hooking, unmetered connections and meter-to-DT mapping errors on this DT."
        elif excess_pp < -dt_pp:
            kind, sev = "negative_balance", "warning"
            ev = (f"Meters register {-raw_stage:,.0f} kWh MORE than the DT supplied (stage loss {raw_stage / nl.input_kwh * 100:.1f}%): physically impossible - data-quality issue.")
            act = "Verify DT meter CT/PT ratios, meter-DT mapping, phasing and time synchronisation of the registers."
        else:
            continue
        dt_flags.append({"dt_id": d, "name": b.net.name(d), "feeder_id": b.extra[d].get("feeder_id"), "kind": kind, "severity": sev, "input_kwh": _f(nl.input_kwh, 1),
                         "meters_kwh": _f(ex["meters_raw_kwh"], 1), "stage_loss_pct": _f(raw_stage / nl.input_kwh * 100), "technical_est_pct": _f(nl.technical_own_kwh / nl.input_kwh * 100),
                         "unexplained_pp": _f(excess_pp), "lat": b.extra[d].get("lat"), "lon": b.extra[d].get("lon"), "evidence": ev, "action": act})
    dt_flags.sort(key=lambda r: -abs(r["unexplained_pp"] or 0))

    # 3 ---- low / outlier consumption
    low = []
    n_low_total = 0
    if not mt.empty:
        d = mt.dropna(subset=["kwh"]).copy()
        d["util"] = np.where(d["connected_kw"] > 0, d["kwh"] / (d["connected_kw"] * max(hours, 1)), np.nan)
        d["z"] = np.nan
        for (fid, cat), grp in d.dropna(subset=["util"]).groupby(["feeder_id", "category"]):
            if len(grp) < 5:
                continue
            med = grp["util"].median()
            mad = max((grp["util"] - med).abs().median() * MAD_SCALE, 0.05 * abs(med), 1e-6)
            d.loc[grp.index, "z"] = (grp["util"] - med) / mad
        cand = d[(d["util"] < low_util) | (d["z"] <= -peer_z)]
        n_low_total = int(len(cand))
        for r in cand.sort_values("util").head(limit).itertuples():
            reasons = []
            if r.util is not None and not math.isnan(r.util) and r.util < low_util:
                reasons.append(f"uses {r.util * 100:.1f}% of its {r.connected_kw:.0f} kW connected load (< {low_util * 100:.0f}%)")
            if r.z is not None and not math.isnan(r.z) and r.z <= -peer_z:
                reasons.append(f"robust z {r.z:.1f} vs same-category meters on {r.feeder_id}")
            low.append({"meter_id": r.meter_id, "consumer_id": r.consumer_id, "dt_id": r.dt_id, "feeder_id": r.feeder_id, "category": r.category,
                        "energy_kwh_window": _f(r.kwh, 1), "connected_kw": _f(r.connected_kw, 1), "utilisation_pct": _f(r.util * 100 if r.util == r.util else None),
                        "peer_z": _f(r.z, 1), "severity": "critical" if (r.util == r.util and r.util < low_util / 2) else "warning",
                        "evidence": "Meter " + " and ".join(reasons) + ".", "action": "Verify meter health and supply; inspect for bypass or a disconnected load."})

    # 4 ---- flat / dead meters from the hourly profile
    flat = []
    mh = b.meter_hourly
    if mh is not None and len(mh) and hours >= 12:
        arr = mh.to_numpy(float)
        mean = np.nanmean(arr, axis=1)
        std = np.nanstd(arr, axis=1)
        zero_h = np.nansum(arr <= 1e-9, axis=1)
        for i, mid in enumerate(mh.index):
            if np.isnan(mean[i]):
                continue
            is_flat = mean[i] > 0 and std[i] / mean[i] < 0.02
            is_dead = zero_h[i] >= max(6, 0.5 * hours)
            if not (is_flat or is_dead):
                continue
            flat.append({"meter_id": mid, "dt_id": b.net.row(mid)["parent_asset_id"] if mid in b.net.assets else None,
                         "kind": "dead" if is_dead else "flat", "mean_kwh_per_h": _f(mean[i], 3), "std_kwh_per_h": _f(std[i], 3), "zero_hours": int(zero_h[i]),
                         "severity": "warning", "evidence": (f"{int(zero_h[i])} of {hours} hours with zero energy." if is_dead else
                                                           f"Hourly energy almost constant (CV {std[i] / mean[i] * 100:.1f}%) over {hours} h - stuck or estimated readings?"),
                         "action": "Check the communication path and meter register; compare with the DT balance."})
    flat = flat[:limit]
    return {"data_class": DATA_CLASS, "window": b.window.to_dict(), "method": __doc__.strip().split("\n\n")[0],
            "thresholds": {"billing_ratio_min": ratio_min, "low_utilisation_pct": low_util * 100, "dt_unexplained_pp": dt_pp, "peer_z": peer_z},
            "summary": {"billing_shortfall_consumers": n_short, "dt_flags": len(dt_flags), "dt_excluded_interrupted": len(dt_interrupted), "low_consumption_meters": n_low_total,
                        "flat_or_dead_meters": len(flat), "unbilled_kwh_window_flagged": _f(sum(x["unbilled_kwh_window"] or 0 for x in shortfall), 1)},
            "billing_shortfall": shortfall, "dt_unexplained": dt_flags[:limit], "dt_interrupted": dt_interrupted[:limit], "low_consumption": low, "flat_or_dead": flat,
            "caveat": "Screens are statistical indicators for field inspection, not proof of theft. Billing is pro-rated from the monthly ratio."}
