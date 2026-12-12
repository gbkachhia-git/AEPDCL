"""SCADA-style threshold alarm rules (simulator side). Data driven; evaluated vectorised for live ticks and history."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

SEV = {1: "warning", 2: "major", 3: "critical"}
SEV_NUM = {v: k for k, v in SEV.items()}


@dataclass(frozen=True)
class Rule:
    type: str
    atype: str
    key: str
    direction: str             # "hi" | "lo"
    thr: tuple                 # (warn_key, major_key, critical_key) config keys or None
    unit: str
    gate_key: str | None = None
    gate_min: float = 0.0
    hyst: float = 0.015
    label: str = ""


RULES: list[Rule] = [
    Rule("overload", "distribution_transformer", "loading_pct", "hi", ("alarm_loading_warn_pct", "alarm_loading_major_pct", "alarm_loading_critical_pct"), "%", label="DT loading"),
    Rule("overload", "power_transformer", "loading_pct", "hi", ("alarm_loading_warn_pct", "alarm_loading_major_pct", "alarm_loading_critical_pct"), "%", label="PTR loading"),
    Rule("overload", "feeder", "loading_pct", "hi", ("alarm_loading_warn_pct", "alarm_loading_major_pct", "alarm_loading_critical_pct"), "%", label="Feeder loading"),
    Rule("undervoltage", "feeder", "v_pu", "lo", ("alarm_v_low_pu", None, "alarm_v_low_critical_pu"), "pu", "v_pu", 0.3, 0.004, "Feeder head voltage"),
    Rule("overvoltage", "feeder", "v_pu", "hi", ("alarm_v_high_pu", None, "alarm_v_high_critical_pu"), "pu", "v_pu", 0.3, 0.004, "Feeder head voltage"),
    Rule("undervoltage", "substation", "v_pu", "lo", ("alarm_v_low_pu", None, "alarm_v_low_critical_pu"), "pu", "v_pu", 0.3, 0.004, "11 kV bus voltage"),
    Rule("overvoltage", "substation", "v_pu", "hi", ("alarm_v_high_pu", None, "alarm_v_high_critical_pu"), "pu", "v_pu", 0.3, 0.004, "11 kV bus voltage"),
    Rule("undervoltage", "distribution_transformer", "v_pu", "lo", (None, "alarm_dt_v_low_pu", None), "pu", "v_pu", 0.3, 0.004, "DT LV voltage"),
    Rule("overvoltage", "distribution_transformer", "v_pu", "hi", (None, "alarm_dt_v_high_pu", None), "pu", "v_pu", 0.3, 0.004, "DT LV voltage"),
    Rule("high_temperature", "distribution_transformer", "temp_c", "hi", ("alarm_dt_temp_warn_c", "alarm_dt_temp_major_c", None), "°C", hyst=0.02, label="DT oil temperature"),
    Rule("high_temperature", "power_transformer", "temp_c", "hi", ("alarm_ptr_temp_warn_c", "alarm_ptr_temp_major_c", None), "°C", hyst=0.02, label="PTR oil temperature"),
    Rule("power_factor", "feeder", "pf", "lo", ("alarm_pf_min", None, None), "", "p_kw", 300.0, 0.01, "Feeder power factor"),
    Rule("power_factor", "substation", "pf", "lo", ("alarm_pf_min", None, None), "", "p_kw", 1500.0, 0.01, "Substation power factor"),
    Rule("abnormal_losses", "feeder", "loss_pct", "hi", ("alarm_loss_warn_pct", None, None), "%", "p_kw", 300.0, 0.05, "Feeder technical loss"),
]


def thresholds(rule: Rule, cfg: dict) -> list[tuple[int, float]]:
    out = []
    for lvl, k in enumerate(rule.thr, start=1):
        if k and cfg.get(k) is not None:
            out.append((lvl, float(cfg[k])))
    return out


def levels(rule: Rule, cfg: dict, val: np.ndarray, gate: np.ndarray | None, relax: float = 0.0) -> np.ndarray:
    """Alarm level (0..3) per element; `relax` shifts thresholds toward the normal side (hysteresis on clear)."""
    lv = np.zeros(val.shape, dtype=np.int8)
    for lvl, thr in thresholds(rule, cfg):
        if rule.direction == "hi":
            cond = val >= thr * (1.0 - relax)
        else:
            cond = val <= thr * (1.0 + relax)
        lv = np.where(cond, np.maximum(lv, lvl), lv).astype(np.int8)
    if gate is not None:
        lv = np.where(gate, lv, 0).astype(np.int8)
    return lv


def rule_values(rule: Rule, blk: dict[str, np.ndarray]) -> tuple[np.ndarray | None, np.ndarray | None]:
    """(value, gate) arrays for a rule from a result block (any leading dims)."""
    if rule.key == "loss_pct":
        p, l = blk.get("p_kw"), blk.get("loss_kw")
        if p is None or l is None:
            return None, None
        val = np.where(p > 100.0, l / np.maximum(p, 1e-9) * 100.0, 0.0)
    else:
        val = blk.get(rule.key)
        if val is None:
            return None, None
    gate = None
    if rule.gate_key:
        gk = blk.get(rule.gate_key)
        gate = (gk >= rule.gate_min) if gk is not None else None
    return val, gate


def message(rule: Rule, aid: str, val: float, thr: float | None, level: int) -> str:
    comp = ">=" if rule.direction == "hi" else "<="
    thr_s = "" if thr is None else f" (threshold {comp} {thr:g}{rule.unit})"
    return f"{rule.label or rule.type} {val:.3f}{rule.unit} on {aid}{thr_s}"


def threshold_for(rule: Rule, cfg: dict, level: int) -> float | None:
    k = rule.thr[level - 1]
    return float(cfg[k]) if k and cfg.get(k) is not None else None
