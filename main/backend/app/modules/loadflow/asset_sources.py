"""Source-wise supply of ONE asset ("which source supplies how much of this asset") from a traced load-flow run.

Pure functions over a solved :class:`~app.modules.loadflow.service.LfRun` (``options.trace_sources`` on) — nothing is stored.
Everything is ``data_class: calculated`` (proportional flow sharing, see ``engines/loadflow/tracing.py``).

``basis`` tells the reader what the shares refer to:

* ``load``   – consumption of a distribution transformer (and its meters / consumers / LT feeder): P drawn, split by source
* ``flow``   – power flowing through a branch (feeder head, line, breaker, switch, power/distribution transformer)
* ``bus``    – shares of the power arriving at a bus (busbar / substation)
* ``source`` – the asset *is* a source (grid incomer, solar, BESS): what it serves and what it loses
* ``open_point`` – open tie / sectionaliser: not carrying power; each side's supply is listed (what it could take over if closed)
* ``none``   – asset not part of the solved network (de-energised, not modelled)
"""
from __future__ import annotations

from typing import Any, Iterable, Optional

DER_TYPES = {"solar_pv", "wind", "bess", "other_der"}
SOURCE_TYPES = DER_TYPES | {"grid_source"}
FLOW_TYPES = {"circuit_breaker", "isolator", "switch", "power_transformer", "feeder"}
LOAD_TYPES = {"distribution_transformer", "lt_feeder", "smart_meter", "consumer"}


def _shares(rows: Optional[Iterable[dict[str, Any]]], total_mw: Optional[float] = None) -> list[dict[str, Any]]:
    out = []
    for r in rows or []:
        p = r.get("p_mw")
        if p is None and total_mw is not None and r.get("share_pct") is not None:
            p = total_mw * float(r["share_pct"]) / 100.0
        out.append({"source": r["source"], "p_mw": None if p is None else float(p), "share_pct": float(r.get("share_pct") or 0.0)})
    out.sort(key=lambda d: -d["share_pct"])
    return out


def _kinds(result: dict[str, Any]) -> dict[str, str]:
    return {s["source"]: s.get("kind") or "other" for s in result.get("source_contribution", [])}


def _with_kind(sources: list[dict[str, Any]], kinds: dict[str, str]) -> list[dict[str, Any]]:
    return [{**s, "kind": kinds.get(s["source"], "other")} for s in sources]


def feeder_head_branch(result: dict[str, Any], feeder_id: str) -> Optional[dict[str, Any]]:
    """The branch that delivers the feeder's power: the one ending at ``<feeder>.HEAD``; else the heaviest branch of the feeder's lines."""
    ba = result.get("branch_attribution") or []
    for b in ba:
        if b.get("to_bus") == f"{feeder_id}.HEAD" or b.get("from_bus") == f"{feeder_id}.HEAD":
            return b
    lines = {x["line"]: x for x in result.get("line_results", []) if x.get("feeder_id") == feeder_id}
    cand = [b for b in ba if b.get("branch") in lines and b.get("kind") == "line"]
    return max(cand, key=lambda b: b.get("p_mw") or 0.0) if cand else None


def asset_sources_view(result: dict[str, Any], *, asset_id: str, asset_type: str, resolved_dt: Optional[str] = None,
                       tie_attrs: Optional[dict[str, Any]] = None, elements: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Build the per-asset view from a traced run ``result`` (+ the run's ``elements`` registry).
    ``resolved_dt`` = the DT a meter / consumer / LT feeder hangs off."""
    kinds = _kinds(result)
    base: dict[str, Any] = {"asset_id": asset_id, "asset_type": asset_type, "data_class": "calculated", "basis": "none", "p_mw": None,
                            "sources": [], "note": None, "via": None, "ends": []}
    la = {x["asset_id"]: x for x in result.get("load_attribution") or [] if x.get("asset_id")}
    ba = result.get("branch_attribution") or []
    bs = result.get("bus_source_shares") or {}

    def branch_for(aid: str) -> Optional[dict[str, Any]]:
        return next((b for b in ba if b.get("asset_id") == aid and b.get("kind") == "trafo"), None) or next((b for b in ba if b.get("branch") == aid or b.get("asset_id") == aid), None)

    if asset_type in LOAD_TYPES:
        dt = asset_id if asset_type == "distribution_transformer" else resolved_dt
        x = la.get(dt) if dt else None
        if x is None:
            return {**base, "note": "No load-flow load is attached to this asset in the solved network (de-energised, out of service or not modelled)."}
        via = None if dt == asset_id else dt
        note = None
        if via:
            note = f"{asset_type.replace('_', ' ').capitalize()} is supplied through distribution transformer {via}; the shares are those of that transformer's load."
        return {**base, "basis": "load", "p_mw": x["p_mw"], "sources": _with_kind(_shares(x["sources"], x["p_mw"]), kinds), "via": via, "note": note}

    if asset_type in SOURCE_TYPES:
        per = next((s for s in result.get("source_contribution", []) if s.get("asset_id") == asset_id or s.get("source") == asset_id), None)
        if per is None:
            return {**base, "note": "This source is not part of the solved network."}
        gen = per.get("p_mw") or 0.0
        served = per.get("served_load_mw")
        loss = per.get("loss_mw")
        note = "Injecting power now." if gen > 1e-6 else "Not injecting in this snapshot (zero output, e.g. solar at night or an idle battery)."
        return {**base, "basis": "source", "p_mw": gen, "note": note,
                "source_summary": {"kind": per.get("kind"), "generation_mw": gen, "served_load_mw": served, "attributed_loss_mw": loss,
                                   "share_of_supply_pct": per.get("share_pct")}}

    if asset_type in {"busbar", "substation"}:
        buses = [k.split(":", 1)[1] for k, e in (elements or {}).items() if k.startswith("bus:") and e.get("asset_id") == asset_id]
        rows = bs.get(buses[0]) if buses else bs.get(asset_id)
        if rows is None and asset_type == "substation":
            # a substation is supplied by every source that feeds any of its buses: aggregate by served load of the whole scope
            per = [s for s in result.get("source_contribution", []) if (s.get("p_mw") or 0) > 1e-9]
            tot = sum(s["p_mw"] for s in per)
            if tot > 0:
                rows = [{"source": s["source"], "share_pct": 100.0 * s["p_mw"] / tot, "p_mw": s["p_mw"]} for s in per]
                return {**base, "basis": "bus", "p_mw": tot, "sources": _with_kind(_shares(rows, tot), kinds),
                        "note": "Whole-substation view: generation of every source injecting inside the solved scope."}
        if not rows:
            return {**base, "note": "No power arrives at this bus in the solved network (de-energised)."}
        return {**base, "basis": "bus", "sources": _with_kind(_shares(rows), kinds), "note": "Share of the power arriving at the bus, by origin."}

    if asset_type == "feeder":
        b = feeder_head_branch(result, asset_id)
    else:
        b = branch_for(asset_id)
    if b is None:
        return {**base, "note": "No power flows through this asset in the solved network (de-energised, out of service or not modelled)."}

    is_tie = bool(tie_attrs) or "-TIE-" in asset_id
    ends = [{"bus": b["from_bus"], "sources": _with_kind(_shares(bs.get(b["from_bus"])), kinds)},
            {"bus": b["to_bus"], "sources": _with_kind(_shares(bs.get(b["to_bus"])), kinds)}]
    if (b.get("p_mw") or 0.0) < 1e-6 and asset_type in {"switch", "circuit_breaker", "isolator"}:
        line = next((x for x in result.get("line_results", []) if x.get("line") == b.get("branch")), {})
        open_pt = bool(line.get("open_ends")) or is_tie
        note = ("Open point: no power crosses it now. Each side is supplied from its own source (below); "
                "if the switch were closed, either side could take over the other's load (alternate feeding).") if open_pt else \
            "No power flows through this device in the solved snapshot."
        return {**base, "basis": "open_point" if open_pt else "flow", "p_mw": 0.0, "ends": ends, "note": note,
                "tie": ({"feeder_a": (tie_attrs or {}).get("feeder_a"), "feeder_b": (tie_attrs or {}).get("feeder_b")} if tie_attrs else None)}
    return {**base, "basis": "flow", "p_mw": b.get("p_mw"), "sources": _with_kind(_shares(b.get("sources"), b.get("p_mw")), kinds), "ends": ends,
            "note": "Power flowing through the asset, split by the source it originates from."
            + (" A closed tie is carrying alternate (back-feed) supply." if is_tie else "")}
