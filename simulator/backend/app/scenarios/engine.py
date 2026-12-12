"""Scenario engine: lifecycle + translation of active scenarios into physics `Modifiers` and topology effects."""
from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass, field

import numpy as np

from ..network.grid import Grid
from ..physics.engine import Modifiers
from .catalog import BY_CODE, SEVERITIES, resolve_params


class ScenarioError(ValueError):
    pass


@dataclass
class Instance:
    id: str
    code: str
    name: str
    target: str | None
    severity: str
    params: dict
    state: str
    started_wall: float
    started_sim: float | None
    duration_s: float | None
    requested_by: str | None = None
    parent_id: str | None = None
    run_s: float = 0.0
    last_resume_wall: float = 0.0
    meta: dict = field(default_factory=dict)
    effect_summary: dict = field(default_factory=dict)
    stopped_wall: float | None = None

    def elapsed(self, now: float) -> float:
        return self.run_s + ((now - self.last_resume_wall) if self.state == "running" else 0.0)

    def ramp(self, now: float) -> float:
        r = float(self.params.get("ramp_s", 0) or 0)
        return 1.0 if r <= 0 else float(min(1.0, self.elapsed(now) / r))


@dataclass
class Effects:
    fault_edges: set[int] = field(default_factory=set)
    r_mult: np.ndarray | None = None
    comm_lost: set[str] = field(default_factory=set)
    ptr_out: set[int] = field(default_factory=set)
    dt_out: set[int] = field(default_factory=set)


class ScenarioEngine:
    def __init__(self, grid: Grid, start_counter: int = 0, seed: int = 99):
        self.g = grid
        self.inst: dict[str, Instance] = {}
        self.version = 0
        self._n = start_counter
        self.lock = threading.RLock()
        self.rng = np.random.default_rng(seed)

    # ------------------------------------------------------------------ scope helpers
    def _type(self, asset_id: str) -> str | None:
        meta = self.g.asset_meta.get(asset_id)
        return meta[0] if meta else None

    def meters_of(self, target: str) -> np.ndarray:
        g = self.g
        t = self._type(target)
        if t == "smart_meter":
            return np.array([g.met_idx[target]])
        if t == "distribution_transformer":
            d = g.dt_idx[target]
            return np.arange(g.m_starts[d], g.m_starts[d] + g.m_counts[d])
        if t == "feeder":
            return np.where(g.dt_feeder[g.m_dt] == g.fdr_idx[target])[0]
        if t == "substation":
            return np.where(g.dt_sub[g.m_dt] == g.sub_idx[target])[0]
        if t == "power_transformer":
            return np.where(g.fdr_ptr[g.dt_feeder[g.m_dt]] == g.ptr_idx[target])[0]
        return np.zeros(0, dtype=int)

    def dts_of(self, target: str) -> np.ndarray:
        g = self.g
        t = self._type(target)
        if t == "distribution_transformer":
            return np.array([g.dt_idx[target]])
        if t == "feeder":
            return np.where(g.dt_feeder == g.fdr_idx[target])[0]
        if t == "substation":
            return np.where(g.dt_sub == g.sub_idx[target])[0]
        if t == "power_transformer":
            return np.where(g.fdr_ptr[g.dt_feeder] == g.ptr_idx[target])[0]
        return np.zeros(0, dtype=int)

    def assets_under(self, target: str) -> set[str]:
        g = self.g
        t = self._type(target)
        out = {target}
        if t == "substation":
            out |= {a for a, (_, s, _) in g.asset_meta.items() if s == target}
        elif t == "feeder":
            out |= {a for a, (_, _, f) in g.asset_meta.items() if f == target}
        elif t == "distribution_transformer":
            d = g.dt_idx[target]
            out |= {g.met_ids[i] for i in range(g.m_starts[d], g.m_starts[d] + g.m_counts[d])}
            out |= {s for s, i in zip(g.sol_ids, g.sol_dt) if i == d}
        return out

    # ------------------------------------------------------------------ lifecycle
    def _next_id(self) -> str:
        self._n += 1
        return f"SCN-{self._n:06d}"

    def start(self, code: str, target: str | None, severity: str, duration_s: float | None, params: dict | None,
              now_wall: float, sim_time: float | None, requested_by: str | None = None, parent_id: str | None = None) -> Instance:
        if code not in BY_CODE:
            raise ScenarioError(f"unknown scenario code '{code}'")
        if severity not in SEVERITIES:
            raise ScenarioError(f"severity must be one of {SEVERITIES}")
        c = BY_CODE[code]
        if c["requires_target"] and not target:
            raise ScenarioError(f"scenario '{code}' requires target_asset_id (types: {', '.join(c['target_types'])})")
        if target:
            tt = self._type(target)
            if tt is None:
                raise ScenarioError(f"unknown asset '{target}'")
            if c["target_types"] and tt not in c["target_types"]:
                raise ScenarioError(f"scenario '{code}' cannot target a {tt}; allowed: {', '.join(c['target_types'])}")
        p = resolve_params(code, severity, params)
        with self.lock:
            if code == "normal":
                self.stop_all(now_wall, reason="normal")
                inst = Instance(self._next_id(), code, c["name"], None, severity, p, "expired", now_wall, sim_time, 0.0, requested_by, parent_id,
                                last_resume_wall=now_wall, stopped_wall=now_wall, effect_summary={"description": "all scenarios cleared; baseline restored"})
                self.inst[inst.id] = inst
                self.version += 1
                return inst
            inst = Instance(self._next_id(), code, c["name"], target, severity, p, "running", now_wall, sim_time, duration_s, requested_by, parent_id,
                            last_resume_wall=now_wall)
            self._prepare(inst)
            self.inst[inst.id] = inst
            self.version += 1
            if code == "multi_event":
                self._spawn_children(inst, now_wall, sim_time)
            return inst

    def _prepare(self, inst: Instance) -> None:
        g, c, t, p = self.g, inst.code, inst.target, inst.params
        m = inst.meta
        if c == "feeder_outage":
            f = g.fdr_idx[t]
            edges = g.fdr_edges[f]
            seg = p.get("fault_segment")
            if seg is None or seg == "":
                seg = int(self.rng.integers(1, len(edges))) if len(edges) >= 3 else 0
            seg = int(max(0, min(int(seg), len(edges) - 1)))
            m.update(fault_edge=edges[seg], fault_segment=seg, fault_switch=g.e_sw[edges[seg]], feeder_idx=f)
            inst.effect_summary = {
                "description": f"Permanent fault on {t} section {seg}; head breaker {g.fdr_cb[f]} will trip, downstream DTs lose supply",
                "fault_segment": seg, "fault_switch": g.e_sw[edges[seg]], "head_breaker": g.fdr_cb[f],
                "restoration_hint": ("Open " + str(g.e_sw[edges[seg]]) + " to isolate the faulted section, re-close " + g.fdr_cb[f] + ", then close a tie switch to back-feed the stranded DTs")
                if g.e_sw[edges[seg]] else "Fault on head section: back-feed the whole feeder through a tie switch",
            }
        elif c == "transformer_overload":
            tt = self._type(t)
            m["kind"] = tt
            inst.effect_summary = {"description": f"{t} loading forced to {p['target_loading_pct']:.0f} % of rating", "target_loading_pct": p["target_loading_pct"]}
            if tt == "power_transformer":
                m["mult"] = 1.0
                m["meters"] = self.meters_of(t)
        elif c == "feeder_overload":
            inst.effect_summary = {"description": f"{t} loading forced to {p['target_loading_pct']:.0f} % of rated current", "target_loading_pct": p["target_loading_pct"]}
        elif c == "transformer_failure":
            m["kind"] = self._type(t)
            inst.effect_summary = {"description": f"{t} will {p['mode'].replace('_', ' ')}", "mode": p["mode"]}
        elif c == "communication_failure":
            if t:
                m["comm_assets"] = self.assets_under(t)
            else:
                n = max(1, int(round(len(self.g.met_ids) * float(p["percent_meters"]) / 100.0)))
                idx = self.rng.choice(len(self.g.met_ids), size=min(n, len(self.g.met_ids)), replace=False)
                m["comm_assets"] = {self.g.met_ids[i] for i in idx}
            inst.effect_summary = {"description": f"{len(m['comm_assets'])} telemetry points stop reporting", "assets": len(m["comm_assets"])}
        elif c == "high_technical_losses":
            inst.effect_summary = {"description": f"{t} conductor R ×{p['r_multiplier']}, DT losses ×{p['dt_loss_multiplier']}"}
        elif c == "low_voltage":
            inst.effect_summary = {"description": f"{t}: " + (f"bus voltage depressed to ≈{p['voltage_pu']} pu with OLTC blocked" if self._type(t) == "substation"
                                                              else f"feeder R ×{p['r_multiplier']} (tail-end voltage collapse)")}
        elif c == "high_voltage":
            inst.effect_summary = {"description": f"{t}: bus voltage raised to ≈{p['voltage_pu']} pu with OLTC blocked"}
        elif c == "abnormal_power_factor":
            inst.effect_summary = {"description": f"{t}: {p['mode']} power factor ≈{p['power_factor']}"}
        elif c == "solar_fluctuation":
            inst.effect_summary = {"description": f"Cloud transients (depth {p['depth']}, period {p['period_s']} s) on {t or 'all solar plants'}"}
        elif c == "sudden_load_increase":
            inst.effect_summary = {"description": f"{t}: demand +{p['increase_pct']} %"}
        elif c == "frequency_deviation":
            inst.effect_summary = {"description": f"System frequency {'drops' if p['direction'] == 'under' else 'rises'} by ≈{p['delta_hz']} Hz"}
        elif c == "multi_event":
            inst.effect_summary = {"description": f"{p['count']} simultaneous incidents"}

    def _spawn_children(self, parent: Instance, now: float, sim_time: float | None) -> None:
        g = self.g
        pool = ["transformer_overload", "feeder_overload", "low_voltage", "communication_failure", "sudden_load_increase", "solar_fluctuation", "high_technical_losses"]
        n = min(int(parent.params.get("count", 3)), len(pool))
        picks = list(self.rng.choice(pool, size=n, replace=False))
        kids = []
        for code in picks:
            ttypes = BY_CODE[code]["target_types"]
            target = None
            if code == "transformer_overload":
                target = g.dt_ids[int(self.rng.integers(g.D))]
            elif code in ("feeder_overload", "sudden_load_increase", "high_technical_losses"):
                target = g.fdr_ids[int(self.rng.integers(g.F))]
            elif code == "low_voltage":
                target = g.sub_ids[int(self.rng.integers(g.S))]
            elif code == "solar_fluctuation" and not g.sol_ids:
                continue
            try:
                kid = self.start(code, target, parent.severity, parent.duration_s, None, now, sim_time, parent.requested_by, parent.id)
                kids.append(kid.id)
            except ScenarioError:
                continue
        parent.meta["children"] = kids
        parent.effect_summary["children"] = kids

    def get(self, sid: str) -> Instance | None:
        return self.inst.get(sid)

    def active(self) -> list[Instance]:
        return [i for i in self.inst.values() if i.state in ("running", "paused")]

    def pause(self, sid: str, now: float) -> Instance:
        with self.lock:
            i = self._need(sid)
            if i.state == "running":
                i.run_s += now - i.last_resume_wall
                i.state = "paused"
                for k in i.meta.get("children", []):
                    self.pause(k, now)
                self.version += 1
            return i

    def resume(self, sid: str, now: float) -> Instance:
        with self.lock:
            i = self._need(sid)
            if i.state == "paused":
                i.state = "running"
                i.last_resume_wall = now
                for k in i.meta.get("children", []):
                    self.resume(k, now)
                self.version += 1
            return i

    def stop(self, sid: str, now: float, reason: str = "stopped") -> Instance:
        with self.lock:
            i = self._need(sid)
            if i.state in ("running", "paused"):
                if i.state == "running":
                    i.run_s += now - i.last_resume_wall
                i.state = "expired" if reason == "expired" else "stopped"
                i.stopped_wall = now
                for k in i.meta.get("children", []):
                    if k in self.inst:
                        self.stop(k, now, reason)
                self.version += 1
            return i

    def stop_all(self, now: float, reason: str = "stopped") -> list[Instance]:
        with self.lock:
            out = []
            for i in list(self.inst.values()):
                if i.state in ("running", "paused"):
                    out.append(self.stop(i.id, now, reason))
            return out

    def _need(self, sid: str) -> Instance:
        i = self.inst.get(sid)
        if not i:
            raise ScenarioError(f"scenario '{sid}' not found")
        return i

    def housekeeping(self, now: float) -> list[Instance]:
        """Expire finished scenarios; returns the instances that just ended."""
        ended = []
        with self.lock:
            for i in list(self.inst.values()):
                if i.state == "running" and i.duration_s is not None and i.elapsed(now) >= i.duration_s:
                    self.stop(i.id, now, reason="expired")
                    ended.append(i)
            # children of expired parents are stopped inside stop(); report them too
        return ended

    # ------------------------------------------------------------------ modifiers
    def build(self, now: float, ctx: dict | None = None) -> tuple[Modifiers, Effects]:
        g = self.g
        mods = Modifiers.neutral(g)
        eff = Effects(r_mult=np.ones(g.D))
        ctx = ctx or {}
        with self.lock:
            for inst in list(self.inst.values()):
                if inst.state != "running":
                    continue
                try:
                    self._apply(inst, inst.ramp(now), mods, eff, ctx, now)
                except Exception:  # pragma: no cover - a bad scenario must never stop the simulator
                    import logging
                    logging.getLogger("sim.scenarios").exception("scenario %s apply failed", inst.id)
        return mods, eff

    def _apply(self, inst: Instance, ramp: float, mods: Modifiers, eff: Effects, ctx: dict, now: float) -> None:
        g, c, t, p, m = self.g, inst.code, inst.target, inst.params, inst.meta
        if c == "transformer_overload":
            tgt = float(p["target_loading_pct"]) * ramp
            if m["kind"] == "distribution_transformer":
                d = g.dt_idx[t]
                mods.dt_floor_pct[0, d] = max(mods.dt_floor_pct[0, d], tgt)
                if ramp > 0.0:
                    mods.thermal_speedup[0, d] = max(mods.thermal_speedup[0, d], float(p.get("thermal_speedup", 40)))
            else:
                pi = g.ptr_idx[t]
                load_now = float(ctx.get("ptr_loading_pct", np.full(g.P, 50.0))[pi])
                if load_now > 1.0 and ramp > 0:
                    m["mult"] = float(np.clip(m["mult"] * (max(tgt, 1.0) / load_now) ** 0.6, 1.0, 5.0))
                mods.meter_mult[0, m["meters"]] *= m["mult"]
                mods.ptr_temp_boost[0, pi] += 0.0
        elif c == "feeder_overload":
            f = g.fdr_idx[t]
            mods.feeder_floor_pct[0, f] = max(mods.feeder_floor_pct[0, f], float(p["target_loading_pct"]) * ramp)
        elif c == "low_voltage":
            if self._type(t) == "substation":
                s = g.sub_idx[t]
                mods.grid_v_mult[0, s] *= 1.0 - (1.0 - float(p["voltage_pu"])) * ramp
                mods.oltc_blocked[0, g.ptr_sub == s] = True
            else:
                dts = self.dts_of(t)
                eff.r_mult[dts] *= 1.0 + (float(p["r_multiplier"]) - 1.0) * ramp
                mods.meter_mult[0, self.meters_of(t)] *= 1.0 + 0.10 * ramp
        elif c == "high_voltage":
            s = g.sub_idx[t]
            mods.grid_v_mult[0, s] *= 1.0 + (float(p["voltage_pu"]) - 1.0) * ramp
            mods.oltc_blocked[0, g.ptr_sub == s] = True
        elif c == "feeder_outage":
            eff.fault_edges.add(int(m["fault_edge"]))
        elif c == "transformer_failure":
            elapsed = inst.elapsed(now)
            ramp_s = float(p.get("ramp_s", 45))
            instant = p["mode"] == "instant_trip"
            tripped = instant or elapsed >= ramp_s
            if m["kind"] == "distribution_transformer":
                d = g.dt_idx[t]
                if not instant:
                    mods.dt_temp_boost[0, d] += 55.0 * min(1.0, elapsed / max(ramp_s, 1e-6))
                    mods.thermal_speedup[0, d] = max(mods.thermal_speedup[0, d], 80.0)
                    mods.dt_floor_pct[0, d] = max(mods.dt_floor_pct[0, d], 130.0 * min(1.0, elapsed / max(ramp_s, 1e-6)))
                if tripped:
                    mods.dt_trip[0, d] = True
                    eff.dt_out.add(d)
            else:
                pi = g.ptr_idx[t]
                if not instant:
                    mods.ptr_temp_boost[0, pi] += 50.0 * min(1.0, elapsed / max(ramp_s, 1e-6))
                if tripped:
                    mods.ptr_trip[0, pi] = True
                    eff.ptr_out.add(pi)
        elif c == "communication_failure":
            eff.comm_lost |= m["comm_assets"]
        elif c == "high_technical_losses":
            dts = self.dts_of(t)
            eff.r_mult[dts] *= 1.0 + (float(p["r_multiplier"]) - 1.0) * ramp
            mods.dt_loss_mult[0, dts] *= 1.0 + (float(p["dt_loss_multiplier"]) - 1.0) * ramp
            mods.thd_boost[0, dts] += 4.0 * ramp
        elif c == "abnormal_power_factor":
            mi = self.meters_of(t)
            target_pf = float(p["power_factor"])
            cur = np.where(np.isnan(mods.pf_override[0, mi]), g.m_pf[mi], mods.pf_override[0, mi])
            mods.pf_override[0, mi] = cur * (1.0 - ramp) + target_pf * ramp
            if p.get("mode") == "leading":
                mods.q_sign[0, mi] = -1.0
        elif c == "solar_fluctuation":
            idx = [g.sol_ids.index(t)] if t and t in g.sol_ids else list(range(len(g.sol_ids)))
            per = float(p["period_s"])
            depth = float(p["depth"]) * ramp
            ph = np.array([(i * 0.15) for i in idx])   # nearby plants see largely the same clouds (partial coherence)
            wave = 0.5 + 0.5 * np.sin(2 * math.pi * now / per + ph) * (0.6 + 0.4 * np.sin(2 * math.pi * now / (per * 0.37) + ph * 1.7))
            mods.cloud_mult[0, idx] *= np.clip(1.0 - depth * wave, 0.03, 1.0)
        elif c == "sudden_load_increase":
            mods.meter_mult[0, self.meters_of(t)] *= 1.0 + float(p["increase_pct"]) / 100.0 * ramp
        elif c == "frequency_deviation":
            sign = -1.0 if p["direction"] == "under" else 1.0
            mods.freq_offset[0] += sign * float(p["delta_hz"]) * ramp

    # ------------------------------------------------------------------ views
    def to_public(self, i: Instance, now: float) -> dict:
        remaining = None if i.duration_s is None else max(0.0, i.duration_s - i.elapsed(now))
        return {
            "scenario_id": i.id, "code": i.code, "name": i.name, "target_asset_id": i.target, "severity": i.severity, "params": i.params,
            "state": i.state, "started_at_wall": i.started_wall, "duration_s": i.duration_s, "elapsed_s": round(i.elapsed(now), 1),
            "remaining_s": None if remaining is None else round(remaining, 1), "parent_id": i.parent_id, "children": i.meta.get("children", []),
            "effect_summary": i.effect_summary, "requested_by": i.requested_by,
        }
