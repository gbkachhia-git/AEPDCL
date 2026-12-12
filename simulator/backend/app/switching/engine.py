"""Switching simulation: validation against connectivity & safety rules (docs/04 §5 Switching) and execution."""
from __future__ import annotations

import math
import uuid
from collections import deque
from datetime import datetime, timezone

import numpy as np
from sqlalchemy import select

from .. import models as m
from ..db import session_scope
from ..network.grid import Topology, build_topology

SQRT3 = math.sqrt(3.0)
SWITCHABLE = ("circuit_breaker", "isolator", "switch", "capacitor_bank")


class SwitchingEngine:
    def __init__(self, rt):
        self.rt = rt

    # ------------------------------------------------------------------ topology helpers
    def topo(self, override: dict[str, bool] | None = None) -> Topology:
        rt = self.rt
        closed = dict(rt.closed)
        if override:
            closed.update(override)
        ptr_ok = np.ones(rt.grid.P, dtype=bool)
        for p in rt.effects.ptr_out:
            ptr_ok[p] = False
        return build_topology(rt.grid, closed, ptr_ok, rt.effects.fault_edges, rt.effects.r_mult)

    def _feeder_s_kva(self, fid: str) -> float:
        e = self.rt.latest.get(fid)
        return float(e["values"].get("s_kva", 0.0)) if e else 0.0

    # ------------------------------------------------------------------ evaluation
    def evaluate(self, asset_id: str, action: str) -> dict:
        rt, g = self.rt, self.rt.grid
        val: list[dict] = []

        def add(rule, passed, msg, level="error"):
            val.append({"rule": rule, "passed": bool(passed), "message": msg, "level": "info" if passed and level == "error" else level})

        atype = g.switch_type.get(asset_id)
        add("asset_exists", asset_id in g.asset_meta, f"{asset_id} {'exists' if asset_id in g.asset_meta else 'not found'}")
        if asset_id not in g.asset_meta:
            return {"ok": False, "validation": val}
        add("switchable_type", atype is not None, f"{asset_id} is a {g.asset_meta[asset_id][0]}" + ("" if atype else " — not a switchable device"))
        if atype is None:
            return {"ok": False, "validation": val}
        cur_closed = rt.closed.get(asset_id, True)
        want_closed = action == "close"
        same = cur_closed == want_closed
        add("state_change", not same, f"{asset_id} is already {'closed' if cur_closed else 'open'}" if same else f"{asset_id}: {'closed' if cur_closed else 'open'} → {action}")
        if same:
            return {"ok": False, "validation": val}
        sw_meta = rt.sw.get(asset_id, {})
        ok_iso = True
        if atype == "isolator":
            f = g.feeder_of_asset.get(asset_id)
            cb = g.fdr_cb[g.fdr_idx[f]] if f in g.fdr_idx else None
            ok_iso = cb is None or not rt.closed.get(cb, True)
            add("isolator_requires_open_breaker", ok_iso, f"isolator may only be operated with breaker {cb} open" if not ok_iso
                else f"breaker {cb} is open — isolator operation permitted")
        elif sw_meta.get("no_load_only") and cur_closed and not want_closed:
            topo_now = self.topo()
            f = g.feeder_of_asset.get(asset_id)
            live = f in g.fdr_idx and bool(topo_now.head_ok[g.fdr_idx[f]])
            ok_iso = not live
            add("no_load_only", ok_iso, f"{asset_id} is flagged no-load-only; the feeder is live")
        if atype == "circuit_breaker" and want_closed:
            f = g.feeder_of_asset.get(asset_id)
            if f in g.fdr_idx:
                p = int(g.fdr_ptr[g.fdr_idx[f]])
                src_ok = p not in rt.effects.ptr_out
                add("source_available", src_ok, f"source transformer {g.ptr_ids[p]} " + ("is in service" if src_ok else "is OUT OF SERVICE (failed)"))
                if not src_ok:
                    return {"ok": False, "validation": val}
        if not ok_iso:
            return {"ok": False, "validation": val}
        topo_now = self.topo()
        topo_new = self.topo({asset_id: want_closed})
        newly_hits = {f: e for f, e in topo_new.fault_hits.items() if topo_now.fault_hits.get(f) != e}
        if want_closed:
            add("no_fault_energization", not newly_hits,
                "no faulted section would be energised" if not newly_hits else
                "closing would energise a faulted section (" + ", ".join(f"{g.fdr_ids[f]} section edge {e}" for f, e in newly_hits.items()) + "); protection would trip")
        new_loops = len(topo_new.loops) > len(topo_now.loops)
        add("radial_no_loop", not new_loops, "network remains radial" if not new_loops else
            "closing would parallel two energised sources (loop). Open the opposite point first (radial operation rule)")
        newly_on = np.where(topo_new.energized & ~topo_now.energized)[0]
        newly_off = np.where(~topo_new.energized & topo_now.energized)[0]
        # capacity of alternate sources
        if len(newly_on):
            added: dict[int, float] = {}
            for d in newly_on:
                f = int(topo_new.src[d])
                added[f] = added.get(f, 0.0) + float(rt.last_dt_s_kva[d])
            for f, s_add in added.items():
                cap_kva = g.fdr_rated_a[f] * SQRT3 * 11.0
                cur = self._feeder_s_kva(g.fdr_ids[f])
                pct = (cur + s_add) / cap_kva * 100.0
                add("alternate_source_capacity", True, f"{g.fdr_ids[f]} would carry ≈{cur + s_add:.0f} kVA ({pct:.0f} % of rating) after restoration"
                    + ("; OVERLOAD expected" if pct > 100 else ""), "warning" if pct > 100 else "info")
        ok = all(v["passed"] for v in val)
        return {"ok": ok, "validation": val, "topo_now": topo_now, "topo_new": topo_new, "newly_on": newly_on, "newly_off": newly_off,
                "atype": atype, "want_closed": want_closed}

    # ------------------------------------------------------------------ command
    def command(self, req: dict, by: str | None = None) -> dict:
        rt, g = self.rt, self.rt.grid
        cid = req.get("command_id") or f"CMD-{uuid.uuid4().hex[:12]}"
        with rt.lock:
            with session_scope() as db:
                prev = db.get(m.SwitchingLog, cid)
                if prev and req.get("command_id"):
                    return {**prev.result, "idempotent_replay": True}
            asset_id, action = req["asset_id"], req["action"]
            dry = bool(req.get("dry_run"))
            ev = self.evaluate(asset_id, action)
            now = datetime.now(timezone.utc)
            restored = [g.dt_ids[d] for d in ev.get("newly_on", [])]
            de_en = [g.dt_ids[d] for d in ev.get("newly_off", [])]
            affected = [asset_id] + restored + de_en
            fdrs = set()
            if "topo_new" in ev:
                for d in list(ev.get("newly_on", [])) + list(ev.get("newly_off", [])):
                    fdrs.add(g.fdr_ids[int(ev["topo_new"].src[d])] if ev["topo_new"].energized[d] else g.fdr_ids[int(g.dt_feeder[d])])
            affected += sorted(fdrs)
            validation = [{k: v for k, v in x.items()} for x in ev["validation"]]
            if not ev["ok"]:
                status, new_state = "rejected", ("closed" if rt.closed.get(asset_id, True) else "open")
                reasons = [x["message"] for x in validation if not x["passed"]]
            elif dry:
                status, new_state, reasons = "simulated", ("closed" if ev["want_closed"] else "open"), []
            else:
                status, new_state, reasons = "executed", ("closed" if ev["want_closed"] else "open"), []
                rt.apply_switch(asset_id, ev["want_closed"], by=req.get("requested_by") or by, reason=req.get("reason"), trip=False,
                                note=f"switching:{asset_id}:{action}")
            result = {"command_id": cid, "status": status, "asset_id": asset_id, "new_state": new_state, "reasons": reasons, "validation": validation,
                      "affected_assets": list(dict.fromkeys(affected)), "restored_assets": restored if status != "rejected" else [],
                      "de_energized_assets": de_en if status != "rejected" else [], "executed_at": now.strftime("%Y-%m-%dT%H:%M:%SZ") if status == "executed" else None}
            with session_scope() as db:
                db.merge(m.SwitchingLog(command_id=cid, ts=now, asset_id=asset_id, action=action, status=status, requested_by=req.get("requested_by") or by,
                                        reason=req.get("reason"), approval_ref=req.get("approval_ref"), dry_run=dry, new_state=new_state, result=result))
            if status == "executed":
                rt.emit_event("switching", "info", asset_id, g.switch_type.get(asset_id), f"{asset_id} {action}d" if action == "close" else f"{asset_id} opened",
                              {"command_id": cid, "requested_by": req.get("requested_by") or by, "reason": req.get("reason"), "approval_ref": req.get("approval_ref"),
                               "restored": restored, "de_energized": de_en})
            return result

    # ------------------------------------------------------------------ alternate supply paths
    def alternate_paths(self, feeder_id: str) -> list[dict]:
        rt, g = self.rt, self.rt.grid
        if feeder_id not in g.fdr_idx:
            raise KeyError(feeder_id)
        f = g.fdr_idx[feeder_id]
        topo = self.topo()
        out = []
        for ei in g.tie_edges:
            a, b = int(g.e_a[ei]), int(g.e_b[ei])
            fa, fb = int(g.dt_feeder[a]), int(g.dt_feeder[b])
            if f not in (fa, fb):
                continue
            mine, other = (a, b) if fa == f else (b, a)
            nf = int(g.dt_feeder[other])
            sw = g.e_sw[ei]
            # DTs of this feeder reachable from the tie end without crossing open switches / faulted edges
            seen, q = {mine}, deque([mine])
            while q:
                cur = q.popleft()
                for e2, nb in g.adj[cur]:
                    if g.e_kind[e2] != "switch" or int(g.dt_feeder[nb]) != f or nb in seen:
                        continue
                    if not rt.closed.get(g.e_sw[e2], True) or e2 in rt.effects.fault_edges:
                        continue
                    seen.add(nb)
                    q.append(nb)
            s_need = float(sum(rt.last_dt_s_kva[d] for d in seen))
            cap_kva = g.fdr_rated_a[nf] * SQRT3 * 11.0
            cur_s = self._feeder_s_kva(g.fdr_ids[nf])
            spare = cap_kva - cur_s
            nb_energized = bool(topo.head_ok[nf])
            out.append({"tie_switch_id": sw, "tie_state": "closed" if rt.closed.get(sw, False) else "open", "neighbour_feeder_id": g.fdr_ids[nf],
                        "neighbour_substation_id": g.sub_ids[int(g.fdr_sub[nf])], "neighbour_energised": nb_energized,
                        "neighbour_loading_pct": round(cur_s / cap_kva * 100, 1), "spare_capacity_kva": round(spare, 1),
                        "restorable_dts": [g.dt_ids[d] for d in sorted(seen)], "restorable_load_kva": round(s_need, 1),
                        "feasible": bool(nb_energized and spare >= s_need), "would_overload": bool(nb_energized and spare < s_need),
                        "notes": "neighbour feeder is de-energised" if not nb_energized else ("capacity sufficient" if spare >= s_need else "neighbour would exceed rating")})
        out.sort(key=lambda x: (not x["feasible"], -x["spare_capacity_kva"]))
        return out
