"""Operational overlay of an SLD: live telemetry per node, status classes, energisation (from topology + live switch
states), data gaps (assets that should report but don't) and active alarms.

Everything returned is *measured* telemetry or derived from it/from the registry — nothing is simulated here.
Levels use the shared colour semantics (docs/05 §5): normal | warning | high | critical | no_comms | de_energised
plus `stub` (element outside the diagram scope) and `unknown` (no data and no basis to infer).
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

import networkx as nx
from sqlalchemy import inspect, text
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import settings_service as ss
from app.models.assets import Asset
from app.models.telemetry import TelemetryLatest
from app.modules.assets.geo import status_class
from app.modules.sld.patch import asset_ids

log = logging.getLogger("app.sld.live")

SWITCHING = ("circuit_breaker", "isolator", "switch")
EXPECT_TELEMETRY = ("power_transformer", "feeder", "distribution_transformer", "solar_pv", "battery", "generator", "meter")
PANEL_FIELDS = ("v_r", "v_y", "v_b", "v_ll_kv", "v_pu", "v_hv_kv", "i_r", "i_y", "i_b", "i_avg_a", "i_unbalance_pct", "freq_hz", "p_kw", "q_kvar", "s_kva",
                "pf", "energy_kwh", "demand_kw", "thd_v_pct", "loading_pct", "temp_c", "winding_temp_c", "tap_pos", "soc_pct", "irradiance_wm2",
                "availability_pct", "supply_ok", "comm_ok")
RANK = {"unknown": 0, "stub": 0, "no_comms": 1, "normal": 2, "warning": 3, "high": 4, "critical": 5}


def _temp_class(c: float | None) -> str:
    if c is None:
        return "unknown"
    t = ss.thresholds()["temperature"]
    return "critical" if c >= t["dt_critical_c"] else "high" if c >= t["dt_warn_c"] else "normal"


def energisation(doc: dict[str, Any], switch_state: dict[str, str]) -> tuple[set[str], bool]:
    """Nodes reachable from a grid source through closed devices. Returns (energised ids, topology_has_source)."""
    nodes = {n["id"]: n for n in doc.get("nodes", [])}
    state = {i: switch_state.get(i) or (n.get("data") or {}).get("state") or "closed" for i, n in nodes.items() if n.get("type") in SWITCHING}
    g = nx.Graph()
    g.add_nodes_from(nodes)
    for e in doc.get("edges", []):
        s, t = nodes.get(e.get("source")), nodes.get(e.get("target"))
        if not s or not t:
            continue
        if (s["type"] in SWITCHING and state.get(s["id"]) == "open") or (t["type"] in SWITCHING and state.get(t["id"]) == "open"):
            continue
        d = e.get("data") or {}
        if d.get("normally_open") and d.get("connection_type") == "tie" and s["type"] not in SWITCHING and t["type"] not in SWITCHING:
            continue
        g.add_edge(s["id"], t["id"])
    sources = [i for i, n in nodes.items() if n.get("type") == "grid_source"]
    if not sources:
        return set(nodes), False
    live: set[str] = set()
    for s in sources:
        live |= nx.node_connected_component(g, s)
    # an open device sits between a live and a dead side: it is "live" when any neighbour (in the full diagram) is
    full_nb: dict[str, set[str]] = {}
    for e in doc.get("edges", []):
        full_nb.setdefault(e["source"], set()).add(e["target"])
        full_nb.setdefault(e["target"], set()).add(e["source"])
    for i, st in state.items():
        if st == "open" and full_nb.get(i, set()) & live:
            live.add(i)
    return live, True


def _alarms(db: Session, ids: list[str]) -> tuple[dict[str, dict], bool]:
    """Active alerts per asset from the ALERTS module's table (guarded: the table/columns may not exist yet)."""
    try:
        if not ids or "alerts" not in inspect(db.get_bind()).get_table_names():
            return {}, False
        cols = {c["name"] for c in inspect(db.get_bind()).get_columns("alerts")}
        need = {"asset_id", "severity", "state"}
        if not need <= cols:
            return {}, False
        rows = db.execute(text("SELECT asset_id, severity, count(*) AS n FROM alerts WHERE asset_id = ANY(:ids) "
                               "AND state IN ('open','acknowledged','assigned','new') GROUP BY asset_id, severity"), {"ids": ids}).all()
        rank = {"low": 1, "medium": 2, "high": 3, "critical": 4}
        out: dict[str, dict] = {}
        for aid, sev, n in rows:
            cur = out.setdefault(aid, {"count": 0, "severity": "low"})
            cur["count"] += int(n)
            if rank.get(str(sev).lower(), 0) >= rank.get(cur["severity"], 0):
                cur["severity"] = str(sev).lower()
        return out, True
    except Exception:  # noqa: BLE001 - overlay must never fail because of the alerts module
        log.debug("alerts lookup skipped", exc_info=True)
        db.rollback()
        return {}, False


def compute_overlay(db: Session, doc: dict[str, Any]) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    stale_after = float(ss.get_setting("telemetry.stale_after_s", 120))
    ids = asset_ids(doc)
    reg: dict[str, tuple[Asset, TelemetryLatest | None]] = {}
    if ids:
        q = select(Asset, TelemetryLatest).outerjoin(TelemetryLatest, TelemetryLatest.asset_id == Asset.asset_id).where(Asset.asset_id.in_(ids), Asset.deleted_at.is_(None))
        reg = {a.asset_id: (a, t) for a, t in db.execute(q).all()}
    nodes = {n["id"]: n for n in doc.get("nodes", [])}
    sw_state = {n["id"]: reg[n["data"]["asset_id"]][0].switch_state for n in nodes.values()
                if n.get("type") in SWITCHING and (n.get("data") or {}).get("asset_id") in reg and reg[n["data"]["asset_id"]][0].switch_state}
    live_set, has_source = energisation(doc, sw_state)

    out_nodes: dict[str, dict[str, Any]] = {}
    for nid, n in nodes.items():
        d = n.get("data") or {}
        ntype = n.get("type")
        aid = d.get("asset_id")
        rec: dict[str, Any] = {"asset_id": aid, "type": ntype, "level": "unknown", "values": {}, "has_telemetry": False, "gap": False, "stale": False,
                               "energised": nid in live_set, "state": sw_state.get(nid) or d.get("state") if ntype in SWITCHING else None,
                               "registered": aid in reg if aid else False}
        if d.get("stub"):
            rec["level"] = "stub"
            out_nodes[nid] = rec
            continue
        a_t = reg.get(aid) if aid else None
        row = a_t[1] if a_t else None
        if row is not None:
            age = (now - row.last_seen_at).total_seconds() if row.last_seen_at else None
            stale = bool(row.stale or (age is not None and age > stale_after))
            rec.update(has_telemetry=True, stale=stale, ts=row.ts, age_s=round(age, 1) if age is not None else None, comm_ok=row.comm_ok, supply_ok=row.supply_ok,
                       values={f: getattr(row, f) for f in PANEL_FIELDS if getattr(row, f) is not None},
                       loading_class=ss.classify_loading(row.loading_pct), voltage_class=ss.classify_voltage(row.v_pu), temp_class=_temp_class(row.temp_c))
            lvl = status_class(row, stale, a_t[0].status, a_t[0].switch_state)
            lvl = {"unknown": "unknown"}.get(lvl, lvl)
            t_cls = rec["temp_class"]
            if lvl in RANK and t_cls in RANK and RANK[t_cls] > RANK.get(lvl, 0) and lvl not in ("de_energised", "no_comms"):
                lvl = t_cls
            rec["level"] = lvl
        elif ntype in EXPECT_TELEMETRY and aid:
            rec.update(level="no_comms", gap=True)  # registered/unregistered asset that should report but has no telemetry at all
        if has_source and nid not in live_set:
            rec["level"] = "de_energised"
        out_nodes[nid] = rec

    # second pass: elements without their own telemetry inherit from neighbours
    nb: dict[str, set[str]] = {}
    for e in doc.get("edges", []):
        nb.setdefault(e["source"], set()).add(e["target"])
        nb.setdefault(e["target"], set()).add(e["source"])
    for nid, rec in out_nodes.items():
        if rec["level"] != "unknown" or rec["has_telemetry"]:
            continue
        ntype = rec["type"]
        neigh = [out_nodes[x] for x in nb.get(nid, ()) if x in out_nodes]
        if ntype == "busbar":  # a bus takes the VOLTAGE class of what hangs on it (not a feeder's overload)
            two = {y for x in nb.get(nid, ()) for y in nb.get(x, ())} | set(nb.get(nid, ()))
            vc = [out_nodes[y]["voltage_class"] for y in two if y in out_nodes and out_nodes[y].get("voltage_class") not in (None, "unknown")]
            rec["level"] = max(vc, key=lambda c: RANK[c]) if vc else ("normal" if rec["energised"] and has_source else "unknown")
            rec["inferred"] = True
        elif ntype in SWITCHING:
            live_nb = [x for x in neigh if x["level"] not in ("stub", "unknown")]
            rec["level"] = "normal" if rec["energised"] and (live_nb or not has_source) else rec["level"]
            rec["inferred"] = True
        elif ntype in ("load", "capacitor_bank", "grid_source"):
            src = [x for x in neigh if x["level"] not in ("stub", "unknown")]
            rec["level"] = max((x["level"] for x in src), key=lambda c: RANK.get(c, 0)) if src else ("normal" if rec["energised"] and has_source else "unknown")
            rec["inferred"] = True

    out_edges: dict[str, dict[str, Any]] = {}
    for e in doc.get("edges", []):
        s, t = out_nodes.get(e["source"]), out_nodes.get(e["target"])
        if not s or not t:
            continue
        dead = s["level"] == "de_energised" or t["level"] == "de_energised"
        lvl = "de_energised" if dead else (t["level"] if t["level"] not in ("unknown", "stub") else s["level"])
        out_edges[e["id"]] = {"level": lvl, "energised": not dead, "loading_pct": (t["values"].get("loading_pct") if t["values"].get("loading_pct") is not None else s["values"].get("loading_pct"))}

    alarm_ids = [r["asset_id"] for r in out_nodes.values() if r["asset_id"]]
    alarms, alerts_ok = _alarms(db, alarm_ids)
    for rec in out_nodes.values():
        if rec["asset_id"] in alarms:
            rec["alarm"] = alarms[rec["asset_id"]]
    levels: dict[str, int] = {}
    for rec in out_nodes.values():
        levels[rec["level"]] = levels.get(rec["level"], 0) + 1
    gaps = sorted(r["asset_id"] for r in out_nodes.values() if r["gap"] and r["asset_id"])
    return {"as_of": now, "data_class": "measured", "source": "telemetry_latest + asset registry", "stale_after_s": stale_after,
            "topology_has_source": has_source, "alerts_available": alerts_ok,
            "nodes": out_nodes, "edges": out_edges,
            "summary": {"nodes": len(out_nodes), "with_telemetry": sum(1 for r in out_nodes.values() if r["has_telemetry"]), "levels": levels, "gaps": gaps,
                        "unregistered": sorted(aid for aid in ids if aid not in reg), "de_energised": sum(1 for r in out_nodes.values() if r["level"] == "de_energised")}}
