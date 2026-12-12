"""Source-wise energy analytics (M14): grid import vs solar vs battery, hourly profile, DER performance, cost of supply.

Definitions (all from cumulative energy registers, hour-aligned like the loss analytics):
  grid import  = substation import register (feeder-head register for a feeder scope)
  solar        = generation register of the solar plants attached inside the scope
  battery      = discharge register (+) and charge register (-) of the BESS units inside the scope
  demand served = grid + solar + battery discharge - battery charge   (embedded generation reduces the grid import; nothing is
                  assumed to be exported upstream - reverse flow is reported separately from feeder P < 0)
Cost: blended cost of supply uses the configurable ASSUMED tariffs (`energy.tariff.*`); no tariff/PPA system is integrated.
"""
from __future__ import annotations

import math
from datetime import datetime
from typing import Any, Optional

import numpy as np
import pandas as pd
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core import settings_service as ss
from app.core.errors import unprocessable
from app.core.principal import Principal
from app.modules.analytics import windows as W
from app.modules.analytics.network import Net, load_net, scope_assets

IST = W.IST
DATA_CLASS = "calculated"


def _tariffs() -> dict:
    g = ss.get_setting
    return {"grid": float(g("energy.tariff.grid_rs_per_kwh", 5.5)), "solar": float(g("energy.tariff.solar_rs_per_kwh", 3.2)),
            "bess": float(g("energy.tariff.bess_rs_per_kwh", 6.0))}


def _der_in_scope(net: Net, sc: dict) -> dict:
    subs = set(sc["substations"])
    out = {"solar_pv": [], "bess": []}
    for d in net.der:
        r = net.row(d)
        t = r["asset_type"]
        if t not in out:
            continue
        if r.get("substation_id") not in subs:
            continue
        if sc["kind"] == "feeder" and r.get("feeder_id") != sc.get("feeder"):
            continue
        out[t].append(d)
    return out


def _finite_sum(frame: pd.DataFrame, ids: list, hours: int) -> tuple[np.ndarray, int]:
    ids = [i for i in ids if i in frame.index and frame.loc[i].notna().all()]
    return (frame.loc[ids].to_numpy(float).sum(axis=0) if ids else np.zeros(hours)), len(ids)


def source_mix(db: Session, user: Optional[Principal], rng: Optional[str] = "24h", frm: Optional[datetime] = None, to: Optional[datetime] = None,
               scope: Optional[str] = None) -> dict:
    net = load_net(db, user)
    sc = scope_assets(net, scope)
    if sc["kind"] == "unknown" or not sc["substations"]:
        raise unprocessable(f"Unknown or empty scope '{scope}'.", "unknown_scope")
    der = _der_in_scope(net, sc)
    types = ["substation"] if sc["kind"] != "feeder" else ["feeder"]
    present = W.type_span(db, ["solar_pv", "bess"])
    for t in ("solar_pv", "bess"):
        if der[t] and t in present:
            types.append(t)
    w = W.resolve_window(db, rng, frm, to, types)
    bnd = w.boundaries
    hours = w.hours
    grid_ids = [sc["feeder"]] if sc["kind"] == "feeder" else list(sc["substations"])
    reg = W.interpolate_registers(db, grid_ids, bnd, "energy_kwh")
    grid_h, n_grid = _finite_sum(W.hourly_energy(reg), grid_ids, hours)
    sol_ids, bd_ids = der["solar_pv"], der["bess"]
    sol_h, n_sol = (np.zeros(hours), 0)
    if sol_ids and "solar_pv" in types:
        sol_h, n_sol = _finite_sum(W.hourly_energy(W.interpolate_registers(db, sol_ids, bnd, "energy_kwh")), sol_ids, hours)
    dis_h, chg_h, n_bess = np.zeros(hours), np.zeros(hours), 0
    if bd_ids and "bess" in types:
        dis_h, n_bess = _finite_sum(W.hourly_energy(W.interpolate_registers(db, bd_ids, bnd, "energy_kwh")), bd_ids, hours)
        chg_h, _ = _finite_sum(W.hourly_energy(W.interpolate_registers(db, bd_ids, bnd, "energy_charged_kwh")), bd_ids, hours)
    demand_h = grid_h + sol_h + dis_h - chg_h
    tot = lambda a: float(np.sum(a))
    g, s, d, c = tot(grid_h), tot(sol_h), tot(dis_h), tot(chg_h)
    served = g + s + d - c
    tar = _tariffs()
    cost = g * tar["grid"] + s * tar["solar"] + d * tar["bess"]
    gross_supply = g + s + d
    mix = [{"source": "grid", "label": "Grid import", "kwh": g, "share_pct": g / gross_supply * 100 if gross_supply > 0 else None, "rs_per_kwh_assumed": tar["grid"]},
           {"source": "solar", "label": "Solar PV", "kwh": s, "share_pct": s / gross_supply * 100 if gross_supply > 0 else None, "rs_per_kwh_assumed": tar["solar"]},
           {"source": "bess", "label": "Battery discharge", "kwh": d, "share_pct": d / gross_supply * 100 if gross_supply > 0 else None, "rs_per_kwh_assumed": tar["bess"]}]
    hs = [pd.Timestamp(x) for x in w.boundaries[:-1]]
    frame = pd.DataFrame({"grid": grid_h, "solar": sol_h, "bess_discharge": dis_h, "bess_charge": chg_h, "demand": demand_h}, index=pd.DatetimeIndex(hs))
    bucket = "day" if hours > 72 else "hour"
    if bucket == "day":
        tl = frame.groupby(frame.index.tz_convert(IST).date).sum()
        labels = [str(x) for x in tl.index]
    else:
        tl = frame
        labels = [t.isoformat() for t in tl.index]
    timeline = [{"t": lab, **{k: float(v) for k, v in row.items()}} for lab, row in zip(labels, tl.to_dict("records"))]
    byhod = frame.groupby(frame.index.tz_convert(IST).hour).mean()
    profile = [{"hour_ist": int(h), **{k: float(v) for k, v in row.items()}} for h, row in byhod.iterrows()]
    warnings = list(w.warnings)
    for t, n, ids in (("substation/feeder", n_grid, grid_ids), ("solar", n_sol, sol_ids), ("BESS", n_bess, bd_ids)):
        if ids and n < len(ids):
            warnings.append(f"{len(ids) - n} of {len(ids)} {t} register(s) incomplete in the window and excluded.")
    warnings.append("Tariffs are configurable ASSUMPTIONS (Admin > Config > analytics); no tariff/PPA system is integrated.")
    if sol_ids and "solar_pv" not in types:
        warnings.append("Solar plants exist in this scope but have no energy-register telemetry in the window.")
    return {"data_class": DATA_CLASS, "scope": {"kind": sc["kind"], "id": sc["id"], "name": sc["name"]}, "window": w.to_dict(),
            "totals": {"grid_kwh": g, "solar_kwh": s, "bess_discharge_kwh": d, "bess_charge_kwh": c, "demand_served_kwh": served,
                       "renewable_share_pct": (s / served * 100) if served > 0 else None, "gross_supply_kwh": gross_supply},
            "mix": mix, "cost": {"total_rs": cost, "blended_rs_per_kwh": (cost / gross_supply) if gross_supply > 0 else None, "tariffs_assumed": tar,
                                 "note": "ASSUMED tariffs - configurable; not a billing figure"},
            "timeline": {"bucket": bucket, "points": timeline}, "hourly_profile_ist": profile,
            "assets_included": {"grid": n_grid, "solar": n_sol, "bess": n_bess}, "warnings": list(dict.fromkeys(warnings)), "method": __doc__.strip()}


def der_performance(db: Session, user: Optional[Principal], rng: Optional[str] = "24h", frm=None, to=None, scope: Optional[str] = None) -> dict:
    """Per DER: energy, capacity factor, peak output, irradiance; reverse flow on the host feeders."""
    net = load_net(db, user)
    sc = scope_assets(net, scope)
    der = _der_in_scope(net, sc)
    ids = der["solar_pv"] + der["bess"]
    if not ids:
        return {"data_class": DATA_CLASS, "scope": sc["id"], "items": [], "reverse_flow": [], "warnings": ["No DER assets in this scope."]}
    present = W.type_span(db, ["solar_pv", "bess"])
    types = [t for t in ("solar_pv", "bess") if der[t] and t in present]
    if not types:
        raise unprocessable("No energy-register telemetry for the DER assets yet.", "no_energy_data")
    w = W.resolve_window(db, rng, frm, to, types)
    hs = W.hourly_stats(db, tuple(types), w.t0, w.t1, asset_ids=ids)
    irr = db.execute(text("SELECT asset_id, avg(irradiance_wm2) AS irr, max(p_kw) AS pmax FROM telemetry WHERE asset_id = ANY(:ids) AND ts >= :a AND ts < :b GROUP BY asset_id"),
                     {"ids": ids, "a": w.t0, "b": w.t1}).mappings().all()
    irr = {r["asset_id"]: r for r in irr}
    reg = W.interpolate_registers(db, ids, w.boundaries, "energy_kwh")
    e = W.window_energy(reg)
    items = []
    for a in ids:
        r = net.row(a); at = r["attrs"]
        cap = at.get("rated_kw") or r.get("rated_kw") or r.get("rated_kva")
        ev = e.get(a)
        ev = None if ev is None or (isinstance(ev, float) and math.isnan(ev)) else float(ev)
        row = {"asset_id": a, "name": r["name"], "type": r["asset_type"], "substation_id": r.get("substation_id"), "feeder_id": r.get("feeder_id"),
               "dt_id": at.get("dt_id"), "capacity_kw": cap, "energy_kwh": ev, "peak_kw": (float(irr[a]["pmax"]) if a in irr and irr[a]["pmax"] is not None else None),
               "avg_irradiance_wm2": (float(irr[a]["irr"]) if a in irr and irr[a]["irr"] is not None else None),
               "capacity_factor_pct": (ev / (cap * w.hours) * 100.0) if ev is not None and cap else None, "lat": r["lat"], "lon": r["lon"]}
        if r["asset_type"] == "bess":
            row["capacity_kwh"] = at.get("capacity_kwh")
        items.append(row)
    # reverse flow on feeders that host solar (net feeder P < 0 means embedded generation exceeds the feeder load)
    feeders = sorted({i["feeder_id"] for i in items if i["feeder_id"]})
    rev = []
    if feeders:
        fh = W.hourly_stats(db, ("feeder",), w.t0, w.t1, asset_ids=feeders)
        for f, g in fh.groupby("asset_id"):
            neg = g[g["p_kw"] < 0]
            rev.append({"feeder_id": f, "name": net.name(f), "reverse_hours": int(len(neg)), "reverse_energy_kwh": float(-neg["p_kw"].sum()) if len(neg) else 0.0,
                        "min_p_kw": float(g["p_kw"].min()), "hours_observed": int(len(g))})
    rev.sort(key=lambda r: -r["reverse_energy_kwh"])
    for i in items:
        if i["type"] == "solar_pv" and i["energy_kwh"] is not None:
            exp = next((r["reverse_energy_kwh"] for r in rev if r["feeder_id"] == i["feeder_id"]), 0.0)
            i["export_upper_bound_kwh"] = min(exp, i["energy_kwh"])
            i["self_consumption_lower_bound_kwh"] = max(i["energy_kwh"] - i["export_upper_bound_kwh"], 0.0)
    return {"data_class": DATA_CLASS, "scope": {"kind": sc["kind"], "id": sc["id"], "name": sc["name"]}, "window": w.to_dict(), "items": items, "reverse_flow": rev,
            "warnings": w.warnings + ["Export is bounded by the reverse energy seen at the host feeder head; self-consumption is the remainder (estimates)."]}


def consumption_by_category(db: Session, user: Optional[Principal], month: Optional[str] = None) -> dict:
    """Billing-month view (real month-to-date from the Billing/CIS + AMI integration): metered and billed energy by category and zone."""
    from app.modules.analytics.losses import load_billing
    net = load_net(db, user)
    if month is None:
        row = db.execute(text("SELECT max(month) FROM billing_records")).scalar()
        month = row
    if not month:
        return {"data_class": "measured", "month": None, "rows": [], "warnings": ["No billing data integrated."]}
    df, used, warn = load_billing(db, month)
    if df.empty:
        return {"data_class": "measured", "month": used, "rows": [], "warnings": warn}
    f2z = {}
    for s in net.substations:
        z = net.region(s, "zone")
        for f in net.feeders_of(s):
            f2z[f] = z
    df["zone_id"] = df["feeder_id"].map(lambda f: f2z.get(f, (None, None))[0])
    df["zone"] = df["feeder_id"].map(lambda f: f2z.get(f, (None, None))[1])
    df = df[df["feeder_id"].isin(f2z)] if net.scope_key != "all" else df
    grp = df.groupby(["zone", "category"], dropna=False).agg(consumers=("consumer_id", "count"), metered_kwh=("metered_kwh", "sum"), billed_kwh=("billed_kwh", "sum")).reset_index()
    grp["billing_efficiency_pct"] = grp["billed_kwh"] / grp["metered_kwh"].where(grp["metered_kwh"] > 0) * 100.0
    rows = [{k: (None if (isinstance(v, float) and math.isnan(v)) else v) for k, v in r.items()} for r in grp.to_dict("records")]
    by_cat = df.groupby("category", dropna=False).agg(metered_kwh=("metered_kwh", "sum"), billed_kwh=("billed_kwh", "sum"), consumers=("consumer_id", "count")).reset_index()
    cats = [{"category": r["category"], "consumers": int(r["consumers"]), "metered_kwh": float(r["metered_kwh"]), "billed_kwh": float(r["billed_kwh"]),
             "billing_efficiency_pct": float(r["billed_kwh"] / r["metered_kwh"] * 100) if r["metered_kwh"] > 0 else None} for r in by_cat.to_dict("records")]
    return {"data_class": "measured", "source": "billing_records (Billing/CIS + AMI)", "month": used, "rows": rows, "by_category": cats,
            "totals": {"metered_kwh": float(df["metered_kwh"].sum()), "billed_kwh": float(df["billed_kwh"].sum()), "consumers": int(len(df))},
            "warnings": warn + ["Month-to-date as of the last billing sync (billing rows may be partial)."]}


def period_table(db: Session, user: Optional[Principal], scope: Optional[str] = None) -> dict:
    """MTD / YTD / last 7 d / last 24 h side by side, each with its own coverage (never claims more than the stored history)."""
    out = []
    for key, label in (("24h", "Last 24 h"), ("7d", "Last 7 days"), ("mtd", "Month to date"), ("ytd", "Year to date")):
        try:
            m = source_mix(db, user, key, None, None, scope)
            out.append({"period": key, "label": label, "window": m["window"], "totals": m["totals"], "cost": m["cost"], "warnings": m["warnings"]})
        except Exception as e:  # ApiError / no data: report, do not hide
            out.append({"period": key, "label": label, "error": getattr(e, "message", str(e))})
    return {"data_class": DATA_CLASS, "scope": scope or "network", "periods": out,
            "note": "MTD/YTD cover only the history stored in the platform; coverage_pct shows how much of the period is real data."}


def loadflow_sources(db: Session, scope: str = "network", scope_id: Optional[str] = None, ts: Any = None, top: int = 25) -> dict:
    """Source-wise consumption from the AC load flow (GRID-LF) - CALCULATED, not measured. Guarded: absent module -> 501-style payload."""
    try:
        from app.modules.loadflow import service as lf
    except Exception:  # pragma: no cover - module missing in a reduced deployment
        return {"available": False, "reason": "load-flow module not installed"}
    try:
        run = lf.run_load_flow(db, scope=scope, scope_id=scope_id, ts=ts)
    except Exception as e:
        return {"available": False, "reason": f"load flow failed: {e}"}
    res = run.result or {}
    attr = res.get("load_attribution") or []
    rows = []
    for a in attr:
        srcs = a.get("sources") or []
        non_grid = sum(s.get("share_pct", 0.0) for s in srcs if not str(s.get("source", "")).upper().startswith(("EG", "GRID", "EXT")))
        rows.append({"asset_id": a.get("asset_id") or a.get("load"), "p_mw": a.get("p_mw"), "sources": srcs[:4], "non_grid_share_pct": non_grid})
    rows.sort(key=lambda r: -r["non_grid_share_pct"])
    return {"available": True, "data_class": "calculated", "scope": {"kind": scope, "id": scope_id}, "snapshot": getattr(run, "snapshot", None),
            "converged": getattr(run, "converged", None), "source_contribution": res.get("source_contribution"), "per_source": res.get("source_tracing"),
            "loads_most_supplied_by_embedded_sources": rows[:top], "n_loads": len(rows),
            "note": "Calculated by the AC load flow from the latest measured P/Q - distinct from the register-based measured mix above."}
