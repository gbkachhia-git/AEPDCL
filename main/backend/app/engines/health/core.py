"""Transformer health index (distribution & power transformers).

Components (score 0-100, 100 = healthy) and default weights:

  thermal_ageing 0.30   equivalent ageing factor FEQA from the IEEE C57.91 hot-spot model
  loading_stress 0.20   peak loading, share of time above 100 % and above 80 %
  temperature    0.15   peak and time-over-limit of measured oil/winding temperature (or estimated hot-spot)
  age            0.15   age relative to design life
  reliability    0.10   outages / faults in the last 12 months
  tap_changer    0.10   OLTC operations per day (power transformers with the counter available)

Only components with data are scored; weights are renormalised and ``data_completeness`` reports the
share of nominal weight that was available.  Health score = weighted mean.  Risk class (configurable):
low >= 80, medium >= 60, high >= 40, critical < 40.  Safety override: any single component < 25 forces
at least ``high`` (one catastrophic dimension must not be averaged away).

Thermal model (IEEE Std C57.91, thermally-upgraded paper, 65 degC average winding rise):
  FAA = exp(15000/383 - 15000/(theta_H + 273))   (FAA = 1 at 110 degC hot-spot)
  steady state:  theta_TO = theta_A + dTO_R * ((K^2 R + 1)/(R + 1))^n ;  theta_H = theta_TO + dH_R * K^(2m)
  optional first-order lag of the top-oil rise (time constant ``tau_to_h``) for hourly data.
  FEQA = sum(FAA * dt) / sum(dt) ;  loss of life [h] = FEQA * period [h] ;  % of normal insulation life = LOL / 180 000 h.
A measured winding/hot-spot temperature, when supplied, replaces the model; a measured top-oil temperature
replaces the modelled top-oil and the hot-spot gradient is added on top.

The remaining-life figure is INDICATIVE only: nominal remaining design life divided by max(1, FEQA)
observed in the analysed window.  It is not a condition-based (DGA / furan / DP) life assessment.
Result label: ``data_class == "calculated"``.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Optional, Union

import numpy as np
import pandas as pd


@dataclass
class ThermalParams:
    delta_theta_to_rated: float = 55.0   # top-oil rise over ambient at rated load [K]
    delta_theta_h_rated: float = 25.0    # hot-spot rise over top-oil at rated load [K]
    loss_ratio_R: float = 4.5            # load loss at rated / no-load loss
    n: float = 0.8                       # oil exponent
    m: float = 0.8                       # winding exponent
    tau_to_h: float = 3.0                # top-oil time constant [h]; 0 -> steady state per sample
    default_ambient_c: float = 30.0
    normal_life_h: float = 180_000.0
    ref_hot_spot_c: float = 110.0
    b: float = 15_000.0


@dataclass
class HealthConfig:
    weights: dict = field(default_factory=lambda: {
        "thermal_ageing": 0.30, "loading_stress": 0.20, "temperature": 0.15, "age": 0.15, "reliability": 0.10, "tap_changer": 0.10})
    loading_warn_pct: float = 80.0
    loading_high_pct: float = 90.0
    loading_overload_pct: float = 100.0
    temp_warn_c: float = 85.0
    temp_critical_c: float = 95.0
    risk_thresholds: dict = field(default_factory=lambda: {"low": 80.0, "medium": 60.0, "high": 40.0})
    override_component_below: float = 25.0
    tap_ops_per_day_warn: float = 40.0
    design_life_years: dict = field(default_factory=lambda: {"distribution": 25.0, "power": 35.0})
    thermal: ThermalParams = field(default_factory=ThermalParams)


@dataclass
class TransformerHealthInput:
    asset_id: str
    rated_kva: float
    age_years: float
    kind: str = "distribution"             # distribution | power
    name: Optional[str] = None
    design_life_years: Optional[float] = None
    loading_pct: Optional[pd.Series] = None
    oil_temp_c: Optional[pd.Series] = None
    winding_temp_c: Optional[pd.Series] = None
    ambient_c: Optional[Union[pd.Series, float]] = None
    tap_changer_operations: Optional[int] = None   # operations within the observation window
    outage_count_12m: Optional[int] = None
    fault_count_12m: Optional[int] = None
    criticality: float = 1.0               # ranking multiplier (e.g. consumers served / importance)
    consumers_affected: Optional[int] = None


@dataclass
class HealthComponent:
    name: str
    score: float
    weight: float
    metrics: dict
    detail: str

    def to_dict(self) -> dict:
        return dict(self.__dict__)


@dataclass
class HealthResult:
    asset_id: str
    name: Optional[str]
    score: float
    risk_class: str
    components: list
    drivers: list
    recommendations: list
    data_completeness_pct: float
    feqa: Optional[float]
    loss_of_life_pct_of_normal: Optional[float]
    remaining_life: dict
    criticality: float
    consumers_affected: Optional[int]
    warnings: list
    data_class: str = "calculated"

    def to_dict(self) -> dict:
        d = dict(self.__dict__)
        d["components"] = [c.to_dict() for c in self.components]
        return d


# ---------------------------------------------------------------------------- thermal model
def faa(hot_spot_c: Union[float, np.ndarray], p: Optional[ThermalParams] = None):
    """IEEE C57.91 aging acceleration factor."""
    p = p or ThermalParams()
    return np.exp(p.b / (p.ref_hot_spot_c + 273.0) - p.b / (np.asarray(hot_spot_c, dtype=float) + 273.0))


def steady_state_hot_spot(k_pu: Union[float, np.ndarray], ambient_c: Union[float, np.ndarray], p: Optional[ThermalParams] = None):
    """(top_oil_c, hot_spot_c) at constant per-unit load ``k_pu``."""
    p = p or ThermalParams()
    k = np.asarray(k_pu, dtype=float)
    d_to = p.delta_theta_to_rated * ((k ** 2 * p.loss_ratio_R + 1) / (p.loss_ratio_R + 1)) ** p.n
    d_h = p.delta_theta_h_rated * np.power(np.clip(k, 0, None), 2 * p.m)
    top = np.asarray(ambient_c, dtype=float) + d_to
    return top, top + d_h


def hot_spot_series(loading_pct: pd.Series, ambient_c: Union[pd.Series, float, None] = None, p: Optional[ThermalParams] = None) -> pd.DataFrame:
    """Hot-spot / top-oil trajectory from a loading series (hourly or finer), with first-order oil lag."""
    p = p or ThermalParams()
    s = loading_pct.astype(float).dropna().sort_index()
    k = (s / 100.0).values
    if isinstance(ambient_c, pd.Series):
        amb = ambient_c.astype(float).reindex(s.index).interpolate(limit_direction="both").fillna(p.default_ambient_c).values
    else:
        amb = np.full(len(s), p.default_ambient_c if ambient_c is None else float(ambient_c))
    d_to_ss = p.delta_theta_to_rated * ((k ** 2 * p.loss_ratio_R + 1) / (p.loss_ratio_R + 1)) ** p.n
    d_to = d_to_ss.copy()
    if p.tau_to_h > 0 and len(s) > 1:
        dt_h = _dt_hours(s.index)
        for i in range(1, len(d_to)):
            a = 1 - math.exp(-max(dt_h[i - 1], 1e-6) / p.tau_to_h)
            d_to[i] = d_to[i - 1] + (d_to_ss[i] - d_to[i - 1]) * a
    d_h = p.delta_theta_h_rated * np.power(np.clip(k, 0, None), 2 * p.m)
    top = amb + d_to
    return pd.DataFrame({"top_oil_c": top, "hot_spot_c": top + d_h, "ambient_c": amb, "loading_pu": k}, index=s.index)


def _dt_hours(index: pd.DatetimeIndex) -> np.ndarray:
    if len(index) < 2:
        return np.ones(len(index))
    # unit-independent (pandas >= 3 stores datetimes in us/s units, not always ns)
    utc = index.tz_convert(None) if index.tz is not None else index
    d = np.diff(utc.to_numpy().astype("datetime64[ns]")) / np.timedelta64(1, "h")
    return np.append(d, np.median(d))


def feqa(hot_spot: pd.Series, p: Optional[ThermalParams] = None) -> dict:
    """Equivalent aging factor over a hot-spot temperature series (time-weighted)."""
    p = p or ThermalParams()
    dt = _dt_hours(hot_spot.index)
    f = faa(hot_spot.values, p)
    total_h = float(dt.sum())
    feq = float((f * dt).sum() / total_h) if total_h else float("nan")
    lol_h = feq * total_h
    return {"feqa": feq, "period_h": total_h, "loss_of_life_h": lol_h, "loss_of_life_pct_of_normal": lol_h / p.normal_life_h * 100,
            "max_faa": float(f.max()), "hours_hot_spot_above_110c": float(dt[hot_spot.values > 110].sum())}


# ---------------------------------------------------------------------------- scoring
def _interp(x: float, xs: list, ys: list) -> float:
    return float(np.interp(x, xs, ys))


def _share(mask: np.ndarray, dt: np.ndarray) -> float:
    tot = dt.sum()
    return float(dt[mask].sum() / tot) if tot else 0.0


def assess_transformer(inp: TransformerHealthInput, config: Optional[HealthConfig] = None) -> HealthResult:
    """Compute the health index for one transformer. See module docstring for method."""
    cfg = config or HealthConfig()
    p = cfg.thermal
    warns: list[str] = []
    comps: list[HealthComponent] = []
    design_life = inp.design_life_years or cfg.design_life_years.get(inp.kind, 25.0)
    w = cfg.weights
    feq_info: Optional[dict] = None
    hs: Optional[pd.Series] = None
    hs_source = ""

    # --- hot-spot trajectory (measured > oil-based > loading model)
    traj = None
    if inp.loading_pct is not None and len(inp.loading_pct.dropna()) > 1:
        traj = hot_spot_series(inp.loading_pct, inp.ambient_c, p)
    if inp.winding_temp_c is not None and len(inp.winding_temp_c.dropna()) > 1:
        hs, hs_source = inp.winding_temp_c.astype(float).dropna().sort_index(), "measured winding/hot-spot temperature"
    elif inp.oil_temp_c is not None and len(inp.oil_temp_c.dropna()) > 1:
        oil = inp.oil_temp_c.astype(float).dropna().sort_index()
        if traj is not None:
            grad = (traj["hot_spot_c"] - traj["top_oil_c"]).reindex(oil.index, method="nearest")
            hs = oil + grad
            hs_source = "measured top-oil + modelled hot-spot gradient"
        else:
            hs = oil + p.delta_theta_h_rated
            hs_source = "measured top-oil + rated hot-spot gradient (loading unknown)"
    elif traj is not None:
        hs, hs_source = traj["hot_spot_c"], "IEEE C57.91 model from loading and ambient"
        if inp.ambient_c is None:
            warns.append(f"ambient temperature unknown - assumed {p.default_ambient_c:.0f} degC")

    # --- 1 thermal ageing
    if hs is not None:
        feq_info = feqa(hs, p)
        f = feq_info["feqa"]
        sc = float(np.clip(100 - 25 * math.log2(max(f, 1.0)), 0, 100))
        comps.append(HealthComponent("thermal_ageing", round(sc, 1), w["thermal_ageing"],
                                     {"feqa": round(f, 4), "max_faa": round(feq_info["max_faa"], 3), "peak_hot_spot_c": round(float(hs.max()), 1),
                                      "hours_hot_spot_above_110c": round(feq_info["hours_hot_spot_above_110c"], 1),
                                      "loss_of_life_pct_of_normal_in_window": round(feq_info["loss_of_life_pct_of_normal"], 4), "source": hs_source},
                                     f"Insulation ageing runs at {f:.2f}x normal rate (peak hot-spot {hs.max():.0f} degC; {hs_source})"))

    # --- 2 loading stress
    if inp.loading_pct is not None and len(inp.loading_pct.dropna()):
        ls = inp.loading_pct.astype(float).dropna().sort_index()
        dt = _dt_hours(ls.index)
        peak = float(ls.max())
        f100 = _share(ls.values > cfg.loading_overload_pct, dt)
        f80 = _share(ls.values > cfg.loading_warn_pct, dt)
        pen = min(40.0, max(0.0, peak - cfg.loading_warn_pct) * 1.0) + min(40.0, f100 * 100 * 3.0) + min(20.0, f80 * 100 * 0.5)
        comps.append(HealthComponent("loading_stress", round(max(0.0, 100 - pen), 1), w["loading_stress"],
                                     {"peak_loading_pct": round(peak, 1), "mean_loading_pct": round(float(ls.mean()), 1),
                                      "pct_time_above_100": round(f100 * 100, 1), "pct_time_above_80": round(f80 * 100, 1),
                                      "overload_hours": round(float(dt[ls.values > cfg.loading_overload_pct].sum()), 1)},
                                     f"Peak loading {peak:.0f}%, above 100% for {f100 * 100:.1f}% and above {cfg.loading_warn_pct:.0f}% for {f80 * 100:.1f}% of the time"))

    # --- 3 temperature
    tser = None
    t_src = ""
    if inp.oil_temp_c is not None and len(inp.oil_temp_c.dropna()):
        tser, t_src = inp.oil_temp_c.astype(float).dropna().sort_index(), "measured oil temperature"
    elif traj is not None:
        tser, t_src = traj["top_oil_c"], "modelled top-oil temperature"
    if tser is not None:
        dt = _dt_hours(tser.index)
        tmax = float(tser.max())
        f_warn = _share(tser.values > cfg.temp_warn_c, dt)
        peak_sc = _interp(tmax, [cfg.temp_warn_c - 20, cfg.temp_warn_c, cfg.temp_critical_c, cfg.temp_critical_c + 10], [100, 60, 20, 0])
        time_sc = 100 - min(100.0, 400.0 * f_warn)
        comps.append(HealthComponent("temperature", round(0.6 * peak_sc + 0.4 * time_sc, 1), w["temperature"],
                                     {"max_temp_c": round(tmax, 1), "mean_temp_c": round(float(tser.mean()), 1), "pct_time_above_warn": round(f_warn * 100, 1),
                                      "warn_c": cfg.temp_warn_c, "critical_c": cfg.temp_critical_c, "source": t_src},
                                     f"{t_src.capitalize()} peaked at {tmax:.0f} degC (warn {cfg.temp_warn_c:.0f}, critical {cfg.temp_critical_c:.0f}); {f_warn * 100:.1f}% of time above warn"))

    # --- 4 age
    if inp.age_years is not None:
        r = inp.age_years / design_life
        sc = _interp(r, [0.0, 0.5, 1.0, 1.5], [100, 100, 40, 0])
        comps.append(HealthComponent("age", round(sc, 1), w["age"], {"age_years": inp.age_years, "design_life_years": design_life, "age_ratio": round(r, 3)},
                                     f"{inp.age_years:.0f} years old = {r * 100:.0f}% of the {design_life:.0f}-year design life"))

    # --- 5 reliability
    if inp.outage_count_12m is not None or inp.fault_count_12m is not None:
        o, fl = inp.outage_count_12m or 0, inp.fault_count_12m or 0
        sc = 100 - min(100.0, 12.0 * o + 30.0 * fl)
        comps.append(HealthComponent("reliability", round(sc, 1), w["reliability"], {"outages_12m": o, "faults_12m": fl},
                                     f"{o} outage(s) and {fl} fault(s) in the last 12 months"))

    # --- 6 tap changer
    if inp.tap_changer_operations is not None and inp.kind == "power":
        days = (traj.index[-1] - traj.index[0]).total_seconds() / 86400 if traj is not None and len(traj) > 1 else (
            (hs.index[-1] - hs.index[0]).total_seconds() / 86400 if hs is not None and len(hs) > 1 else None)
        if days and days > 0:
            per_day = inp.tap_changer_operations / days
            sc = 100 - min(100.0, 100.0 * per_day / (2 * cfg.tap_ops_per_day_warn))
            comps.append(HealthComponent("tap_changer", round(sc, 1), w["tap_changer"], {"operations": inp.tap_changer_operations, "operations_per_day": round(per_day, 1), "warn_per_day": cfg.tap_ops_per_day_warn},
                                         f"OLTC operated {per_day:.0f} times/day (warn {cfg.tap_ops_per_day_warn:.0f})"))
        else:
            warns.append("tap-changer operations supplied but observation window unknown - component skipped")

    if not comps:
        raise ValueError("no usable health inputs (need at least age, loading, temperature or event history)")

    tot_w = sum(c.weight for c in comps)
    nominal_w = sum(v for k, v in w.items() if (k != "tap_changer" or inp.kind == "power"))
    for c in comps:
        c.weight = round(c.weight / tot_w, 4)
    score = float(sum(c.score * c.weight for c in comps))
    completeness = round(min(100.0, tot_w / nominal_w * 100), 1)
    th = cfg.risk_thresholds
    risk = "low" if score >= th["low"] else "medium" if score >= th["medium"] else "high" if score >= th["high"] else "critical"
    worst = min(comps, key=lambda c: c.score)
    if worst.score < cfg.override_component_below and risk in ("low", "medium"):
        risk = "high"
        warns.append(f"risk raised to 'high': component '{worst.name}' scored {worst.score:.0f} (< {cfg.override_component_below:.0f})")
    if completeness < 60:
        warns.append(f"only {completeness:.0f}% of the nominal health inputs were available - score has low confidence")

    drivers = []
    for c in sorted(comps, key=lambda c: c.weight * (100 - c.score), reverse=True):
        pen = c.weight * (100 - c.score)
        if pen >= 1.0:
            drivers.append({"component": c.name, "score": c.score, "weighted_penalty": round(pen, 1), "explanation": c.detail})
    drivers = drivers[:3]

    recs = []
    names = {d["component"] for d in drivers}
    comp_map = {c.name: c for c in comps}
    if "loading_stress" in names or ("loading_stress" in comp_map and comp_map["loading_stress"].score < 70):
        recs.append("Reduce loading: transfer load to a neighbouring DT/feeder or augment capacity; verify load balance across phases")
    if "thermal_ageing" in names or "temperature" in names:
        recs.append("Schedule oil sampling (DGA, moisture, BDV), check cooling/oil level and tap position; prioritise thermographic inspection")
    if "age" in names:
        recs.append("Plan replacement or refurbishment; include in the capital plan ranked by risk and consumers served")
    if "reliability" in names:
        recs.append("Investigate recurring outages/faults (protection settings, LV faults, connections) before re-energising at full load")
    if "tap_changer" in names:
        recs.append("Inspect OLTC contacts/diverter oil; review AVR dead-band to reduce operations")
    if not recs:
        recs.append("No action required; continue routine monitoring")

    nominal_remaining = max(0.0, design_life - inp.age_years)
    rate = max(1.0, feq_info["feqa"]) if feq_info else 1.0
    remaining = {
        "indicative": True,
        "years": round(nominal_remaining / rate, 1),
        "nominal_remaining_years": round(nominal_remaining, 1),
        "ageing_rate_applied": round(rate, 2),
        "confidence": "low" if feq_info is None else "medium",
        "data_class": "forecast",
        "basis": "nominal remaining design life / max(1, FEQA observed in the analysed window); NOT a DGA/furan/DP-based life assessment",
    }
    return HealthResult(
        asset_id=inp.asset_id, name=inp.name, score=round(score, 1), risk_class=risk, components=comps, drivers=drivers, recommendations=recs,
        data_completeness_pct=completeness, feqa=round(feq_info["feqa"], 4) if feq_info else None,
        loss_of_life_pct_of_normal=round(feq_info["loss_of_life_pct_of_normal"], 5) if feq_info else None, remaining_life=remaining,
        criticality=inp.criticality, consumers_affected=inp.consumers_affected, warnings=warns,
    )


_RISK_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3}


def rank_assets(results: list, *, use_criticality: bool = True) -> list[dict]:
    """Rank assessed transformers by maintenance priority (most urgent first).

    priority_index = (100 - score) * criticality; ties broken by risk class then score.
    Returns a list of dicts: rank, asset_id, score, risk_class, priority_index, top driver.
    """
    rows = []
    for r in results:
        crit = r.criticality if use_criticality else 1.0
        rows.append({"asset_id": r.asset_id, "name": r.name, "score": r.score, "risk_class": r.risk_class,
                     "priority_index": round((100 - r.score) * crit, 2), "criticality": crit, "consumers_affected": r.consumers_affected,
                     "top_driver": r.drivers[0]["explanation"] if r.drivers else None, "remaining_life_years_indicative": r.remaining_life["years"],
                     "data_completeness_pct": r.data_completeness_pct, "data_class": "calculated"})
    rows.sort(key=lambda d: (-d["priority_index"], _RISK_ORDER[d["risk_class"]], d["score"]))
    for i, d in enumerate(rows, 1):
        d["rank"] = i
    return rows
