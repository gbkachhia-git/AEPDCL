"""Energy-balance based loss analytics (technical vs commercial) with hotspot ranking and Sankey output.

Definitions (per node of the hierarchy network > substation > feeder > DT):
  stage loss        = input - output           output = sum of children's input (or the metered output if a leaf)
  cumulative loss   = input - billed           billed  = energy billed to the consumers served below the node
  technical (est.)  = line I^2R + transformer iron + copper (+ LT) for the node's own stage; cumulative = own + children's
  commercial        = cumulative loss - cumulative technical   (theft, metering/billing errors, unmetered use)
  AT&C loss %       = (1 - billing_efficiency * collection_efficiency) * 100 ; billing_efficiency = billed / input
Identity enforced: cumulative loss == technical + commercial (commercial may be negative when the technical
estimate exceeds the measured loss; it is then flagged as a data-quality issue, never silently clipped).

Technical estimators use physical formulas (see ``line_loss_kwh`` / ``transformer_loss_kwh``). Default transformer
no-load / load-loss values are INDICATIVE catalogue-order figures - replace with nameplate / test-report data.
Thresholds are configurable (``LossConfig``); defaults follow the platform settings
``threshold.loss.feeder_warn_pct=10`` / ``feeder_critical_pct=15``.
Result label: ``data_class == "calculated"``.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional, Sequence, Union

import numpy as np
import pandas as pd

SQRT3 = math.sqrt(3.0)


@dataclass
class LossConfig:
    # (warning %, critical %) of cumulative loss relative to node input
    thresholds: dict = field(default_factory=lambda: {
        "network": (10.0, 15.0), "substation": (4.0, 8.0), "feeder": (10.0, 15.0), "dt": (5.0, 8.0)})
    collection_efficiency: Optional[float] = None    # 0..1; None -> AT&C computed assuming 100 % collection (flagged)
    negative_commercial_tolerance_pct: float = 1.0   # more negative than this (of input) -> data-quality flag
    commercial_dominant_share: float = 0.6
    technical_dominant_share: float = 0.6
    min_input_kwh: float = 1.0


@dataclass
class EnergyNode:
    """One node of the energy-accounting tree. All energies in kWh for the same period."""
    id: str
    level: str                                   # network | substation | feeder | dt
    input_kwh: float
    name: Optional[str] = None
    output_kwh: Optional[float] = None           # metered energy leaving the node when it has no children (e.g. DT LV side)
    billed_kwh: Optional[float] = None           # billed energy of consumers served directly at this (leaf) node
    technical_loss_kwh: Optional[float] = None   # estimated technical loss of this node's own stage
    technical_breakdown: Optional[dict] = None   # {"line": kwh, "transformer_iron": kwh, "transformer_copper": kwh, "lt": kwh}
    children: list = field(default_factory=list)
    meta: dict = field(default_factory=dict)


@dataclass
class NodeLoss:
    id: str
    level: str
    name: Optional[str]
    input_kwh: float
    output_kwh: Optional[float]
    billed_kwh: Optional[float]
    stage_loss_kwh: Optional[float]
    stage_loss_pct: Optional[float]
    technical_own_kwh: Optional[float]
    technical_cum_kwh: Optional[float]
    technical_breakdown: dict
    cumulative_loss_kwh: Optional[float]
    cumulative_loss_pct: Optional[float]
    technical_loss_pct: Optional[float]
    commercial_loss_kwh: Optional[float]
    commercial_loss_pct: Optional[float]
    atc_loss_pct: Optional[float]
    severity: str
    suspected_cause: str
    flags: list
    evidence: str
    parent_id: Optional[str] = None
    data_class: str = "calculated"

    def to_dict(self) -> dict:
        return dict(self.__dict__)


@dataclass
class LossAnalysis:
    root_id: str
    nodes: dict
    config: LossConfig
    warnings: list = field(default_factory=list)

    @property
    def root(self) -> NodeLoss:
        return self.nodes[self.root_id]

    def by_level(self, level: str) -> list:
        return [n for n in self.nodes.values() if n.level == level]

    def to_dict(self) -> dict:
        return {"data_class": "calculated", "root_id": self.root_id, "warnings": self.warnings,
                "nodes": [n.to_dict() for n in self.nodes.values()]}


# ----------------------------------------------------------------------------- physical estimators
# Indicative distribution-transformer losses [kW]: kVA -> (no-load/iron, load/copper at rated). Order-of-magnitude
# catalogue figures (IS 1180-type); override with nameplate values.
_DT_LOSS_TABLE = {63: (0.18, 1.1), 100: (0.26, 1.7), 160: (0.37, 2.4), 200: (0.45, 2.9), 250: (0.53, 3.4), 315: (0.63, 4.0),
                  400: (0.77, 4.9), 500: (0.91, 5.9), 630: (1.10, 7.0), 1000: (1.60, 11.0)}


def default_transformer_losses(rated_kva: float, kind: str = "distribution") -> tuple[float, float]:
    """Indicative (no-load kW, full-load copper kW) for a transformer of ``rated_kva`` (log-log interpolation)."""
    if kind == "power":  # ~0.12 % iron, ~0.6 % copper of rating (order of magnitude for 33/11 kV units)
        return 0.0012 * rated_kva, 0.0065 * rated_kva
    ks = np.array(sorted(_DT_LOSS_TABLE))
    p0 = np.array([_DT_LOSS_TABLE[k][0] for k in ks])
    pc = np.array([_DT_LOSS_TABLE[k][1] for k in ks])
    lk = np.log(ks)
    x = math.log(max(rated_kva, 1.0))
    f = lambda arr: float(np.exp(np.interp(x, lk, np.log(arr), left=None, right=None))) if lk[0] <= x <= lk[-1] else float(
        np.exp(np.polyval(np.polyfit(lk, np.log(arr), 1), x)))
    return f(p0), f(pc)


def _arr(x: Union[pd.Series, Sequence[float], float]) -> np.ndarray:
    return np.atleast_1d(np.asarray(x.values if isinstance(x, pd.Series) else x, dtype=float))


def line_loss_kwh(p_kw, q_kvar=0.0, v_kv: float = 11.0, r_ohm: float = 1.0, step_hours: float = 1.0) -> float:
    """Energy lost in the line resistance: sum over steps of 3 I^2 R, with I = S / (sqrt(3) V).

    ``p_kw``/``q_kvar``: series (or scalars) of feeder-head flow; ``r_ohm``: total conductor resistance per phase;
    ``step_hours``: duration of every sample.  Distributed loads make the true loss ~1/3 of the head-end value for
    uniformly distributed load; pass an effective ``r_ohm`` (e.g. 0.33 x total) if you want that correction.
    """
    p = _arr(p_kw)
    q = np.broadcast_to(_arr(q_kvar), p.shape) if np.size(q_kvar) == 1 else _arr(q_kvar)
    s = np.sqrt(p ** 2 + q ** 2)
    i = s / (SQRT3 * v_kv)
    return float(np.sum(3.0 * i ** 2 * r_ohm / 1000.0) * step_hours)


def transformer_loss_kwh(s_kva, rated_kva: float, p0_kw: Optional[float] = None, pcu_kw: Optional[float] = None,
                         step_hours: float = 1.0, kind: str = "distribution", energised_fraction: float = 1.0) -> dict:
    """Iron (constant while energised) + copper (proportional to (S/S_rated)^2) losses in kWh."""
    d0, dc = default_transformer_losses(rated_kva, kind)
    p0 = d0 if p0_kw is None else p0_kw
    pc = dc if pcu_kw is None else pcu_kw
    s = _arr(s_kva)
    k2 = (s / rated_kva) ** 2
    hours = len(s) * step_hours
    iron = p0 * hours * energised_fraction
    copper = float(np.sum(pc * k2) * step_hours)
    return {"iron_kwh": float(iron), "copper_kwh": copper, "total_kwh": float(iron) + copper, "p0_kw": p0, "pcu_kw": pc}


# ----------------------------------------------------------------------------- load / loss-load factor
def load_duration_curve(p_kw: Union[pd.Series, Sequence[float]], points: int = 101) -> dict:
    """Sorted load vs percentage of time exceeded."""
    p = np.sort(_arr(p_kw))[::-1]
    pct = np.linspace(0, 100, points)
    vals = np.interp(pct, np.linspace(0, 100, len(p)), p)
    return {"percent_time_exceeded": pct.round(2).tolist(), "load": vals.round(4).tolist()}


def load_profile_metrics(p_kw: Union[pd.Series, Sequence[float]]) -> dict:
    """Load factor (mean/peak), loss load factor (mean(P^2)/peak^2 - the factor that scales I^2R losses) and
    the empirical approximation LLF ~= 0.3 LF + 0.7 LF^2 for comparison."""
    p = _arr(p_kw)
    pk = float(np.max(p))
    if pk <= 0:
        raise ValueError("peak load must be positive")
    lf = float(np.mean(p) / pk)
    llf = float(np.mean(p ** 2) / pk ** 2)
    out = {"peak": pk, "mean": float(np.mean(p)), "min": float(np.min(p)), "load_factor": lf, "loss_load_factor": llf,
           "llf_empirical_approx": 0.3 * lf + 0.7 * lf ** 2, "load_duration_curve": load_duration_curve(p), "data_class": "calculated"}
    if isinstance(p_kw, pd.Series):
        out["peak_ts"] = p_kw.idxmax().isoformat()
    return out


# ----------------------------------------------------------------------------- analysis
def _pct(a: Optional[float], b: float) -> Optional[float]:
    return None if a is None or b <= 0 else a / b * 100.0


def _severity(level: str, loss_pct: Optional[float], cfg: LossConfig) -> str:
    if loss_pct is None:
        return "unknown"
    warn, crit = cfg.thresholds.get(level, cfg.thresholds["feeder"])
    return "critical" if loss_pct >= crit else "warning" if loss_pct >= warn else "normal"


def analyze_energy_balance(root: EnergyNode, config: Optional[LossConfig] = None) -> LossAnalysis:
    """Compute stage/cumulative/technical/commercial/AT&C losses for every node of the tree."""
    cfg = config or LossConfig()
    out: dict[str, NodeLoss] = {}
    warnings: list[str] = []

    def rec(n: EnergyNode, parent: Optional[str]) -> tuple[Optional[float], Optional[float], dict]:
        if n.id in out:
            raise ValueError(f"duplicate node id {n.id!r}")
        kids = [rec(c, n.id) for c in n.children]
        flags: list[str] = []
        if n.input_kwh < 0:
            raise ValueError(f"negative input energy at {n.id}")
        child_in = sum(c.input_kwh for c in n.children) if n.children else None
        output = child_in if n.children else n.output_kwh
        stage = None if output is None else n.input_kwh - output
        # billed: own (leaf) or sum of children (all must have it)
        if n.children:
            bills = [b for b, _, _ in kids]
            billed = sum(bills) if all(b is not None for b in bills) else None
            if billed is None and n.billed_kwh is not None:
                billed = n.billed_kwh
            elif billed is None:
                flags.append("billed_energy_incomplete")
        else:
            billed = n.billed_kwh
        # technical
        own = n.technical_loss_kwh
        bd = dict(n.technical_breakdown or {})
        if own is None and bd:
            own = float(sum(bd.values()))
        ktech = [t for _, t, _ in kids]
        known_kids = [t for t in ktech if t is not None]
        if own is None:
            flags.append("technical_estimate_missing_for_stage")
        tech_cum = None
        if own is not None or known_kids:
            tech_cum = (own or 0.0) + float(sum(known_kids))
            if len(known_kids) < len(ktech):
                flags.append("technical_estimate_partial_below")
        for _, _, kbd in kids:
            for k, v in kbd.items():
                bd[k] = bd.get(k, 0.0) + v
        if stage is not None and stage < -max(1e-6, 0.005 * n.input_kwh):
            flags.append("negative_stage_loss_metering_inconsistent")
            warnings.append(f"{n.id}: children/outputs exceed input by {-stage:.1f} kWh")
        cum = None if billed is None else n.input_kwh - billed
        comm = None if (cum is None or tech_cum is None) else cum - tech_cum
        if comm is not None and comm < -cfg.negative_commercial_tolerance_pct / 100 * max(n.input_kwh, 1e-9):
            flags.append("negative_commercial_loss_technical_estimate_exceeds_measured_loss")
        if n.input_kwh < cfg.min_input_kwh:
            flags.append("negligible_input_energy")
        cum_pct = _pct(cum, n.input_kwh)
        tech_pct = _pct(tech_cum, n.input_kwh)
        comm_pct = _pct(comm, n.input_kwh)
        atc = None
        if billed is not None and n.input_kwh > 0:
            ce = 1.0 if cfg.collection_efficiency is None else cfg.collection_efficiency
            atc = (1.0 - billed / n.input_kwh * ce) * 100.0
            if cfg.collection_efficiency is None:
                flags.append("atc_assumes_100pct_collection")
        sev = _severity(n.level, cum_pct if cum_pct is not None else _pct(stage, n.input_kwh), cfg)
        cause = "unknown"
        if cum is not None and tech_cum is not None and cum > 0:
            cs, ts = max(comm, 0.0) / cum, min(max(tech_cum, 0.0), cum) / cum
            cause = ("commercial (theft / metering / billing)" if cs >= cfg.commercial_dominant_share else
                     "technical (conductors / transformers)" if ts >= cfg.technical_dominant_share else "mixed technical + commercial")
            if comm < 0:
                cause = "data quality (technical estimate exceeds measured loss)"
        elif cum is not None and cum <= 0:
            cause = "none"
        ev = f"{n.level.upper()} {n.id}: input {n.input_kwh:,.0f} kWh"
        if billed is not None:
            ev += f", billed {billed:,.0f} kWh -> total loss {cum:,.0f} kWh ({cum_pct:.1f}%)"
        if tech_cum is not None and comm is not None:
            ev += f"; technical est. {tech_cum:,.0f} kWh ({tech_pct:.1f}%), commercial {comm:,.0f} kWh ({comm_pct:.1f}%)"
        if stage is not None and n.children:
            ev += f"; own-stage loss {stage:,.0f} kWh ({_pct(stage, n.input_kwh):.1f}%)"
        w, c = cfg.thresholds.get(n.level, cfg.thresholds["feeder"])
        ev += f" [thresholds {w:g}% / {c:g}%]"
        out[n.id] = NodeLoss(
            id=n.id, level=n.level, name=n.name, input_kwh=n.input_kwh, output_kwh=output, billed_kwh=billed,
            stage_loss_kwh=stage, stage_loss_pct=_pct(stage, n.input_kwh), technical_own_kwh=own, technical_cum_kwh=tech_cum,
            technical_breakdown=bd, cumulative_loss_kwh=cum, cumulative_loss_pct=cum_pct, technical_loss_pct=tech_pct,
            commercial_loss_kwh=comm, commercial_loss_pct=comm_pct, atc_loss_pct=atc, severity=sev, suspected_cause=cause,
            flags=flags, evidence=ev, parent_id=parent)
        return billed, tech_cum, bd

    rec(root, None)
    return LossAnalysis(root_id=root.id, nodes=out, config=cfg, warnings=warnings)


_SEV_W = {"critical": 3.0, "warning": 1.5, "normal": 0.0, "unknown": 0.0}
_CHECKS = {
    "commercial": "Audit consumer meters and connections on this node (bypass/tampering, MD mismatch), reconcile billing vs AMI interval data, field-inspect unmetered loads",
    "technical": "Check conductor size/length and joints, balance phase loading, improve power factor (capacitors), review DT loading and tap settings",
    "mixed": "Run both a metering/billing audit and a technical review (conductor, DT loading, power factor); re-measure after 30 days",
    "data": "Verify energy meter CT/PT ratios, communication gaps and timestamp alignment before acting; the technical estimate exceeds the measured loss",
}


def rank_hotspots(analysis: LossAnalysis, *, level: Optional[str] = None, top_n: int = 10, min_severity: str = "warning") -> list[dict]:
    """Rank nodes by excess loss (kWh above the warning threshold) weighted by severity.

    ``priority_score = excess_kwh * severity_weight`` (critical 3, warning 1.5).  Each hotspot carries its
    evidence sentence, suspected cause and recommended checks.
    """
    order = {"warning": 1, "critical": 2}
    rows = []
    for n in analysis.nodes.values():
        if level and n.level != level:
            continue
        if n.severity not in order or order[n.severity] < order[min_severity]:
            continue
        warn_pct = analysis.config.thresholds.get(n.level, analysis.config.thresholds["feeder"])[0]
        loss_kwh = n.cumulative_loss_kwh if n.cumulative_loss_kwh is not None else (n.stage_loss_kwh or 0.0)
        excess = max(0.0, loss_kwh - warn_pct / 100.0 * n.input_kwh)
        key = "data" if n.suspected_cause.startswith("data") else "commercial" if n.suspected_cause.startswith("commercial") else \
            "technical" if n.suspected_cause.startswith("technical") else "mixed"
        rows.append({"id": n.id, "level": n.level, "name": n.name, "severity": n.severity, "loss_kwh": round(loss_kwh, 2),
                     "loss_pct": None if n.cumulative_loss_pct is None else round(n.cumulative_loss_pct, 2),
                     "technical_pct": None if n.technical_loss_pct is None else round(n.technical_loss_pct, 2),
                     "commercial_pct": None if n.commercial_loss_pct is None else round(n.commercial_loss_pct, 2),
                     "excess_kwh_over_warning": round(excess, 2), "priority_score": round(excess * _SEV_W[n.severity], 2),
                     "suspected_cause": n.suspected_cause, "evidence": n.evidence, "recommended_checks": _CHECKS[key], "data_class": "calculated"})
    rows.sort(key=lambda r: -r["priority_score"])
    rows = rows[:top_n]
    for i, r in enumerate(rows, 1):
        r["rank"] = i
    return rows


# ----------------------------------------------------------------------------- Sankey
def _find(n: EnergyNode, id_: str) -> Optional[EnergyNode]:
    if n.id == id_:
        return n
    for c in n.children:
        f = _find(c, id_)
        if f:
            return f
    return None


def build_sankey(root: EnergyNode, analysis: LossAnalysis, *, max_depth: Optional[int] = None) -> dict:
    """Energy-balance Sankey (nodes + links, values in kWh), flow-conserving at every node.

    Node ``X`` (input I) sends: ``value=child.input`` to each child; its own-stage loss split into technical
    (estimate, capped at the stage loss) and ``unaccounted`` (commercial/metering) for internal nodes; and at
    leaves  I = billed + technical + commercial.  Links never carry negative values; inconsistencies are reported.
    """
    nodes: dict[str, dict] = {}
    links: list[dict] = []
    warns: list[str] = []

    def add_node(i: str, label: str, kind: str, level: Optional[str] = None):
        nodes.setdefault(i, {"id": i, "label": label, "kind": kind, "level": level})

    def link(s: str, t: str, v: float, kind: str):
        if v > 1e-9:
            links.append({"source": s, "target": t, "value": round(float(v), 3), "kind": kind})

    def rec(n: EnergyNode, depth: int):
        res = analysis.nodes[n.id]
        add_node(n.id, f"{n.name or n.id}", "node", n.level)
        collapse = max_depth is not None and depth >= max_depth
        if n.children and not collapse:
            child_sum = sum(c.input_kwh for c in n.children)
            stage = n.input_kwh - child_sum
            for c in n.children:
                rec(c, depth + 1)
                link(n.id, c.id, c.input_kwh, "energy")
            if stage < 0:
                warns.append(f"{n.id}: children exceed input by {-stage:.1f} kWh (not drawn)")
                stage = 0.0
            tech_stage = min(max(res.technical_own_kwh or 0.0, 0.0), stage)
            if tech_stage:
                add_node(f"{n.id}::tech", f"Technical loss ({n.id})", "technical_loss")
                link(n.id, f"{n.id}::tech", tech_stage, "technical_loss")
            rest = stage - tech_stage
            if rest > 1e-9:
                add_node(f"{n.id}::unacc", f"Unaccounted / commercial ({n.id})", "commercial_loss")
                link(n.id, f"{n.id}::unacc", rest, "commercial_loss")
        else:  # leaf (or collapsed subtree): terminal split using cumulative figures
            billed = res.billed_kwh
            tech = res.technical_cum_kwh or 0.0
            if billed is None:
                add_node(f"{n.id}::out", f"Delivered ({n.id})", "delivered")
                link(n.id, f"{n.id}::out", n.input_kwh - tech, "energy")
                if tech:
                    add_node(f"{n.id}::tech", f"Technical loss ({n.id})", "technical_loss")
                    link(n.id, f"{n.id}::tech", min(tech, n.input_kwh), "technical_loss")
                return
            loss = max(n.input_kwh - billed, 0.0)
            t = min(max(tech, 0.0), loss)
            add_node(f"{n.id}::billed", f"Billed ({n.id})", "billed")
            link(n.id, f"{n.id}::billed", min(billed, n.input_kwh), "billed")
            if t:
                add_node(f"{n.id}::tech", f"Technical loss ({n.id})", "technical_loss")
                link(n.id, f"{n.id}::tech", t, "technical_loss")
            if loss - t > 1e-9:
                add_node(f"{n.id}::comm", f"Commercial loss ({n.id})", "commercial_loss")
                link(n.id, f"{n.id}::comm", loss - t, "commercial_loss")

    rec(root, 0)
    return {"data_class": "calculated", "unit": "kWh", "nodes": list(nodes.values()), "links": links, "warnings": warns}


def sankey_balance_check(sankey: dict, tol: float = 0.5) -> list[str]:
    """Return a list of nodes whose inflow != outflow (excluding sources and sinks)."""
    inflow: dict[str, float] = {}
    outflow: dict[str, float] = {}
    for l in sankey["links"]:
        outflow[l["source"]] = outflow.get(l["source"], 0.0) + l["value"]
        inflow[l["target"]] = inflow.get(l["target"], 0.0) + l["value"]
    bad = []
    for n in sankey["nodes"]:
        i, o = inflow.get(n["id"]), outflow.get(n["id"])
        if i is not None and o is not None and abs(i - o) > tol:
            bad.append(f"{n['id']}: in {i:.1f} != out {o:.1f}")
    return bad
