"""Scenario comparison with impact analysis and indicative cost estimates (RFP: 'impact analysis, load flow changes, cost estimates')."""
from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional, Sequence

from ..limits import Limits
from ..loadflow import PFOptions, compare_cases, run_ac_powerflow
from ..network_model import NetworkModel
from .modifications import WhatIfOutcome, apply_modifications

# Indicative unit costs (INR) - placeholders, fully overridable through ``cost_table``; NOT utility-approved rates.
DEFAULT_COSTS_INR: Dict[str, float] = {
    "capacitor_per_mvar": 1_500_000.0,
    "line_per_km": 1_200_000.0,
    "conductor_upgrade_per_km": 900_000.0,
    "dt_per_kva": 5_000.0,
    "solar_per_mw": 45_000_000.0,
    "bess_per_mw": 90_000_000.0,
    "transformer_upgrade_per_kva_distribution": 4_500.0,
    "transformer_upgrade_per_kva_power": 3_000.0,
    "switch_operation": 5_000.0,
    "tap_change": 0.0,
}


def estimate_cost(diff: Sequence[Mapping[str, Any]], cost_table: Optional[Mapping[str, float]] = None) -> Dict[str, Any]:
    """Capex estimate from a ``WhatIfOutcome.diff`` (only proposed/added or upgraded assets and switching count)."""
    c = dict(DEFAULT_COSTS_INR)
    if cost_table:
        c.update(cost_table)
    items: List[Dict[str, Any]] = []

    def add(desc: str, amount: float, ref: str):
        items.append({"item": desc, "element": ref, "cost_inr": round(amount, 2)})

    for d in diff:
        op, kind = d.get("op"), d.get("kind")
        if op == "add_capacitor":
            add("capacitor bank", c["capacitor_per_mvar"] * d["capex_basis"]["mvar"], d["id"])
        elif op == "add_line" or (op == "add_dt" and kind == "line"):
            add("new line section", c["line_per_km"] * (d.get("length_km") or 0.0), d["id"])
        elif op == "add_dt" and kind == "trafo":
            add("new distribution transformer", c["dt_per_kva"] * d["capex_basis"]["kva"], d["id"])
        elif op == "change_conductor":
            add("conductor upgrade", c["conductor_upgrade_per_km"] * (d.get("length_km") or 0.0), d["id"])
        elif op == "add_der":
            mw = d["after"]["p_mw"]
            key = "bess_per_mw" if d["after"].get("kind") == "bess" else "solar_per_mw"
            add(f"{d['after'].get('kind', 'solar')} installation", c[key] * mw, d["id"])
        elif op == "set_transformer_rating":
            kind_t = d["capex_basis"].get("kind", "distribution")
            old = d["before"]["sn_mva"] * 1000.0
            new = d["capex_basis"]["kva"]
            add("transformer capacity upgrade", c[f"transformer_upgrade_per_kva_{kind_t}"] * max(new - old, 0.0), d["id"])
        elif op == "set_switch":
            add("switching operation", c["switch_operation"], d["id"])
        elif op == "set_tap":
            add("tap change", c["tap_change"], d["id"])
    return {"currency": "INR", "items": items, "capex_inr": round(sum(i["cost_inr"] for i in items), 2),
            "note": "indicative unit costs; override with cost_table"}


def compare_results(
    base: Dict[str, Any],
    scenario: Dict[str, Any],
    diff: Optional[Sequence[Mapping[str, Any]]] = None,
    *,
    energy_price_inr_per_kwh: float = 7.0,
    loss_load_factor: float = 0.35,
    hours_per_year: float = 8760.0,
    cost_table: Optional[Mapping[str, float]] = None,
    labels: Sequence[str] = ("base", "scenario"),
) -> Dict[str, Any]:
    """
    Compare two load-flow results and derive the planning impact:
      * annual energy-loss change (MWh) = delta P_loss x hours x loss-load-factor, valued at ``energy_price``
      * minimum-voltage / maximum-loading changes, violations resolved / created
      * capex from the modification diff and a simple payback if losses decrease
    """
    cmp_ = compare_cases(base, scenario, tuple(labels))  # type: ignore[arg-type]
    if not cmp_.get("comparable"):
        return {"data_class": "calculated", "comparison": cmp_, "impact": None, "cost": None}
    s0, s1 = base["summary"], scenario["summary"]
    d_loss = cmp_["losses"]["delta_mw"]
    d_mwh = d_loss * hours_per_year * loss_load_factor
    saving_inr = -d_mwh * 1000.0 * energy_price_inr_per_kwh
    impact = {
        "loss_delta_mw": d_loss, "loss_delta_pct": cmp_["losses"]["delta_pct"],
        "annual_loss_energy_delta_mwh": d_mwh, "annual_loss_value_change_inr": -saving_inr,
        "annual_saving_inr": saving_inr,
        "min_voltage_delta_pu": None if None in (s0["min_vm_pu"], s1["min_vm_pu"]) else s1["min_vm_pu"] - s0["min_vm_pu"],
        "max_voltage_delta_pu": None if None in (s0["max_vm_pu"], s1["max_vm_pu"]) else s1["max_vm_pu"] - s0["max_vm_pu"],
        "max_line_loading_delta_pct": None if None in (s0["max_line_loading_pct"], s1["max_line_loading_pct"]) else s1["max_line_loading_pct"] - s0["max_line_loading_pct"],
        "max_trafo_loading_delta_pct": None if None in (s0["max_trafo_loading_pct"], s1["max_trafo_loading_pct"]) else s1["max_trafo_loading_pct"] - s0["max_trafo_loading_pct"],
        "violations_resolved": len(cmp_["violations"]["resolved"]), "violations_created": len(cmp_["violations"]["new"]),
        "unserved_load_delta_mw": s1["unserved_load_mw"] - s0["unserved_load_mw"],
        "assumptions": {"energy_price_inr_per_kwh": energy_price_inr_per_kwh, "loss_load_factor": loss_load_factor,
                        "hours_per_year": hours_per_year},
    }
    cost = estimate_cost(diff, cost_table) if diff is not None else None
    if cost is not None:
        cost["simple_payback_years"] = (cost["capex_inr"] / saving_inr) if saving_inr > 0 and cost["capex_inr"] > 0 else None
    return {"data_class": "calculated", "comparison": cmp_, "impact": impact, "cost": cost}


def run_whatif(
    model: NetworkModel,
    mods: Sequence[Mapping[str, Any]],
    options: Optional[PFOptions] = None,
    limits: Optional[Limits] = None,
    **compare_kw: Any,
) -> Dict[str, Any]:
    """apply modifications -> run load flow on both models -> compare.  Convenience wrapper for the API layer."""
    outcome: WhatIfOutcome = apply_modifications(model, mods)
    base = run_ac_powerflow(model, options, limits)
    scen = run_ac_powerflow(outcome.model, options, limits)
    res = compare_results(base, scen, outcome.diff, **compare_kw)
    return {**res, "base": base, "scenario": scen, "diff": outcome.diff, "proposed": outcome.proposed,
            "warnings": outcome.warnings, "scenario_model": outcome.model.to_dict()}
