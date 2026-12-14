"""Loss analytics (M13): energy balance feeder/substation/DT/region, technical vs commercial split, AT&C, hotspots.

Method (every number is derived from stored data; nothing is invented):
  * Energy per asset over a whole-hour window = difference of its cumulative `energy_kwh` register, interpolated to the window
    boundaries (see `windows.py`). Tree:  network > substation > feeder > DT > smart meters.
  * input (substation) = grid-side register; input (feeder) = feeder-head register; input (DT) = DT primary register;
    DT output = sum of its smart-meter registers (AMI).
  * technical loss estimate (physics, nameplate-driven, via ENGINES-B `losses`):
      substation stage  = power-transformer iron (pfe_kw x hours) + copper (pcu_kw x sum (S/Sn)^2) per PTR;
      feeder stage      = conductor I^2R of every line SECTION (flow = sum of the downstream DTs' P,Q per hour, R = r/km x length);
      DT stage          = transformer iron + copper (nameplate pfe_kw / pcu_kw). LT conductor losses are NOT modelled (no LT data).
  * billed energy = AMI window energy x (billed / metered) ratio of the consumer's billing month (pro-rated, an explicit assumption:
    billing is monthly, the window is shorter).
  * commercial loss = (input - billed) - technical (a RESIDUAL: it absorbs metering/estimation error; negative values are flagged).
Branches whose data are incomplete degrade to leaves (flagged) instead of producing fake losses.
"""
from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Optional

import numpy as np
import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import settings_service as ss
from app.core.principal import Principal
from app.engines.losses import (EnergyNode, LossAnalysis, LossConfig, analyze_energy_balance, build_sankey, default_transformer_losses,
                                load_profile_metrics, rank_hotspots, sankey_balance_check, transformer_loss_kwh)
from app.models.assets import Consumer
from app.modules.analytics import windows as W
from app.modules.analytics.network import Net, load_net, scope_assets

IST = W.IST
DATA_CLASS = "calculated"
NEEDED = ("substation", "feeder", "distribution_transformer", "smart_meter")
SQRT3 = math.sqrt(3.0)


def loss_config() -> LossConfig:
    g = ss.get_setting
    return LossConfig(thresholds={
        "network": (float(g("threshold.loss.network_warn_pct", 8)), float(g("threshold.loss.network_critical_pct", 12))),
        "substation": (float(g("threshold.loss.substation_warn_pct", 6)), float(g("threshold.loss.substation_critical_pct", 10))),
        "feeder": (float(g("threshold.loss.feeder_warn_pct", 10)), float(g("threshold.loss.feeder_critical_pct", 15))),
        "dt": (float(g("threshold.loss.dt_warn_pct", 8)), float(g("threshold.loss.dt_critical_pct", 12))),
    })


# ------------------------------------------------------------------------------------------------ physics helpers
def section_loss_kwh_per_hour(p_kw: np.ndarray, q_kvar: np.ndarray, r_ohm: float, v_kv: float) -> np.ndarray:
    """3 I^2 R per hour for a section carrying (P, Q): loss[kW] = (P^2 + Q^2) R / (V^2 * 1000)  with V line-to-line [kV].
    Identical to ENGINES-B `line_loss_kwh` (asserted in the tests) but vectorised over hours."""
    return (p_kw ** 2 + q_kvar ** 2) * r_ohm / (v_kv ** 2 * 1000.0)


def _nameplate_losses(attrs: dict, rated_kva: float, kind: str) -> tuple[float, float, str]:
    np_ = (attrs.get("nameplate") or {})
    p0 = attrs.get("pfe_kw", np_.get("no_load_loss_kw"))
    pc = attrs.get("pcu_kw", np_.get("load_loss_kw"))
    if p0 is not None and pc is not None:
        return float(p0), float(pc), "nameplate"
    d0, dc = default_transformer_losses(rated_kva, kind)
    return d0, dc, "indicative-default"


def _trafo_hourly(s2_row: np.ndarray, rated_kva: float, p0: float, pc: float) -> tuple[np.ndarray, np.ndarray]:
    """Iron / copper loss per hour (kWh) given hourly mean S^2 (kVA^2); NaN hours are not energised-data hours -> 0 (and counted)."""
    ok = ~np.isnan(s2_row)
    iron = np.where(ok, p0, 0.0)
    copper = np.where(ok, pc * np.nan_to_num(s2_row) / (rated_kva ** 2), 0.0)
    return iron, copper


@dataclass
class LossBundle:
    window: W.Window
    net: Net
    cfg: LossConfig
    root: EnergyNode
    analysis: LossAnalysis
    nodes: dict = field(default_factory=dict)            # id -> EnergyNode
    extra: dict = field(default_factory=dict)            # id -> per-node extra info (peaks, coordinates, billing coverage…)
    hourly: dict = field(default_factory=dict)           # trend arrays
    validation: dict = field(default_factory=dict)       # technical estimate vs measured stage loss
    billing: dict = field(default_factory=dict)
    excluded: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    meter_table: Optional[pd.DataFrame] = None           # per-meter window energy / billing / consumer attributes (theft screens)
    meter_hourly: Optional[pd.DataFrame] = None          # meter x hour kWh (flat / zero-consumption screens)
    feeder_stage_pct: Optional[pd.DataFrame] = None      # feeder x hour (feeder-head minus sum of DT energy) / feeder-head, %
    computed_at: float = field(default_factory=time.time)
    compute_ms: float = 0.0


_BUNDLES: dict = {}
_BLOCK = threading.Lock()
BUNDLE_TTL_S = 90.0


def clear_bundles() -> None:
    with _BLOCK:
        _BUNDLES.clear()


def get_bundle(db: Session, user: Optional[Principal], rng: Optional[str] = "24h", frm: Optional[datetime] = None, to: Optional[datetime] = None) -> LossBundle:
    net = load_net(db, user)
    w = W.resolve_window(db, rng, frm, to, NEEDED)
    key = (net.scope_key, w.key())
    now = time.time()
    with _BLOCK:
        hit = _BUNDLES.get(key)
        if hit and now - hit.computed_at < BUNDLE_TTL_S:
            return hit
    b = compute_bundle(db, net, w)
    with _BLOCK:
        _BUNDLES[key] = b
        if len(_BUNDLES) > 8:
            for k in sorted(_BUNDLES, key=lambda k: _BUNDLES[k].computed_at)[:-8]:
                _BUNDLES.pop(k, None)
    return b


# ------------------------------------------------------------------------------------------------ billing
def _billing_month(w: W.Window) -> str:
    return w.t1.astimezone(IST).strftime("%Y-%m")


def load_billing(db: Session, month: str) -> tuple[pd.DataFrame, str, list]:
    """billing_records for `month` (falls back to the latest month present). Returns (frame, month used, warnings)."""
    from sqlalchemy import func, text
    warns: list = []
    try:
        months = [r[0] for r in db.execute(text("SELECT DISTINCT month FROM billing_records ORDER BY month DESC")).all()]
    except Exception:  # integration tables not present
        return pd.DataFrame(), month, ["billing_records table not available - billed energy unknown."]
    if not months:
        return pd.DataFrame(), month, ["No billing data has been integrated (Billing/CIS connector) - billed energy and commercial loss are unknown."]
    use = month if month in months else months[0]
    if use != month:
        warns.append(f"No billing for {month}; using the latest billing month {use}.")
    rows = db.execute(text("SELECT consumer_id, meter_id, dt_id, feeder_id, category, metered_kwh, billed_kwh, partial FROM billing_records WHERE month = :m"), {"m": use}).mappings().all()
    df = pd.DataFrame(rows)
    if df.empty:
        return df, use, warns
    for c in ("metered_kwh", "billed_kwh"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df["ratio"] = np.where(df["metered_kwh"] > 0, df["billed_kwh"] / df["metered_kwh"], np.nan)
    df["ratio"] = df["ratio"].clip(upper=1.5)
    if df["partial"].fillna(False).any():
        warns.append(f"{int(df['partial'].fillna(False).sum())} billing rows are marked partial (month not closed).")
    return df, use, warns


# ------------------------------------------------------------------------------------------------ main computation
def compute_bundle(db: Session, net: Net, w: W.Window) -> LossBundle:
    t_start = time.time()
    cfg = loss_config()
    warnings: list[str] = list(w.warnings) + list(net.warnings)
    hours = w.hours
    bnd = w.boundaries
    hstarts = bnd[:-1]

    subs = list(net.substations)
    feeders = net.all_feeders()
    dts = net.all_dts()
    meters = net.all_meters()
    ht_ids = subs + feeders + dts
    reg_ht = W.interpolate_registers(db, ht_ids, bnd, "energy_kwh", W.DEFAULT_LOOKBACK_H)
    reg_m = W.interpolate_registers(db, meters, bnd, "energy_kwh", W.LOOKBACK_H["smart_meter"])
    eh_ht = W.hourly_energy(reg_ht)       # asset x hour kWh (NaN = missing)
    eh_m = W.hourly_energy(reg_m)
    E = pd.concat([W.window_energy(reg_ht), W.window_energy(reg_m)])
    # window energy = sum of hourly steps (so a single missing hour invalidates the asset consistently)
    E_h = pd.concat([eh_ht, eh_m])
    complete = E_h.notna().all(axis=1)
    E = E_h.sum(axis=1, min_count=1).where(complete)

    # hourly statistics for the technical estimates
    hs = W.hourly_stats(db, ("distribution_transformer", "power_transformer", "feeder"), w.t0, w.t1)
    P = W.pivot_hours(hs, "p_kw", hstarts); Q = W.pivot_hours(hs, "q_kvar", hstarts); S2 = W.pivot_hours(hs, "s2", hstarts)
    LMAX = W.pivot_hours(hs, "loading_max", hstarts)
    VHV = W.pivot_hours(hs, "v_hv_kv", hstarts)      # DT primary voltage (kV)
    VLL = W.pivot_hours(hs, "v_ll_kv", hstarts)      # feeder-head voltage (kV)

    # ---- billing (pro-rated by the consumer's monthly billed/metered ratio)
    bdf, bmonth, bwarn = load_billing(db, _billing_month(w))
    warnings += bwarn
    ratio_by_meter = {}
    if not bdf.empty:
        ratio_by_meter = {r.meter_id: r.ratio for r in bdf.itertuples() if r.meter_id and not (r.ratio is None or (isinstance(r.ratio, float) and math.isnan(r.ratio)))}
    cons = {c.meter_id: c for c in db.scalars(select(Consumer).where(Consumer.meter_id.in_(meters)))} if meters else {}

    nodes: dict[str, EnergyNode] = {}
    extra: dict[str, dict] = {}
    excluded: list[dict] = []
    tech_h = {"line": np.zeros(hours), "dt": np.zeros(hours), "ptr": np.zeros(hours)}
    meas = {"line_est": 0.0, "line_meas": 0.0, "dt_est": 0.0, "dt_meas": 0.0, "ptr_est": 0.0, "ptr_meas": 0.0, "n_dt": 0, "n_feeder": 0, "n_sub": 0}
    nameplate_src = {"nameplate": 0, "indicative-default": 0}

    def val(aid: str) -> Optional[float]:
        v = E.get(aid)
        return None if v is None or (isinstance(v, float) and math.isnan(v)) else float(v)

    # ---- DT leaves
    dt_nodes: dict[str, EnergyNode] = {}
    for d in dts:
        e_in = val(d)
        if e_in is None:
            continue
        a = net.row(d); at = a["attrs"]
        rated = float(a.get("rated_kva") or at.get("size_kva") or 0.0)
        if rated <= 0:
            continue
        p0, pc, src = _nameplate_losses(at, rated, "distribution")
        nameplate_src[src] += 1
        iron, cu = _trafo_hourly(S2.loc[d].to_numpy(float) if d in S2.index else np.full(hours, np.nan), rated, p0, pc)
        tech_h["dt"] += iron + cu
        ms = net.meters.get(d, [])
        m_en = [val(m) for m in ms]
        out = float(sum(m_en)) if ms and all(x is not None for x in m_en) else None
        out_raw = out
        billed = None
        if ms and out is not None and all(m in ratio_by_meter for m in ms):
            billed = float(sum(val(m) * ratio_by_meter[m] for m in ms))
        flags = []
        if ms and out is None:
            flags.append("some_meters_missing_energy")
        # supply interruptions inside the window: hours without load on the DT (mean P ~ 0) or without samples
        p_row = P.loc[d].to_numpy(float) if d in P.index else np.full(hours, np.nan)
        dead_hours = int(np.sum(p_row < 1.0))             # NaN compares False -> counted separately below
        missing_hours = int(np.sum(np.isnan(p_row)))
        # a DT can never deliver more than it received: when the meters registered more than the DT supplied (their registers kept
        # counting while the DT was dead) the energy BILLED is capped at the energy SUPPLIED, and the DT is flagged as data-quality.
        capped = False
        if out is not None and out > e_in * 1.02 + 1.0:
            capped = True
            k = e_in / out if out > 0 else 0.0
            billed = None if billed is None else billed * k
            out = e_in
            flags.append("meter_energy_exceeds_supply_capped")
        n = EnergyNode(id=d, level="dt", name=a["name"], input_kwh=max(e_in, 0.0), output_kwh=out, billed_kwh=billed,
                       technical_loss_kwh=float(iron.sum() + cu.sum()),
                       technical_breakdown={"transformer_iron": float(iron.sum()), "transformer_copper": float(cu.sum())},
                       meta={"rated_kva": rated, "n_meters": len(ms), "loss_data": src, "flags": flags})
        dt_nodes[d] = n
        nodes[d] = n
        lmx = LMAX.loc[d].to_numpy(float) if d in LMAX.index else np.array([np.nan])
        extra[d] = {"meters_raw_kwh": out_raw, "capped_to_supply": capped, "dead_hours": dead_hours, "missing_hours": missing_hours,
                    "peak_loading_pct": None if np.all(np.isnan(lmx)) else float(np.nanmax(lmx)), "n_consumers": at.get("n_consumers", len(ms)),
                    "lat": a["lat"], "lon": a["lon"], "feeder_id": a["feeder_id"], "substation_id": a["substation_id"], "rated_kva": rated,
                    "billing_coverage": (sum(1 for m in ms if m in ratio_by_meter) / len(ms)) if ms else None}
        if out is not None and not capped and dead_hours == 0 and missing_hours == 0:   # only DTs with consistent registers validate the estimator
            meas["dt_meas"] += e_in - out
            meas["dt_est"] += float(iron.sum() + cu.sum())
            meas["n_dt"] += 1
        elif out is not None:
            meas["n_dt_excluded"] = meas.get("n_dt_excluded", 0) + 1

    # ---- feeders
    f_nodes: dict[str, EnergyNode] = {}
    for f in feeders:
        e_f = val(f)
        if e_f is None:
            excluded.append({"id": f, "level": "feeder", "reason": "feeder-head energy register incomplete in the window"})
            continue
        a = net.row(f)
        chain = net.dts.get(f, [])
        kids = [dt_nodes[d] for d in chain if d in dt_nodes]
        v_kv = float(a.get("voltage_kv") or 11.0)
        complete_chain = len(kids) == len(chain) and len(chain) > 0
        line_h = np.zeros(hours)
        line_note = None
        if complete_chain and all(d in net.sections for d in chain) and all(d in P.index and d in Q.index for d in chain):
            Pm = np.vstack([np.nan_to_num(P.loc[d].to_numpy(float)) for d in chain])
            Qm = np.vstack([np.nan_to_num(Q.loc[d].to_numpy(float)) for d in chain])
            cumP = np.cumsum(Pm[::-1], axis=0)[::-1]
            cumQ = np.cumsum(Qm[::-1], axis=0)[::-1]
            # section voltage = mean of its two end voltages (head = feeder telemetry, then each DT primary); nominal where unmeasured
            v_prev = VLL.loc[f].to_numpy(float) if f in VLL.index else np.full(hours, np.nan)
            v_prev = np.where(np.isnan(v_prev), v_kv, v_prev)
            for j, d in enumerate(chain):
                v_dt = VHV.loc[d].to_numpy(float) if d in VHV.index else np.full(hours, np.nan)
                v_dt = np.where(np.isnan(v_dt), v_prev, v_dt)
                v_sec = 0.5 * (v_prev + v_dt)
                line_h += section_loss_kwh_per_hour(cumP[j], cumQ[j], net.sections[d].r_ohm, v_sec)
                v_prev = v_dt
        elif complete_chain:
            line_note = "line-section impedance or DT flows missing: line loss not estimated"
        tech_line = float(line_h.sum()) if (complete_chain and line_note is None) else None
        tech_h["line"] += line_h
        if complete_chain:
            fn = EnergyNode(id=f, level="feeder", name=a["name"], input_kwh=max(e_f, 0.0), technical_loss_kwh=tech_line,
                            technical_breakdown={"line": tech_line} if tech_line is not None else None, children=kids,
                            meta={"v_kv": v_kv, "n_dts": len(chain), "line_note": line_note})
            if tech_line is not None:
                meas["line_est"] += tech_line
                meas["line_meas"] += e_f - sum(k.input_kwh for k in kids)
                meas["n_feeder"] += 1
        else:
            excluded.append({"id": f, "level": "feeder", "reason": f"{len(chain) - len(kids)} of {len(chain)} DT energy registers incomplete - feeder treated as a leaf (no DT-level split)"})
            fn = EnergyNode(id=f, level="feeder", name=a["name"], input_kwh=max(e_f, 0.0), meta={"v_kv": v_kv, "n_dts": len(chain), "leaf_reason": "incomplete DT data"})
            for d in chain:
                nodes.pop(d, None)
        f_nodes[f] = fn
        nodes[f] = fn
        lmx = LMAX.loc[f].to_numpy(float) if f in LMAX.index else np.array([np.nan])
        extra[f] = {"peak_loading_pct": None if np.all(np.isnan(lmx)) else float(np.nanmax(lmx)), "lat": a["lat"], "lon": a["lon"], "substation_id": a["substation_id"],
                    "n_dts": len(chain), "length_km": (a["attrs"] or {}).get("length_km"), "conductor": (a["attrs"] or {}).get("conductor"),
                    "rated_a": a.get("rated_a")}

    # ---- substations
    s_nodes: dict[str, EnergyNode] = {}
    for s in subs:
        e_s = val(s)
        a = net.row(s)
        if e_s is None:
            excluded.append({"id": s, "level": "substation", "reason": "substation import register incomplete in the window"})
            continue
        ptr_iron = ptr_cu = 0.0
        for p in net.ptrs.get(s, []):
            pa = net.row(p)
            rated = float(pa.get("rated_kva") or 0.0)
            if rated <= 0:
                continue
            p0, pc, src = _nameplate_losses(pa["attrs"], rated, "power")
            nameplate_src[src] += 1
            iron, cu = _trafo_hourly(S2.loc[p].to_numpy(float) if p in S2.index else np.full(hours, np.nan), rated, p0, pc)
            tech_h["ptr"] += iron + cu
            ptr_iron += float(iron.sum()); ptr_cu += float(cu.sum())
        kids = [f_nodes[f] for f in net.feeders_of(s) if f in f_nodes]
        if len(kids) != len(net.feeders_of(s)):
            warnings.append(f"{s}: {len(net.feeders_of(s)) - len(kids)} feeder register(s) incomplete - their energy appears as substation-stage loss. Treat the substation figure with care.")
        sn = EnergyNode(id=s, level="substation", name=a["name"], input_kwh=max(e_s, 0.0), technical_loss_kwh=ptr_iron + ptr_cu,
                        technical_breakdown={"transformer_iron": ptr_iron, "transformer_copper": ptr_cu}, children=kids,
                        meta={"n_ptr": len(net.ptrs.get(s, [])), "n_feeders": len(kids)})
        s_nodes[s] = sn
        nodes[s] = sn
        if kids:
            meas["ptr_meas"] += e_s - sum(k.input_kwh for k in kids)
            meas["ptr_est"] += ptr_iron + ptr_cu
            meas["n_sub"] += 1
        extra[s] = {"lat": a["lat"], "lon": a["lon"], "zone": a["attrs"].get("zone"), "circle": a["attrs"].get("circle"), "division": a["attrs"].get("division"),
                    "rated_kva": a.get("rated_kva")}

    if not s_nodes:
        from app.core.errors import unprocessable
        raise unprocessable("No substation has a complete energy register in the selected window.", "no_balance_possible")
    root = EnergyNode(id="NETWORK", level="network", name="Network", input_kwh=float(sum(n.input_kwh for n in s_nodes.values())), children=list(s_nodes.values()))
    nodes["NETWORK"] = root
    analysis = analyze_energy_balance(root, cfg)
    for k, nl in analysis.nodes.items():
        extra.setdefault(k, {})
        if nl.level == "network" and nl.cumulative_loss_kwh is None:
            nl.severity = "unknown"        # an aggregate has no measured stage loss: without billed energy its loss is simply unknown

    # ---- hourly trend (complete assets only, so every hour balances)
    def hsum(ids: list[str], frame: pd.DataFrame) -> np.ndarray:
        ids = [i for i in ids if i in frame.index and frame.loc[i].notna().all()]
        return frame.loc[ids].to_numpy(float).sum(axis=0) if ids else np.zeros(hours)

    inc_s = list(s_nodes)
    inc_f = list(f_nodes)
    inc_d = [d for f in f_nodes for d in net.dts.get(f, []) if d in dt_nodes and f_nodes[f].children]
    inc_m = [m for d in inc_d for m in net.meters.get(d, [])]
    hourly = {"hour_starts": [h for h in hstarts], "input": hsum(inc_s, eh_ht), "feeder_in": hsum(inc_f, eh_ht), "dt_in": hsum(inc_d, eh_ht),
              "delivered": hsum(inc_m, eh_m), "tech_ptr": tech_h["ptr"], "tech_line": tech_h["line"], "tech_dt": tech_h["dt"],
              "n": {"substations": len(inc_s), "feeders": len(inc_f), "dts": len(inc_d), "meters": len(inc_m)}}

    # ---- meter table for screening
    mt = []
    for d in dts:
        for m in net.meters.get(d, []):
            c = cons.get(m)
            mt.append({"meter_id": m, "dt_id": d, "feeder_id": net.row(d)["feeder_id"], "substation_id": net.row(d)["substation_id"],
                       "consumer_id": getattr(c, "consumer_id", None), "category": getattr(c, "category", None) or net.attrs(m).get("category"),
                       "connected_kw": getattr(c, "connected_load_kw", None), "kwh": val(m), "ratio": ratio_by_meter.get(m)})
    mtab = pd.DataFrame(mt)
    fsp = {}
    for f, fn in f_nodes.items():
        if fn.children and f in eh_ht.index:
            dsum = eh_ht.loc[[k.id for k in fn.children if k.id in eh_ht.index]].sum(axis=0, min_count=1)
            fin = eh_ht.loc[f]
            fsp[f] = ((fin - dsum) / fin.where(fin > 0) * 100.0).to_numpy(float)
    fsp_df = pd.DataFrame.from_dict(fsp, orient="index", columns=pd.DatetimeIndex([pd.Timestamp(x) for x in hstarts])) if fsp else None

    validation = {
        "ptr_stage": {"measured_kwh": round(meas["ptr_meas"], 1), "estimated_kwh": round(meas["ptr_est"], 1), "n_substations": meas["n_sub"],
                      "error_pct": _err(meas["ptr_est"], meas["ptr_meas"]), "what": "substation import - sum of feeder-head energy vs power-transformer iron+copper from nameplate"},
        "line_stage": {"measured_kwh": round(meas["line_meas"], 1), "estimated_kwh": round(meas["line_est"], 1), "n_feeders": meas["n_feeder"],
                       "error_pct": _err(meas["line_est"], meas["line_meas"]), "what": "feeder-head energy - sum of DT energy vs section-wise I2R"},
        "dt_stage": {"measured_kwh": round(meas["dt_meas"], 1), "estimated_kwh": round(meas["dt_est"], 1), "n_dts": meas["n_dt"], "n_dts_excluded": meas.get("n_dt_excluded", 0),
                     "error_pct": _err(meas["dt_est"], meas["dt_meas"]),
                     "what": f"DT energy - sum of smart-meter energy vs transformer iron+copper from nameplate, over the {meas['n_dt']} DTs with consistent registers "
                             f"({meas.get('n_dt_excluded', 0)} excluded: supply interruption or meters > supply; LT conductor losses not modelled)"},
        "transformer_loss_data": nameplate_src,
    }
    n_capped = sum(1 for d, x in extra.items() if x.get("capped_to_supply"))
    if n_capped:
        warnings.append(f"{n_capped} DTs: smart meters registered more energy than the DT supplied (their registers kept counting during a supply "
                        "interruption). Billed energy for those DTs is capped at the energy supplied; they are excluded from the theft ranking.")
    if bdf.empty:
        warnings.append("Billed energy unavailable: commercial loss and AT&C cannot be computed.")
    warnings.append("LT (low-tension) network conductor losses are not modelled; they appear inside the commercial/unaccounted residual at DT level.")
    b = LossBundle(window=w, net=net, cfg=cfg, root=root, analysis=analysis, nodes=nodes, extra=extra, hourly=hourly, validation=validation,
                   billing={"month": bmonth, "rows": int(len(bdf)), "basis": "AMI window energy x (billed/metered ratio of the consumer's billing month) - pro-rated assumption",
                            "ratio_mean": None if bdf.empty else float(bdf["billed_kwh"].sum() / max(bdf["metered_kwh"].sum(), 1e-9))},
                   excluded=excluded, warnings=list(dict.fromkeys(warnings)), meter_table=mtab, meter_hourly=eh_m, feeder_stage_pct=fsp_df)
    b.compute_ms = round((time.time() - t_start) * 1000, 1)
    return b


def _err(est: float, meas: float) -> Optional[float]:
    return None if abs(meas) < 1e-9 else round((est - meas) / abs(meas) * 100.0, 1)


# ------------------------------------------------------------------------------------------------ presentation helpers
def node_view(b: LossBundle, node_id: str) -> dict:
    nl = b.analysis.nodes[node_id].to_dict()
    ex = b.extra.get(node_id, {})
    node = b.nodes.get(node_id)
    nl.update({k: v for k, v in ex.items() if k not in nl})
    nl["name"] = nl.get("name") or b.net.name(node_id)
    if node_id in b.net.assets:
        nl["asset_type"] = b.net.assets[node_id]["asset_type"]
    if nl["level"] == "dt" and node is not None:
        nl["rated_kva"] = node.meta.get("rated_kva")
    if nl["level"] == "dt":
        sub = nl.get("substation_id")
        if sub:
            nl["zone"] = b.net.attrs(sub).get("zone")
    elif nl["level"] == "feeder":
        sub = nl.get("substation_id")
        if sub:
            nl["zone"] = b.net.attrs(sub).get("zone")
    elif nl["level"] == "substation":
        nl["zone"] = ex.get("zone")
    return nl


def kpis(b: LossBundle, node_id: str = "NETWORK") -> dict:
    n = b.analysis.nodes[node_id]
    return {"input_kwh": n.input_kwh, "billed_kwh": n.billed_kwh, "output_kwh": n.output_kwh, "total_loss_kwh": n.cumulative_loss_kwh,
            "total_loss_pct": n.cumulative_loss_pct, "technical_kwh": n.technical_cum_kwh, "technical_pct": n.technical_loss_pct,
            "commercial_kwh": n.commercial_loss_kwh, "commercial_pct": n.commercial_loss_pct, "atc_loss_pct": n.atc_loss_pct,
            "stage_loss_kwh": n.stage_loss_kwh, "severity": n.severity, "suspected_cause": n.suspected_cause, "flags": n.flags,
            "technical_breakdown": n.technical_breakdown}


def regions(b: LossBundle, level: str = "zone") -> list[dict]:
    """Aggregate substation results to region / zone / circle / division (the RFP's "by region" loss report)."""
    groups: dict[str, dict] = {}
    for s in b.net.substations:
        if s not in b.analysis.nodes:
            continue
        uid, name = b.net.region(s, level)
        if uid is None:
            uid, name = "unassigned", "Unassigned"
        n = b.analysis.nodes[s]
        g = groups.setdefault(uid, {"id": uid, "name": name, "level": level, "input_kwh": 0.0, "billed_kwh": 0.0, "technical_kwh": 0.0,
                                    "billed_known": True, "tech_known": True, "substations": []})
        g["input_kwh"] += n.input_kwh
        g["substations"].append(s)
        if n.billed_kwh is None:
            g["billed_known"] = False
        else:
            g["billed_kwh"] += n.billed_kwh
        if n.technical_cum_kwh is None:
            g["tech_known"] = False
        else:
            g["technical_kwh"] += n.technical_cum_kwh
    out = []
    cfgw, cfgc = b.cfg.thresholds["network"]
    for g in groups.values():
        i = g["input_kwh"]
        row = {"id": g["id"], "name": g["name"], "level": level, "n_substations": len(g["substations"]), "input_kwh": i,
               "billed_kwh": g["billed_kwh"] if g["billed_known"] else None, "technical_kwh": g["technical_kwh"] if g["tech_known"] else None}
        if g["billed_known"] and i > 0:
            tot = i - g["billed_kwh"]
            row.update(total_loss_kwh=tot, total_loss_pct=tot / i * 100, atc_loss_pct=(1 - g["billed_kwh"] / i) * 100)
            if g["tech_known"]:
                row.update(technical_pct=g["technical_kwh"] / i * 100, commercial_kwh=tot - g["technical_kwh"], commercial_pct=(tot - g["technical_kwh"]) / i * 100)
            row["severity"] = "critical" if row["total_loss_pct"] >= cfgc else "warning" if row["total_loss_pct"] >= cfgw else "normal"
        else:
            row["severity"] = "unknown"
        row["data_class"] = DATA_CLASS
        out.append(row)
    out.sort(key=lambda r: -(r.get("total_loss_pct") or -1))
    return out


def subtree_root(b: LossBundle, scope: Optional[str]) -> tuple[EnergyNode, dict]:
    """EnergyNode root for a scope string (network | region:ID | zone:ID | circle:ID | division:ID | substation:ID | feeder:ID)."""
    sc = scope_assets(b.net, scope)
    if sc["kind"] == "network":
        return b.root, sc
    if sc["kind"] == "feeder":
        n = b.nodes.get(sc["feeder"])
        if n is None:
            raise KeyError(sc["feeder"])
        return n, sc
    kids = [b.nodes[s] for s in sc["substations"] if s in b.nodes]
    if not kids:
        raise KeyError(scope)
    if sc["kind"] == "substation":
        return kids[0], sc
    r = EnergyNode(id=f"{sc['kind']}:{sc['id']}", level="network", name=sc["name"], input_kwh=float(sum(k.input_kwh for k in kids)), children=kids)
    return r, sc


def sankey_for(b: LossBundle, scope: Optional[str], depth: Optional[int] = None) -> dict:
    root, sc = subtree_root(b, scope)
    ana = b.analysis if root is b.root or root.id in b.analysis.nodes else analyze_energy_balance(root, b.cfg)
    if root.id not in b.analysis.nodes:  # synthetic zone/circle root
        ana = analyze_energy_balance(root, b.cfg)
    if depth is None:
        depth = {"network": 1, "region": 2, "zone": 2, "circle": 2, "division": 2, "substation": 2, "feeder": 1}.get(sc["kind"], 1)
    sk = build_sankey(root, ana, max_depth=depth)
    sk["scope"] = {"kind": sc["kind"], "id": sc["id"], "name": sc["name"]}
    sk["depth"] = depth
    sk["balance_violations"] = sankey_balance_check(sk)
    sk["window"] = b.window.to_dict()
    return sk


def trend(b: LossBundle, bucket: str = "auto") -> dict:
    h = b.hourly
    hs = h["hour_starts"]
    if bucket == "auto":
        bucket = "day" if len(hs) > 72 else "hour"
    idx = pd.DatetimeIndex([pd.Timestamp(x) for x in hs])
    df = pd.DataFrame({"input": h["input"], "feeder_in": h["feeder_in"], "dt_in": h["dt_in"], "delivered": h["delivered"],
                       "tech_ptr": h["tech_ptr"], "tech_line": h["tech_line"], "tech_dt": h["tech_dt"]}, index=idx)
    if bucket == "day":
        df = df.groupby(df.index.tz_convert(IST).date).sum()
        labels = [str(d) for d in df.index]
    else:
        labels = [t.isoformat() for t in df.index]
    pts = []
    for lab, r in zip(labels, df.itertuples()):
        inp = r.input
        ptr = inp - r.feeder_in
        line = r.feeder_in - r.dt_in
        lt = r.dt_in - r.delivered
        total = inp - r.delivered
        pts.append({"t": lab, "input_kwh": inp, "delivered_kwh": r.delivered, "loss_kwh": total, "loss_pct": (total / inp * 100) if inp > 0 else None,
                    "ptr_stage_kwh": ptr, "ht_line_stage_kwh": line, "dt_lt_stage_kwh": lt,
                    "technical_est_kwh": r.tech_ptr + r.tech_line + r.tech_dt,
                    "technical_est_pct": ((r.tech_ptr + r.tech_line + r.tech_dt) / inp * 100) if inp > 0 else None})
    return {"bucket": bucket, "points": pts, "assets_included": h["n"], "data_class": DATA_CLASS,
            "note": "loss = grid-side input minus AMI-delivered energy of the same assets (before billing pro-rating); technical_est from nameplate/I2R.",
            "window": b.window.to_dict()}


def load_factor(db: Session, b: LossBundle, scope: Optional[str]) -> dict:
    """Load factor and loss-load factor of the scope's hourly demand over the window (RFP: from RMS load-duration data)."""
    sc = scope_assets(b.net, scope)
    if sc["kind"] == "feeder":
        ids, typ = [sc["feeder"]], "feeder"
    else:
        ids, typ = list(sc["substations"]), "substation"
    hs = W.hourly_stats(db, (typ,), b.window.t0, b.window.t1, asset_ids=ids)
    if hs.empty:
        return {"scope": {"kind": sc["kind"], "id": sc["id"], "name": sc["name"]}, "error": "no demand data in the window"}
    series = hs.groupby("h")["p_kw"].sum().sort_index()
    m = load_profile_metrics(series)
    m.pop("data_class", None)
    return {"scope": {"kind": sc["kind"], "id": sc["id"], "name": sc["name"]}, "window": b.window.to_dict(), "hours": int(len(series)),
            "metrics": m, "series": [{"t": t.isoformat(), "p_kw": float(v)} for t, v in series.items()], "data_class": DATA_CLASS,
            "note": "Computed over the selected window only; an annual load factor needs a year of RMS data."}
