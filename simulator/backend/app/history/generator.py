"""Historical data generation (docs/04 §5 History): vectorised physics over time, realistic incidents, bulk COPY."""
from __future__ import annotations

import logging
import time
import uuid
from datetime import datetime, timezone
from typing import Callable

import numpy as np
from sqlalchemy import delete, insert, select, text

from .. import alarms as al
from .. import models as m
from ..db import get_engine, session_scope
from ..envelopes import iso_sec, type_ids
from ..network.catalog import default_sim_config
from ..network.grid import Grid, build_topology
from ..physics.engine import Modifiers, PhysicsEngine
from .rows import copy_blocks, copy_into

log = logging.getLogger("sim.history")
SQRT3 = 3 ** 0.5


def _dt(epoch: float) -> datetime:
    return datetime.fromtimestamp(float(epoch), tz=timezone.utc)


def _plan_incidents(g: Grid, rng: np.random.Generator, n_steps: int, res_min: int, t_start: float, cfg: dict, days: int) -> list[dict]:
    per_hr = 60 // res_min
    n = max(2, int(round(days / 7.0 * float(cfg.get("history_incidents_per_week", 2.0)))))
    kinds = ["dt_overload", "feeder_overload", "feeder_outage", "low_voltage", "transformer_failure", "comm_failure", "solar_dip"]
    probs = np.array([0.30, 0.15, 0.15, 0.10, 0.05, 0.15, 0.10])
    if not g.sol_ids:
        probs[-1] = 0.0
    probs = probs / probs.sum()
    out = []
    lo, hi = 6 * per_hr, n_steps - 3 * per_hr
    if hi <= lo:
        return out
    # guarantee representative incidents (outage, transformer failure, comm loss, overload) so analytics have data
    guaranteed = ["feeder_outage", "transformer_failure", "comm_failure", "dt_overload"] if days >= 3 else []
    n = max(n, len(guaranteed))
    for i_inc in range(n):
        k = guaranteed[i_inc] if i_inc < len(guaranteed) else str(rng.choice(kinds, p=probs))
        dur_min = {"dt_overload": (60, 180), "feeder_overload": (45, 150), "feeder_outage": (45, 240), "low_voltage": (60, 180),
                   "transformer_failure": (180, 600), "comm_failure": (30, 240), "solar_dip": (60, 180)}[k]
        dur = int(rng.integers(dur_min[0], dur_min[1] + 1)) // res_min
        s0 = int(rng.integers(lo, max(lo + 1, hi - dur)))
        if k in ("dt_overload", "feeder_overload"):  # evening peak preference: start between 17:30 and 20:00 IST
            e0 = t_start + s0 * res_min * 60
            local_midnight = np.floor((e0 + 19800) / 86400.0) * 86400.0 - 19800
            target = local_midnight + float(rng.uniform(17.5, 20.0)) * 3600.0
            s0 = int(min(hi - dur, max(lo, round((target - t_start) / (res_min * 60)))))
        inc = dict(kind=k, s0=s0, s1=min(n_steps, s0 + max(dur, 2)))
        if k == "dt_overload":
            inc.update(target=int(rng.integers(g.D)), level=float(rng.uniform(106, 142)))
        elif k == "feeder_overload":
            inc.update(target=int(rng.integers(g.F)), level=float(rng.uniform(98, 125)))
        elif k == "feeder_outage":
            inc.update(target=int(rng.integers(g.F)))
        elif k == "low_voltage":
            inc.update(target=int(rng.integers(g.S)), level=float(rng.uniform(0.86, 0.93)))
        elif k == "transformer_failure":
            inc.update(target=int(rng.integers(g.D)))
        elif k == "comm_failure":
            inc.update(target=int(rng.integers(g.F)), scope="feeder" if rng.random() < 0.5 else "dt")
            if inc["scope"] == "dt":
                inc["target"] = int(rng.integers(g.D))
        elif k == "solar_dip":
            inc.update(level=float(rng.uniform(0.15, 0.4)))
        out.append(inc)
    out.sort(key=lambda i: i["s0"])
    return out


def generate_history(days: int = 7, resolution_min: int = 15, include_meters: str = "hourly", seed: int | None = None,
                     progress: Callable[[float, int], None] | None = None) -> dict:
    t_wall0 = time.time()
    if resolution_min not in (5, 10, 15, 30, 60):
        raise ValueError("resolution_min must be one of 5,10,15,30,60")
    with session_scope() as s:
        g = Grid.load(s)
        cfgrow = s.get(m.SimConfig, "sim_config")
        cfg = {**default_sim_config(), **(cfgrow.value if cfgrow else {})}
        nrow = s.get(m.SimConfig, "network_config")
        base_seed = int((nrow.value if nrow else {}).get("seed", 1))
        sw_rows = s.execute(select(m.SwitchState)).scalars().all()
        closed = {r.asset_id: (not r.normally_open) for r in sw_rows}
    seed = base_seed if seed is None else int(seed)
    rng = np.random.default_rng(seed + 17)
    eng = PhysicsEngine(g, cfg)
    pstate = eng.new_state(seed)
    topo = build_topology(g, closed)
    step = resolution_min * 60
    per_hr = 60 // resolution_min
    t_end = float(int(time.time() // step) * step)
    n_steps = int(days * 86400 // step)
    t_start = t_end - (n_steps - 1) * step
    incidents = _plan_incidents(g, rng, n_steps, resolution_min, t_start, cfg, days)

    # wipe previous history; drop indexes during the bulk load (rebuilt in `finally`) unless Timescale owns the table
    eng_db = get_engine()
    with eng_db.begin() as c:
        for tbl in ("telemetry_history", "alarms", "events", "outages", "ami_events"):
            c.execute(text(f"DELETE FROM {tbl}"))
        timescale = c.execute(text("SELECT 1 FROM pg_extension WHERE extname='timescaledb'")).first() is not None
        if not timescale:
            c.execute(text("DROP INDEX IF EXISTS ix_telemetry_history_type_ts"))
            c.execute(text("ALTER TABLE telemetry_history DROP CONSTRAINT IF EXISTS telemetry_history_pkey"))

    ids = type_ids(g)
    chunk = per_hr * 24 * 2          # 2-day chunks: bounded memory, small COPY transactions, frequent progress updates
    events: list[dict] = []
    alarm_rows: list[dict] = []
    outage_rows: list[dict] = []
    ami_rows: list[dict] = []
    open_alarm: dict[tuple[int, int], list] = {}
    prev_level: dict[int, np.ndarray] = {}
    rows_total = 0
    raw = eng_db.raw_connection()
    try:
        for c0 in range(0, n_steps, chunk):
            c1 = min(n_steps, c0 + chunk)
            T = c1 - c0
            t = t_start + np.arange(c0, c1) * step
            mods = Modifiers.neutral(g).expand(T)
            keep: dict[str, np.ndarray] = {}

            def rng_slice(inc):
                a, b = max(inc["s0"], c0) - c0, min(inc["s1"], c1) - c0
                return (a, b) if b > a else None

            for inc in incidents:
                sl = rng_slice(inc)
                if not sl:
                    continue
                a, b = sl
                k = inc["kind"]
                if k == "dt_overload":
                    mods.dt_floor_pct[a:b, inc["target"]] = inc["level"]
                    mods.thermal_speedup[a:b, inc["target"]] = 12.0
                elif k == "feeder_overload":
                    mods.feeder_floor_pct[a:b, inc["target"]] = inc["level"]
                elif k == "feeder_outage":
                    mods.fdr_trip[a:b, inc["target"]] = True
                elif k == "low_voltage":
                    mods.grid_v_mult[a:b, inc["target"]] = inc["level"]
                    mods.oltc_blocked[a:b, g.ptr_sub == inc["target"]] = True
                elif k == "transformer_failure":
                    pre = max(0, a - 2 * per_hr)
                    mods.dt_temp_boost[pre:a, inc["target"]] = np.linspace(0, 45, a - pre) if a > pre else 0
                    mods.dt_floor_pct[pre:a, inc["target"]] = 125.0
                    mods.dt_trip[a:b, inc["target"]] = True
                elif k == "solar_dip":
                    mods.cloud_mult[a:b, :] = inc["level"]
            # communication failures -> data gaps
            if include_meters == "hourly":
                mi = np.where(np.mod(t, 3600.0) == 0)[0]            # meter rows on CLOCK hours (UTC), like the live catch-up
            elif include_meters == "daily":
                mi = np.where(np.mod(t, 86400.0) == 0)[0]
            else:
                mi = np.array([], dtype=int)
            res = eng.compute(t, pstate, topo, mods, float(step), warm=(c0 == 0), meter_t_idx=mi, sim_cfg=cfg)
            for inc in incidents:
                if inc["kind"] != "comm_failure":
                    continue
                sl = rng_slice(inc)
                if not sl:
                    continue
                a, b = sl
                if inc["scope"] == "feeder":
                    f = inc["target"]
                    keep.setdefault("feeder", np.ones((T, g.F), bool))[a:b, f] = False
                    dts = np.where(g.dt_feeder == f)[0]
                else:
                    dts = np.array([inc["target"]])
                keep.setdefault("distribution_transformer", np.ones((T, g.D), bool))[a:b, dts] = False
                mi_in = [j for j, ti in enumerate(mi) if a <= ti < b]
                if mi_in:
                    mk = keep.setdefault("smart_meter", np.ones((len(mi), g.M), bool))
                    msel = np.where(np.isin(g.m_dt, dts))[0]
                    mk[np.ix_(mi_in, msel)] = False
            ts_ht = np.array([iso_sec(x) for x in t])
            ts_m = np.array([iso_sec(t[i]) for i in mi]) if len(mi) else None
            blocks = copy_blocks(g, res, ts_ht, ts_m, keep=keep)
            if blocks:
                rows_total += copy_into(raw, blocks)
                raw.commit()
            # ---- rule alarms (vectorised edge detection with carry-over between chunks)
            for ri, rule in enumerate(al.RULES):
                blk = res.blocks.get(rule.atype)
                if not blk:
                    continue
                val, gate = al.rule_values(rule, blk)
                if val is None:
                    continue
                lv = al.levels(rule, cfg, val, gate)
                prev = prev_level.get(ri, np.zeros(lv.shape[1], dtype=np.int8))
                cols = np.nonzero(lv.any(axis=0) | (prev > 0))[0]
                for j in cols:
                    series = np.concatenate([[prev[j]], lv[:, j]])
                    key = (ri, int(j))
                    for ti in range(1, len(series)):
                        cur_l, pr_l = int(series[ti]), int(series[ti - 1])
                        v = float(val[ti - 1, j])
                        if cur_l > 0 and pr_l == 0:
                            open_alarm[key] = [float(t[ti - 1]), cur_l, v]
                        elif cur_l > 0 and key in open_alarm:
                            st = open_alarm[key]
                            if cur_l > st[1]:
                                st[1] = cur_l
                            if (rule.direction == "hi" and v > st[2]) or (rule.direction == "lo" and v < st[2]):
                                st[2] = v
                        elif cur_l == 0 and pr_l > 0 and key in open_alarm:
                            st = open_alarm.pop(key)
                            self_close(alarm_rows, events, g, ids, rule, cfg, key, st, float(t[ti - 1]))
                prev_level[ri] = lv[-1].copy()
            if progress:
                progress(min(99.0, 100.0 * c1 / n_steps), rows_total)
            time.sleep(0.02)          # yield between chunks (matters when this runs in-process, e.g. from a test or the CLI)
        # close alarms still open at the end of history
        for key, st in list(open_alarm.items()):
            ri, j = key
            self_close(alarm_rows, events, g, ids, al.RULES[ri], cfg, key, st, t_end)
        open_alarm.clear()
    finally:
        raw.close()
        if not timescale:  # always restore the keys/indexes, even when generation failed half-way (idempotent: a startup repair may have run meanwhile)
            with eng_db.begin() as c:
                have = {r[0] for r in c.execute(text("SELECT indexname FROM pg_indexes WHERE tablename='telemetry_history'"))}
                if "telemetry_history_pkey" not in have:
                    c.execute(text("ALTER TABLE telemetry_history ADD CONSTRAINT telemetry_history_pkey PRIMARY KEY (asset_id, ts)"))
                c.execute(text("CREATE INDEX IF NOT EXISTS ix_telemetry_history_type_ts ON telemetry_history (asset_type, ts)"))
        with eng_db.connect() as c:   # fresh planner statistics after a bulk load (without them the first aggregate queries pick terrible plans)
            c.execution_options(isolation_level="AUTOCOMMIT").execute(text("ANALYZE telemetry_history"))

    # ---- incident-driven events / alarms / outages / AMI events
    for inc in incidents:
        k = inc["kind"]
        ts0, ts1 = t_start + inc["s0"] * step, t_start + inc["s1"] * step
        if k == "feeder_outage":
            f = inc["target"]
            fid = g.fdr_ids[f]
            dts = np.where(g.dt_feeder == f)[0]
            _incident_outage(g, dts, fid, "feeder", "Feeder fault — breaker tripped", ts0, ts1, events, alarm_rows, outage_rows, ami_rows,
                             "feeder_outage", "feeder", 3)
            events.append(dict(ts=_dt(ts0 - 1), type="equipment_fault", severity="critical", asset_id=fid, asset_type="feeder", title=f"{fid}: fault detected, breaker {g.fdr_cb[f]} tripped", details={"historical": True}))
        elif k == "transformer_failure":
            d = inc["target"]
            did = g.dt_ids[d]
            _incident_outage(g, np.array([d]), did, "distribution_transformer", "Distribution transformer failure", ts0, ts1, events, alarm_rows, outage_rows, ami_rows,
                             "transformer_failure", "distribution_transformer", 3)
        elif k == "comm_failure":
            aid = g.fdr_ids[inc["target"]] if inc["scope"] == "feeder" else g.dt_ids[inc["target"]]
            atype = "feeder" if inc["scope"] == "feeder" else "distribution_transformer"
            events.append(dict(ts=_dt(ts0), type="comm_failure", severity="major", asset_id=aid, asset_type=atype, title=f"Communication lost with {aid}", details={"historical": True}))
            events.append(dict(ts=_dt(ts1), type="comm_restored", severity="info", asset_id=aid, asset_type=atype, title=f"Communication restored with {aid}", details={"historical": True}))
            alarm_rows.append(dict(raised_at=_dt(ts0), cleared_at=_dt(ts1), state="cleared", asset_id=aid, asset_type=atype, type="comm_failure", severity="major",
                                   value=None, threshold=None, unit=None, message=f"Communication lost with {aid}", acked=True))
    # number outages chronologically
    outage_rows.sort(key=lambda r: r["start_ts"])
    for i, r in enumerate(outage_rows, start=1):
        r["outage_id"] = f"OUT-{i:06d}"
    oid_by = {(r["asset_id"], r["start_ts"]): r["outage_id"] for r in outage_rows}
    for a in ami_rows:
        a["details"] = {"outage_id": oid_by.get((a["dt_id"], a.pop("_start")), None)}
    events.sort(key=lambda e: e["ts"])
    alarm_rows.sort(key=lambda a: a["raised_at"])
    ami_rows.sort(key=lambda a: a["ts"])
    with session_scope() as s:
        for i in range(0, len(events), 2000):
            s.execute(insert(m.SimEvent), events[i:i + 2000])
        for i in range(0, len(alarm_rows), 2000):
            s.execute(insert(m.Alarm), alarm_rows[i:i + 2000])
        if outage_rows:
            s.execute(insert(m.Outage), outage_rows)
        for i in range(0, len(ami_rows), 5000):
            s.execute(insert(m.AmiEvent), ami_rows[i:i + 5000])
        for key, val in (("registers", pstate.to_dict()), ("clock", {"sim_time": t_end})):
            row = s.get(m.RuntimeState, key)
            if row:
                row.value = val
            else:
                s.add(m.RuntimeState(key=key, value=val))
    if progress:
        progress(100.0, rows_total)
    return {"rows_written": rows_total, "from": iso_sec(t_start), "to": iso_sec(t_end), "steps": n_steps, "resolution_min": resolution_min,
            "incidents": len(incidents), "events": len(events), "alarms": len(alarm_rows), "outages": len(outage_rows),
            "seconds": round(time.time() - t_wall0, 1)}


def self_close(alarm_rows, events, g, ids, rule: al.Rule, cfg: dict, key, st, t_clear: float) -> None:
    ri, j = key
    aid = ids[rule.atype][j]
    sev_n = st[1]
    thr = al.threshold_for(rule, cfg, sev_n)
    alarm_rows.append(dict(raised_at=_dt(st[0]), cleared_at=_dt(t_clear), state="cleared", asset_id=aid, asset_type=rule.atype, type=rule.type, severity=al.SEV[sev_n],
                           value=float(st[2]), threshold=thr, unit=rule.unit, message=al.message(rule, aid, st[2], thr, sev_n), acked=True))
    if rule.type == "overload":
        events.append(dict(ts=_dt(st[0]), type="overload_started", severity=al.SEV[sev_n], asset_id=aid, asset_type=rule.atype,
                           title=f"{aid} overloaded ({st[2]:.1f} %)", details={"loading_pct": round(st[2], 2), "historical": True}))
        events.append(dict(ts=_dt(t_clear), type="overload_cleared", severity="info", asset_id=aid, asset_type=rule.atype,
                           title=f"{aid} loading back to normal", details={"historical": True}))


def _incident_outage(g, dts, scope_id, scope_type, cause, ts0, ts1, events, alarm_rows, outage_rows, ami_rows, alarm_type, atype, sev_n) -> None:
    n_cons = 0
    for d in dts:
        meters = list(range(g.m_starts[d], g.m_starts[d] + g.m_counts[d]))
        cons = [g.m_consumer[i] for i in meters if g.m_consumer[i]]
        n_cons += len(cons)
        outage_rows.append(dict(outage_id="", asset_id=g.dt_ids[d], asset_type="distribution_transformer", feeder_id=g.fdr_ids[int(g.dt_feeder[d])],
                                substation_id=g.sub_ids[int(g.dt_sub[d])], scope_asset_id=scope_id, start_ts=_dt(ts0), end_ts=_dt(ts1), state="restored", cause=cause,
                                restoration_method="repaired / manual switching (historical)", affected_consumers=len(cons), consumer_ids=cons, crew_status="completed", details={}))
        for i in meters:
            ami_rows.append(dict(ts=_dt(ts0), meter_id=g.met_ids[i], dt_id=g.dt_ids[d], type="last_gasp", details={}, _start=_dt(ts0)))
            ami_rows.append(dict(ts=_dt(ts1), meter_id=g.met_ids[i], dt_id=g.dt_ids[d], type="power_restored", details={}, _start=_dt(ts0)))
    events.append(dict(ts=_dt(ts0), type="outage_started", severity="critical" if scope_type == "feeder" else "major", asset_id=scope_id, asset_type=scope_type,
                       title=f"Outage: {scope_id} — {len(dts)} DT(s), {n_cons} consumers without supply ({cause})",
                       details={"cause": cause, "affected_consumers": n_cons, "historical": True}))
    events.append(dict(ts=_dt(ts1), type="outage_restored", severity="info", asset_id=scope_id, asset_type=scope_type,
                       title=f"Supply restored: {scope_id} — {len(dts)} DT(s)", details={"historical": True}))
    alarm_rows.append(dict(raised_at=_dt(ts0), cleared_at=_dt(ts1), state="cleared", asset_id=scope_id, asset_type=atype, type=alarm_type, severity=al.SEV[sev_n],
                           value=None, threshold=None, unit=None, message=f"{cause}: {scope_id}", acked=True))
