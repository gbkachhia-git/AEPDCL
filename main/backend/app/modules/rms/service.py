"""Real-time RMS monitoring service (GRID-LF, M6). Everything here is ``data_class: measured`` (telemetry received from the simulator /
SCADA interface) — the only values computed here are classifications against the configurable thresholds and simple derived
quantities (phase unbalance, apparent power) which are labelled ``derived``."""
from __future__ import annotations

import math
from typing import Any, Optional

from app.core import settings_service as ss
from app.engines.limits import (Limits, classify_frequency, classify_loading, classify_pf, classify_temperature, classify_voltage,
                                colour_for, worst)
from app.engines.loadflow import current_unbalance_pct, voltage_unbalance_pct
from app.modules.loadflow.model_builder import limits_from_settings

DISPLAY_FIELDS = ["v_r", "v_y", "v_b", "v_ll_kv", "v_pu", "v_hv_kv", "i_r", "i_y", "i_b", "i_avg_a", "freq_hz", "p_kw", "q_kvar", "s_kva", "pf",
                  "energy_kwh", "energy_kvarh", "demand_kw", "thd_v_pct", "thd_i_pct", "loading_pct", "temp_c", "tap_pos"]
FIELD_META: dict[str, dict[str, str]] = {
    "v_r": {"label": "Voltage R", "unit": "V"}, "v_y": {"label": "Voltage Y", "unit": "V"}, "v_b": {"label": "Voltage B", "unit": "V"},
    "v_ll_kv": {"label": "Line-line voltage", "unit": "kV"}, "v_pu": {"label": "Voltage", "unit": "pu"}, "v_hv_kv": {"label": "HV-side voltage", "unit": "kV"},
    "i_r": {"label": "Current R", "unit": "A"}, "i_y": {"label": "Current Y", "unit": "A"}, "i_b": {"label": "Current B", "unit": "A"}, "i_avg_a": {"label": "Current (avg)", "unit": "A"},
    "freq_hz": {"label": "Frequency", "unit": "Hz"}, "p_kw": {"label": "Active power", "unit": "kW"}, "q_kvar": {"label": "Reactive power", "unit": "kVAr"},
    "s_kva": {"label": "Apparent power", "unit": "kVA"}, "pf": {"label": "Power factor", "unit": ""}, "energy_kwh": {"label": "Energy (active)", "unit": "kWh"},
    "energy_kvarh": {"label": "Energy (reactive)", "unit": "kvarh"}, "demand_kw": {"label": "Demand (15 min)", "unit": "kW"},
    "thd_v_pct": {"label": "THD voltage", "unit": "%"}, "thd_i_pct": {"label": "THD current", "unit": "%"}, "loading_pct": {"label": "Loading", "unit": "%"},
    "temp_c": {"label": "Oil temperature", "unit": "°C"}, "tap_pos": {"label": "Tap position", "unit": ""},
    "v_unbalance_pct": {"label": "Voltage unbalance", "unit": "%"}, "i_unbalance_pct": {"label": "Current unbalance", "unit": "%"},
}
LOAD_TYPES = {"feeder", "distribution_transformer", "power_transformer", "substation"}


def thd_limits() -> dict[str, float]:
    # IEEE 519 style defaults (5 % voltage THD below 69 kV; 8 % is the absolute maximum). Overridable via app_settings when present.
    return {"warn": float(ss.get_setting("threshold.thd_v.warn_pct", 5.0) or 5.0), "critical": float(ss.get_setting("threshold.thd_v.critical_pct", 8.0) or 8.0)}


def unbalance_limits() -> dict[str, float]:
    return {"warn": float(ss.get_setting("threshold.unbalance.warn_pct", 10.0) or 10.0), "critical": float(ss.get_setting("threshold.unbalance.critical_pct", 20.0) or 20.0)}


def _lvl(v: Optional[float], warn: float, crit: float) -> str:
    if v is None:
        return "unknown"
    return "critical" if v >= crit else ("warning" if v >= warn else "normal")


def derived(values: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    vr, vy, vb = (values.get(k) for k in ("v_r", "v_y", "v_b"))
    if None not in (vr, vy, vb) and (vr or 0) > 1:
        out["v_unbalance_pct"] = voltage_unbalance_pct(vr, vy, vb)
    ir, iy, ib = (values.get(k) for k in ("i_r", "i_y", "i_b"))
    if None not in (ir, iy, ib) and (ir or 0) > 0.01:
        out["i_unbalance_pct"] = current_unbalance_pct(ir, iy, ib)
    p, q = values.get("p_kw"), values.get("q_kvar")
    if p is not None and q is not None and values.get("s_kva") is None:
        out["s_kva"] = math.hypot(p, q)
    return out


def classify_values(values: dict[str, Any], asset_type: Optional[str], lim: Limits, *, rated_kw: Optional[float] = None) -> dict[str, str]:
    """Class (normal|warning|high|critical|unknown) per field that has a configured threshold."""
    d = {**values, **derived(values)}
    cl: dict[str, str] = {}
    if d.get("v_pu") is not None and (d["v_pu"] or 0) > 0.05:
        cl["v_pu"] = classify_voltage(d["v_pu"], lim)
        for k in ("v_r", "v_y", "v_b", "v_ll_kv"):
            if k in d and d[k] is not None:
                cl[k] = cl["v_pu"]
    elif d.get("v_pu") is not None:
        cl["v_pu"] = "de_energized"
    if d.get("loading_pct") is not None:
        cl["loading_pct"] = classify_loading(d["loading_pct"], lim)
    if d.get("freq_hz") is not None:
        cl["freq_hz"] = classify_frequency(d["freq_hz"], lim)
    if d.get("pf") is not None and (d.get("s_kva") or 0) > 0.05 * (rated_kw or 0) and asset_type in LOAD_TYPES:
        cl["pf"] = classify_pf(d["pf"], lim)
    if d.get("temp_c") is not None:
        cl["temp_c"] = classify_temperature(d["temp_c"], lim)
    t = thd_limits()
    if d.get("thd_v_pct") is not None:
        cl["thd_v_pct"] = _lvl(d["thd_v_pct"], t["warn"], t["critical"])
    u = unbalance_limits()
    for k in ("v_unbalance_pct", "i_unbalance_pct"):
        if d.get(k) is not None:
            cl[k] = _lvl(d[k], u["warn"], u["critical"]) if k == "i_unbalance_pct" else _lvl(d[k], 2.0, 3.0)  # IEC/EN 50160: 2 % voltage unbalance
    return cl


def row_view(item: dict[str, Any], lim: Limits, rated_kw: Optional[float] = None) -> dict[str, Any]:
    vals = {k: v for k, v in (item.get("values") or {}).items() if v is not None}
    classes = classify_values(vals, item.get("asset_type"), lim, rated_kw=rated_kw)
    if item.get("stale"):
        level = "no_comm"
    else:
        level = worst(*[c for c in classes.values() if c in ("normal", "warning", "high", "critical")] or ["normal"])
        if "de_energized" in classes.values():
            level = "de_energized"
    return {**item, "values": vals, "derived": derived(vals), "classes": classes, "level": level, "color": colour_for(level, lim), "data_class": "measured"}


def thresholds_payload(lim: Optional[Limits] = None) -> dict[str, Any]:
    lim = lim or limits_from_settings()
    return {"voltage_pu": {"normal": [lim.voltage_normal_low, lim.voltage_normal_high], "warning": [lim.voltage_warning_low, lim.voltage_warning_high]},
            "loading_pct": {"normal_max": lim.loading_normal_max, "warning_max": lim.loading_warning_max, "high_max": lim.loading_high_max},
            "frequency_hz": {"normal": [lim.frequency_low, lim.frequency_high], "critical": [lim.frequency_critical_low, lim.frequency_critical_high]},
            "pf_min": lim.pf_min, "temp_c": {"warn": lim.temp_warn_c, "critical": lim.temp_critical_c}, "thd_v_pct": thd_limits(),
            "unbalance_pct": {**unbalance_limits(), "voltage_warn": 2.0, "voltage_critical": 3.0}, "stale_after_s": lim.stale_after_s, "colours": lim.colours}


def bands_for(field: str, lim: Limits) -> list[dict[str, Any]]:
    """Horizontal limit lines for trend charts."""
    c = lim.colours
    if field == "v_pu":
        return [{"label": "normal low", "value": lim.voltage_normal_low, "color": c["normal"]}, {"label": "normal high", "value": lim.voltage_normal_high, "color": c["normal"]},
                {"label": "warning low", "value": lim.voltage_warning_low, "color": c["critical"]}, {"label": "warning high", "value": lim.voltage_warning_high, "color": c["critical"]}]
    if field == "loading_pct":
        return [{"label": "warning", "value": lim.loading_normal_max, "color": c["warning"]}, {"label": "high", "value": lim.loading_warning_max, "color": c["high"]},
                {"label": "overload", "value": lim.loading_high_max, "color": c["critical"]}]
    if field == "freq_hz":
        return [{"label": "low", "value": lim.frequency_low, "color": c["warning"]}, {"label": "high", "value": lim.frequency_high, "color": c["warning"]}]
    if field == "pf":
        return [{"label": "minimum", "value": lim.pf_min, "color": c["warning"]}]
    if field == "temp_c":
        return [{"label": "warning", "value": lim.temp_warn_c, "color": c["warning"]}, {"label": "critical", "value": lim.temp_critical_c, "color": c["critical"]}]
    if field == "thd_v_pct":
        t = thd_limits()
        return [{"label": "warning", "value": t["warn"], "color": c["warning"]}, {"label": "critical", "value": t["critical"], "color": c["critical"]}]
    return []
