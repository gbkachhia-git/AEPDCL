"""SimRuntime: the live simulation orchestrator (clock, tick pipeline, alarms, outages, events, switching, scenarios)."""
from __future__ import annotations

import asyncio
import logging
import math
import threading
import time
from datetime import datetime, timezone

import numpy as np
from sqlalchemy import delete, func, insert, select, text, update

from . import alarms as al
from . import models as m
from .config import get_settings
from .db import get_engine, session_scope
from .envelopes import build_envelopes, iso_ms, iso_sec, topic, topic_for
from .history.rows import copy_blocks, copy_into
from .network.catalog import default_sim_config
from .network.grid import Grid, Topology, build_topology, default_closed
from .physics.engine import Modifiers, PhysicsEngine, SimState
from .publishers.mqtt import MqttPublisher
from .publishers.ring import Ring, dumps
from .receivers import Receivers
from .scenarios.engine import Effects, Instance, ScenarioEngine, ScenarioError
from .switching.engine import SwitchingEngine

log = logging.getLogger("sim.runtime")


def _dt(epoch: float) -> datetime:
    return datetime.fromtimestamp(epoch, tz=timezone.utc)


class LiveAlarms:
    """Threshold + condition alarms with hysteresis. Persists to `alarms`, publishes to MQTT/WS."""

    def __init__(self, rt: "SimRuntime"):
        self.rt = rt
        self.level: dict[int, np.ndarray] = {}
        self.ids: dict[tuple[int, int], int] = {}
        self.cond: dict[tuple[str, str], tuple[int, int]] = {}   # (asset_id, type) -> (alarm_id, severity_num)

    def active_count(self) -> int:
        return len(self.ids) + len(self.cond)

    def _raise(self, aid, atype, typ, sev_num, value, thr, unit, msg, ts) -> int:
        with session_scope() as db:
            row = m.Alarm(raised_at=_dt(ts), state="active", asset_id=aid, asset_type=atype, type=typ, severity=al.SEV[sev_num],
                          value=None if value is None else float(value), threshold=thr, unit=unit, message=msg[:300])
            db.add(row)
            db.flush()
            pub = self._pub(row)
        self.rt.publish_alarm(pub)
        return row.alarm_id

    def _update(self, alarm_id, sev_num, value, msg, ts) -> None:
        with session_scope() as db:
            row = db.get(m.Alarm, alarm_id)
            if not row:
                return
            row.severity, row.value, row.message = al.SEV[sev_num], float(value) if value is not None else None, msg[:300]
            pub = self._pub(row)
        self.rt.publish_alarm(pub)

    def _clear(self, alarm_id, ts) -> None:
        with session_scope() as db:
            row = db.get(m.Alarm, alarm_id)
            if not row or row.state == "cleared":
                return
            row.state, row.cleared_at = "cleared", _dt(ts)
            pub = self._pub(row)
        self.rt.publish_alarm(pub)

    @staticmethod
    def _pub(r: m.Alarm) -> dict:
        return alarm_public(r)

    def evaluate(self, res, ts: float) -> None:
        rt, cfg, g = self.rt, self.rt.cfg, self.rt.grid
        from .envelopes import type_ids
        ids = type_ids(g)
        for ri, rule in enumerate(al.RULES):
            blk = res.blocks.get(rule.atype)
            if not blk:
                continue
            val, gate = al.rule_values(rule, blk)
            if val is None:
                continue
            val = val[0]
            gate = None if gate is None else gate[0]
            prev = self.level.get(ri)
            if prev is None or len(prev) != len(val):
                prev = np.zeros(len(val), dtype=np.int8)
            lv_raise = al.levels(rule, cfg, val, gate)
            lv_hold = al.levels(rule, cfg, val, gate, relax=rule.hyst)
            new = np.where(prev == 0, lv_raise, np.maximum(lv_raise, np.minimum(prev, lv_hold))).astype(np.int8)
            for j in np.nonzero(new != prev)[0]:
                aid = ids[rule.atype][j]
                key = (ri, int(j))
                lvl_new, lvl_old = int(new[j]), int(prev[j])
                thr = al.threshold_for(rule, cfg, max(lvl_new, 1))
                msg = al.message(rule, aid, float(val[j]), thr, lvl_new)
                if lvl_old == 0 and lvl_new > 0:
                    self.ids[key] = self._raise(aid, rule.atype, rule.type, lvl_new, val[j], thr, rule.unit, msg, ts)
                    if rule.type == "overload":
                        rt.emit_event("overload_started", al.SEV[lvl_new], aid, rule.atype, f"{aid} overloaded ({float(val[j]):.1f} %)",
                                      {"loading_pct": round(float(val[j]), 2), "threshold": thr}, ts)
                elif lvl_new > 0:
                    if key in self.ids:
                        self._update(self.ids[key], lvl_new, val[j], msg, ts)
                else:
                    aid_alarm = self.ids.pop(key, None)
                    if aid_alarm:
                        self._clear(aid_alarm, ts)
                        if rule.type == "overload":
                            rt.emit_event("overload_cleared", "info", aid, rule.atype, f"{aid} loading back to normal", {"loading_pct": round(float(val[j]), 2)}, ts)
            self.level[ri] = new

    def set_conditions(self, desired: dict[tuple[str, str], tuple], ts: float) -> None:
        """desired: (asset_id, type) -> (asset_type, severity_num, value, threshold, unit, message)."""
        for key, (atype, sev, value, thr, unit, msg) in desired.items():
            cur = self.cond.get(key)
            if cur is None:
                self.cond[key] = (self._raise(key[0], atype, key[1], sev, value, thr, unit, msg, ts), sev)
            elif cur[1] != sev:
                self._update(cur[0], sev, value, msg, ts)
                self.cond[key] = (cur[0], sev)
        for key in [k for k in self.cond if k not in desired]:
            self._clear(self.cond.pop(key)[0], ts)

    def clear_all(self, ts: float) -> None:
        for aid in list(self.ids.values()) + [v[0] for v in self.cond.values()]:
            self._clear(aid, ts)
        self.ids.clear()
        self.cond.clear()
        self.level.clear()


def alarm_public(r: m.Alarm) -> dict:
    return {"alarm_id": r.alarm_id, "raised_at": iso_sec(r.raised_at.timestamp()), "cleared_at": iso_sec(r.cleared_at.timestamp()) if r.cleared_at else None,
            "state": r.state, "asset_id": r.asset_id, "asset_type": r.asset_type, "type": r.type, "severity": r.severity, "value": r.value,
            "threshold": r.threshold, "unit": r.unit, "message": r.message, "acked": r.acked}


def event_public(r: m.SimEvent) -> dict:
    return {"event_id": r.event_id, "ts": iso_sec(r.ts.timestamp()), "type": r.type, "severity": r.severity, "asset_id": r.asset_id,
            "asset_type": r.asset_type, "title": r.title, "details": r.details or {}}


class SimRuntime:
    def __init__(self):
        self.settings = get_settings()
        self.lock = threading.RLock()
        self.loaded = False
        self.state = "stopped"
        self.cfg: dict = default_sim_config()
        self.net_cfg: dict = {}
        self.sim_time = time.time()
        self.ring = Ring(self.settings.ring_buffer_size)
        self.seq = 0
        self.latest: dict[str, dict] = {}
        self.pending_ws: list[tuple[str, str, str]] = []
        self._ws_lock = threading.Lock()
        self.receivers = Receivers()
        self.mqtt: MqttPublisher | None = None
        self.grid: Grid | None = None
        self.engine: PhysicsEngine | None = None
        self.pstate: SimState | None = None
        self.scen: ScenarioEngine | None = None
        self.switching: SwitchingEngine | None = None
        self.alarms = LiveAlarms(self)
        self.closed: dict[str, bool] = {}
        self.sw: dict[str, dict] = {}
        self.effects = Effects(r_mult=None)
        self.topo: Topology | None = None
        self.last_dt_s_kva = np.zeros(0)
        self.ptr_loading = np.zeros(0)
        self.prev_supplied: np.ndarray | None = None
        self.open_outage: dict[int, str] = {}
        self._outage_n = 0
        self.restore_note: tuple[str, float] | None = None
        self.last_meter_pub = 0.0
        self._warned_solver = 0.0
        self.last_bucket: int | None = None
        self.last_wall_tick: float | None = None
        self.last_save = 0.0
        self.tick_ms = 0.0
        self.tick_ms_avg = 0.0
        self.tick_count = 0
        self.last_api_call_at: float | None = None
        self.last_ingest_seen_at: float | None = None
        self.last_ext_client: str | None = None
        self.playback: dict | None = None
        self.history_job: dict | None = None
        self.ws_count = lambda: 0

    # ================================================================== bootstrap
    def start_services(self) -> None:
        s = self.settings
        self.mqtt = MqttPublisher(s.mqtt_host, s.mqtt_port, s.mqtt_username, s.mqtt_password, s.mqtt_enabled, on_insight=self._on_mqtt_insight,
                                  prefix=s.mqtt_prefix)
        self.mqtt.start()

    def stop_services(self) -> None:
        try:
            self.save_runtime_state()
        except Exception:
            log.exception("state save failed")
        if self.mqtt:
            self.mqtt.stop()

    def _on_mqtt_insight(self, body: dict) -> dict:
        try:
            return self.receivers.process(body, channel="mqtt", sender="mqtt")
        except Exception as e:
            from .receivers import ReceiverError
            if isinstance(e, ReceiverError):
                return {"ack": False, "error": e.detail, "status": e.status, "message_id": (body or {}).get("message_id") if isinstance(body, dict) else None}
            raise

    def load(self) -> None:
        with self.lock:
            with session_scope() as s:
                row = s.get(m.SimConfig, "sim_config")
                self.cfg = {**default_sim_config(), **(row.value if row else {})}
                nrow = s.get(m.SimConfig, "network_config")
                self.net_cfg = nrow.value if nrow else {}
                n_assets = s.execute(select(func.count()).select_from(m.Asset)).scalar_one()
                if n_assets == 0:
                    self.loaded = False
                    return
                self.grid = Grid.load(s)
                self.closed = default_closed(s)
                self.sw = {r.asset_id: {"state": r.state, "trip": r.trip, "normally_open": r.normally_open, "no_load_only": r.no_load_only,
                                        "operated_by": r.operated_by, "reason": r.reason} for r in s.execute(select(m.SwitchState)).scalars()}
                scn_max = s.execute(select(func.max(m.ScenarioRun.scenario_id))).scalar()
                out_max = s.execute(select(func.max(m.Outage.outage_id))).scalar()
                # stale runtime artefacts from a previous process
                now = datetime.now(timezone.utc)
                s.execute(update(m.ScenarioRun).where(m.ScenarioRun.state.in_(("running", "paused"))).values(state="stopped", stopped_at=now))
                s.execute(update(m.Alarm).where(m.Alarm.state == "active").values(state="cleared", cleared_at=now))
                s.execute(update(m.Outage).where(m.Outage.state == "open").values(state="restored", end_ts=now, restoration_method="simulator restart"))
                reg = s.get(m.RuntimeState, "registers")
                clock = s.get(m.RuntimeState, "clock")
            g = self.grid
            self.engine = PhysicsEngine(g, self.cfg)
            seed = int(self.net_cfg.get("seed", self.settings.sim_seed))
            self.pstate = self.engine.new_state(seed)
            if reg:
                self.pstate.load_dict(reg.value)
            self._reconcile_registers()
            self.scen = ScenarioEngine(g, start_counter=int(scn_max.split("-")[1]) if scn_max else 0, seed=seed + 1)
            self._outage_n = int(out_max.split("-")[1]) if out_max else 0
            self.switching = SwitchingEngine(self)
            self.alarms = LiveAlarms(self)
            self.effects = Effects(r_mult=np.ones(g.D))
            self.last_dt_s_kva = np.array([self._attr_peak(a) * 0.6 for a in g.dt_ids])
            self.ptr_loading = np.full(g.P, 50.0)
            self.prev_supplied = None
            self.open_outage = {}
            self.latest = {}
            self.last_bucket = None
            self.sim_time = float(clock.value.get("sim_time", time.time())) if clock else time.time()
            if self.cfg.get("start_time"):
                try:
                    self.sim_time = datetime.fromisoformat(str(self.cfg["start_time"]).replace("Z", "+00:00")).timestamp()
                except Exception:
                    pass
            self.loaded = True
            self.topo = self.switching.topo()
            self.snapshot()

    def _attr_peak(self, did: str) -> float:
        with session_scope() as s:
            a = s.get(m.Asset, did)
            return float((a.attrs or {}).get("base_peak_kva", 100.0)) if a else 100.0

    def snapshot(self) -> None:
        """Compute one non-committing step so /telemetry/latest is populated even before the sim runs."""
        if not self.loaded:
            return
        mods, eff = self.scen.build(time.time(), {})
        self.effects = eff
        topo = self._build_topology()
        res = self.engine.compute(np.array([self.sim_time]), self.pstate, topo, mods, 0.0, commit=False, meter_t_idx=np.array([0]),
                                  warm=not self.pstate.initialised, sim_cfg=self.cfg)
        envs, _ = build_envelopes(self.grid, res, 0, 0, self.seq, time.time(), self.sim_time)
        for e in envs:
            self.latest[e["asset_id"]] = e
        self.last_dt_s_kva = np.where(res.dt_supplied[0], res.blocks["distribution_transformer"]["s_kva"][0], self.last_dt_s_kva)

    def save_runtime_state(self) -> None:
        if not self.loaded or self.pstate is None:
            return
        with session_scope() as s:
            for key, val in (("registers", self.pstate.to_dict()), ("clock", {"sim_time": self.sim_time})):
                row = s.get(m.RuntimeState, key)
                if row:
                    row.value = val
                else:
                    s.add(m.RuntimeState(key=key, value=val))
        self.last_save = time.time()

    def _reconcile_registers(self) -> None:
        """Energy registers never go below what has already been STORED/published: take max(saved register, last stored history value)."""
        g, reg = self.grid, self.pstate.reg
        spec = [("m_kwh", "smart_meter", "energy_kwh", g.met_ids), ("m_kvarh", "smart_meter", "energy_kvarh", g.met_ids),
                ("dt_kwh", "distribution_transformer", "energy_kwh", g.dt_ids), ("dt_in", "distribution_transformer", "energy_input_kwh", g.dt_ids), ("dt_exp", "distribution_transformer", "energy_export_kwh", g.dt_ids),
                ("dt_kvarh", "distribution_transformer", "energy_kvarh", g.dt_ids), ("f_kwh", "feeder", "energy_kwh", g.fdr_ids),
                ("f_exp", "feeder", "energy_export_kwh", g.fdr_ids), ("f_kvarh", "feeder", "energy_kvarh", g.fdr_ids),
                ("s_kwh", "substation", "energy_kwh", g.sub_ids), ("s_exp", "substation", "energy_export_kwh", g.sub_ids),
                ("p_kwh", "power_transformer", "energy_kwh", g.ptr_ids), ("y_kwh", "solar_pv", "energy_kwh", g.sol_ids),
                ("b_dis", "bess", "energy_kwh", g.bess_ids), ("b_ch", "bess", "energy_charged_kwh", g.bess_ids)]
        with session_scope() as s:
            for name, atype, col, ids in spec:
                if not ids:
                    continue
                rows = s.execute(text(f"SELECT DISTINCT ON (asset_id) asset_id, {col} FROM telemetry_history WHERE asset_type=:t AND {col} IS NOT NULL "
                                      "ORDER BY asset_id, ts DESC"), {"t": atype}).all()
                last = {a: float(v) for a, v in rows}
                arr = reg[name]
                for i, a in enumerate(ids):
                    if a in last and last[a] > arr[i]:
                        arr[i] = last[a]

    def catch_up(self, to_epoch: float) -> None:
        """Advance the simulation clock to `to_epoch` while INTEGRATING the elapsed time (vectorised 15-min steps), and store the aligned rows —
        so the history→live boundary (and any stop/restart gap) has no energy-register jump: Δregister = ∫P dt over the whole gap."""
        t0 = self.sim_time
        if to_epoch - t0 <= 0:
            return
        if to_epoch - t0 > 90 * 86400 or self.pstate is None:
            self.sim_time = to_epoch
            return
        g, step = self.grid, 900.0
        B = np.arange(math.floor(t0 / step) * step + step, to_epoch + 1e-6, step)
        topo = self.switching.topo()
        mods = Modifiers.neutral(g)
        prev = t0
        for i in range(0, len(B), 192):
            tt = B[i:i + 192]
            dts = np.diff(np.concatenate([[prev], tt]))
            prev = float(tt[-1])
            mi = np.where(np.mod(tt, 3600.0) == 0)[0]
            res = self.engine.compute(tt, self.pstate, topo, mods, dts, meter_t_idx=mi, sim_cfg=self.cfg)
            ts_ht = np.array([iso_sec(x) for x in tt])
            blocks = copy_blocks(g, res, ts_ht, ts_ht[mi] if len(mi) else None)
            if blocks:
                raw = get_engine().raw_connection()
                try:
                    copy_into(raw, blocks)
                    raw.commit()
                except Exception:
                    raw.rollback()
                    log.exception("catch-up rows not stored")
                finally:
                    raw.close()
        if to_epoch > prev:
            self.engine.compute(np.array([to_epoch]), self.pstate, topo, mods, np.array([to_epoch - prev]), meter_t_idx=np.array([], dtype=int), sim_cfg=self.cfg)
        self.sim_time = to_epoch
        self.last_bucket = None
        self.save_runtime_state()

    # ================================================================== control
    def start(self) -> dict:
        with self.lock:
            self._need_loaded()
            if self.state == "stopped" and not self.cfg.get("start_time") and float(self.cfg.get("speed", 1.0)) == 1.0:
                self.catch_up(time.time())      # integrate the time the simulator was off so registers stay continuous (∫p dt)
            if self.state in ("stopped", "paused"):
                self.state = "running"
                self.last_wall_tick = time.time()
                self.emit_event("sim_state", "info", None, None, "Simulator started", {"speed": self.cfg.get("speed")})
                self.publish_switch_status()
            return self.status()

    def pause(self) -> dict:
        with self.lock:
            if self.state == "running":
                self.state = "paused"
                self.emit_event("sim_state", "info", None, None, "Simulator paused", {})
            return self.status()

    def resume(self) -> dict:
        with self.lock:
            self._need_loaded()
            if self.state == "paused":
                self.state = "running"
                self.last_wall_tick = time.time()
                self.emit_event("sim_state", "info", None, None, "Simulator resumed", {})
            return self.status()

    def stop(self) -> dict:
        with self.lock:
            if self.state != "stopped":
                self.state = "stopped"
                self.emit_event("sim_state", "info", None, None, "Simulator stopped", {})
                self.save_runtime_state()
            return self.status()

    def set_speed(self, factor: float) -> dict:
        with self.lock:
            self.cfg["speed"] = float(factor)
            self._save_cfg()
            return self.status()

    def update_config(self, patch: dict) -> dict:
        with self.lock:
            allowed = set(default_sim_config().keys())
            for k, v in patch.items():
                if k in allowed:
                    self.cfg[k] = v
            self._save_cfg()
            if self.engine:
                self.engine.cfg = self.cfg
            return dict(self.cfg)

    def _save_cfg(self) -> None:
        with session_scope() as s:
            row = s.get(m.SimConfig, "sim_config")
            if row:
                row.value = dict(self.cfg)
            else:
                s.add(m.SimConfig(key="sim_config", value=dict(self.cfg)))

    def _need_loaded(self) -> None:
        if not self.loaded:
            raise RuntimeError("network not generated yet (POST /network/generate)")

    # ================================================================== events / alarms / switches
    def emit_event(self, type_: str, severity: str, asset_id, asset_type, title: str, details: dict | None = None, ts: float | None = None) -> dict:
        ts = ts or self.sim_time
        with session_scope() as db:
            row = m.SimEvent(ts=_dt(ts), type=type_, severity=severity, asset_id=asset_id, asset_type=asset_type, title=title[:240], details=details or {})
            db.add(row)
            db.flush()
            pub = event_public(row)
        if self.mqtt:
            self.mqtt.publish(topic("events"), pub)
        # WS frame: top-level "type" is the FRAME kind ("event"); the event's own type is kept in `event_type` and the full object under `event`
        frame = {"type": "event", "event": pub, **{k: v for k, v in pub.items() if k != "type"}, "event_type": pub["type"]}
        self._push_ws(f"__event__|{asset_type or ''}", asset_id or "", dumps(frame))
        return pub

    def publish_alarm(self, pub: dict) -> None:
        if self.mqtt:
            self.mqtt.publish(topic("alarms"), pub)
        frame = {"type": "alarm", "alarm": pub, **{k: v for k, v in pub.items() if k != "type"}, "alarm_type": pub["type"]}
        self._push_ws(f"__alarm__|{pub.get('asset_type') or ''}", pub["asset_id"], dumps(frame))

    # outbound WebSocket queue (producers: tick thread, API threads, playback thread; consumer: async loop / tick) --------------
    def _push_ws(self, kind: str, asset_id: str, js: str) -> None:
        with self._ws_lock:
            self.pending_ws.append((kind, asset_id, js))

    def apply_switch(self, asset_id: str, closed: bool, by: str | None, reason: str | None, trip: bool, note: str | None = None) -> None:
        now = datetime.now(timezone.utc)
        with self.lock:
            self.closed[asset_id] = closed
            meta = self.sw.setdefault(asset_id, {"normally_open": False, "no_load_only": False})
            meta.update(state="closed" if closed else "open", trip=trip, operated_by=by, reason=reason)
            with session_scope() as db:
                row = db.get(m.SwitchState, asset_id)
                if row is None:
                    row = m.SwitchState(asset_id=asset_id)
                    db.add(row)
                row.state, row.trip, row.operated_by, row.operated_at, row.reason = "closed" if closed else "open", trip, by, now, reason
            if note:
                self.restore_note = (note, time.time())
            self._publish_switch(asset_id)
            self.topo = self.switching.topo()

    def _publish_switch(self, asset_id: str) -> None:
        if asset_id in self.effects.comm_lost:      # RTU unreachable: the state change cannot be reported (consumer sees stale data)
            return
        meta = self.sw.get(asset_id, {})
        self.seq += 1
        env = {"msg_id": __import__("uuid").uuid4().hex, "seq": self.seq, "ts": iso_sec(self.sim_time), "emitted_at": iso_ms(time.time()), "source": "SIM-SWITCH",
               "asset_id": asset_id, "asset_type": self.grid.switch_type.get(asset_id, "switch"), "quality": "good", "retained": True,
               "values": {"state": meta.get("state", "closed"), "trip": bool(meta.get("trip")), "operated_by": meta.get("operated_by"), "reason": meta.get("reason"),
                          "normally_open": bool(meta.get("normally_open"))}}
        s = self.ring.push_many([env])[0]
        self.latest[asset_id] = env
        if self.mqtt:
            self.mqtt.publish(topic(f"switch/{asset_id}/status"), s, retain=True)
        self._push_ws(env["asset_type"], asset_id, s)

    def publish_switch_status(self) -> None:
        if not self.loaded:
            return
        for a in self.grid.switch_ids:
            self._publish_switch(a)

    # ================================================================== scenarios
    def scenario_start(self, code: str, target: str | None, severity: str, duration_s: float | None, params: dict | None, by: str | None) -> dict:
        with self.lock:
            self._need_loaded()
            if code == "normal":
                ended = self.scen.stop_all(time.time(), reason="normal")
                for i in ended:
                    self._scenario_ended(i, "cleared by Normal Grid Operation")
            inst = self.scen.start(code, target, severity, duration_s, params, time.time(), self.sim_time, by)
            self._scenario_started(inst)
            for kid in inst.meta.get("children", []):
                self._scenario_started(self.scen.inst[kid])
            if self.state == "running":
                self.tick(0.0, kick=True)
            out = self.scen.to_public(inst, time.time())
            out["started_at"] = iso_sec(self.sim_time)
            out["sim_state"] = self.state
            if self.state != "running":
                out["note"] = "simulator is not running; the effect applies once it runs"
            return out

    def _scenario_started(self, inst: Instance) -> None:
        with session_scope() as s:
            s.merge(m.ScenarioRun(scenario_id=inst.id, code=inst.code, name=inst.name, target_asset_id=inst.target, severity=inst.severity, params=inst.params,
                                  state=inst.state if inst.state != "expired" else "stopped", parent_id=inst.parent_id, started_at=datetime.now(timezone.utc),
                                  started_sim_at=_dt(self.sim_time), duration_s=inst.duration_s, effect=inst.effect_summary, requested_by=inst.requested_by))
        sev = {"low": "info", "medium": "warning", "high": "major", "critical": "critical"}[inst.severity]
        self.emit_event("scenario_started", sev if inst.code != "normal" else "info", inst.target, self.grid.asset_meta.get(inst.target or "", (None,))[0],
                        f"Scenario started: {inst.name}" + (f" on {inst.target}" if inst.target else ""),
                        {"scenario_id": inst.id, "code": inst.code, "severity": inst.severity, "params": inst.params, "effect": inst.effect_summary})
        if inst.code == "communication_failure":
            self.emit_event("comm_failure", sev, inst.target, self.grid.asset_meta.get(inst.target or "", (None,))[0],
                            f"Communication failure: {len(inst.meta.get('comm_assets', []))} telemetry points offline", {"scenario_id": inst.id})
            self._ami_comm_events(inst.meta.get("comm_assets", set()), "comm_loss", inst.id)

    def scenario_stop(self, sid: str | None, all_: bool = False) -> dict | list:
        with self.lock:
            now = time.time()
            if all_ or sid is None:
                ended = self.scen.stop_all(now)
                for i in ended:
                    self._scenario_ended(i, "stopped")
                if self.state == "running":
                    self.tick(0.0, kick=True)
                return [self.scen.to_public(i, now) for i in ended]
            inst = self.scen.stop(sid, now)
            self._scenario_ended(inst, "stopped")
            for kid in inst.meta.get("children", []):
                if kid in self.scen.inst:
                    self._scenario_ended(self.scen.inst[kid], "stopped")
            if self.state == "running":
                self.tick(0.0, kick=True)
            return self.scen.to_public(inst, now)

    def scenario_pause(self, sid: str, resume: bool = False) -> dict:
        with self.lock:
            inst = self.scen.resume(sid, time.time()) if resume else self.scen.pause(sid, time.time())
            with session_scope() as s:
                row = s.get(m.ScenarioRun, sid)
                if row:
                    row.state = inst.state
            self.emit_event("scenario_started" if resume else "scenario_stopped", "info", inst.target, None,
                            f"Scenario {inst.name} {'resumed' if resume else 'paused'}", {"scenario_id": sid, "state": inst.state})
            if self.state == "running":
                self.tick(0.0, kick=True)
            return self.scen.to_public(inst, time.time())

    def _scenario_ended(self, inst: Instance, reason: str) -> None:
        with session_scope() as s:
            row = s.get(m.ScenarioRun, inst.id)
            if row:
                row.state, row.stopped_at = ("expired" if inst.state == "expired" else "stopped"), datetime.now(timezone.utc)
        if inst.code == "normal":
            return
        self.emit_event("scenario_stopped", "info", inst.target, self.grid.asset_meta.get(inst.target or "", (None,))[0],
                        f"Scenario {'expired' if inst.state == 'expired' else 'stopped'}: {inst.name}" + (f" on {inst.target}" if inst.target else ""),
                        {"scenario_id": inst.id, "code": inst.code, "reason": reason, "elapsed_s": round(inst.run_s, 1)})
        g = self.grid
        if inst.code == "feeder_outage":
            self._after_fault_cleared(inst)
        if inst.code == "communication_failure":
            self.emit_event("comm_restored", "info", inst.target, None, "Communication restored", {"scenario_id": inst.id})
            self._ami_comm_events(inst.meta.get("comm_assets", set()), "comm_restored", inst.id)
        self.restore_note = (f"scenario_ended:{inst.id}", time.time())

    def _after_fault_cleared(self, inst: Instance) -> None:
        g = self.grid
        f = g.fdr_idx[inst.target]
        cb = g.fdr_cb[f]
        mods, eff = self.scen.build(time.time(), {"ptr_loading_pct": self.ptr_loading})
        self.effects = eff
        if self.sw.get(cb, {}).get("trip"):
            self.sw[cb]["trip"] = False
            if inst.params.get("auto_reclose_on_stop", True) and not self.closed.get(cb, True):
                ev = self.switching.evaluate(cb, "close")
                if ev["ok"]:
                    self.apply_switch(cb, True, by="auto-reclose", reason=f"fault cleared (scenario {inst.id} ended)", trip=False, note=f"auto-reclose:{cb}")
                else:
                    self.apply_switch(cb, False, by="protection", reason="fault cleared; auto-reclose blocked", trip=False)
                    self.emit_event("switching", "warning", cb, "circuit_breaker", f"Auto-reclose of {cb} blocked",
                                    {"reasons": [x["message"] for x in ev["validation"] if not x["passed"]]})

    def _ami_comm_events(self, assets: set[str], typ: str, scn: str) -> None:
        meters = [a for a in assets if a in self.grid.met_idx][:5000]
        if not meters:
            return
        g = self.grid
        rows = [{"ts": _dt(self.sim_time), "meter_id": a, "dt_id": g.dt_ids[int(g.m_dt[g.met_idx[a]])], "type": typ, "details": {"scenario_id": scn}} for a in meters]
        with session_scope() as db:
            db.execute(insert(m.AmiEvent), rows)

    # ================================================================== topology
    def _build_topology(self) -> Topology:
        g, eff = self.grid, self.effects
        ptr_ok = np.ones(g.P, dtype=bool)
        for p in eff.ptr_out:
            ptr_ok[p] = False
        topo = None
        for _ in range(4):
            topo = build_topology(g, self.closed, ptr_ok, eff.fault_edges, eff.r_mult)
            if not topo.fault_hits:
                break
            for f, e in topo.fault_hits.items():
                cb = g.fdr_cb[f]
                if self.closed.get(cb, True):
                    self.apply_switch(cb, False, by="protection", reason=f"fault on section edge {e}", trip=True, note="protection_trip")
                    self.emit_event("equipment_fault", "critical", g.fdr_ids[f], "feeder", f"{g.fdr_ids[f]}: fault detected, breaker {cb} tripped",
                                    {"breaker": cb, "fault_switch": g.e_sw[e]})
        return topo

    # ================================================================== tick
    def tick(self, dt_wall: float, kick: bool = False) -> list[tuple[str, str, str]]:
        with self.lock:
            if not self.loaded or (self.state != "running" and not kick):
                return []
            t0 = time.perf_counter()
            t_wall = time.time()
            g = self.grid
            dt_wall = max(0.0, min(dt_wall, 3.0 * float(self.cfg.get("tick_s", 5.0))))
            dt_sim = dt_wall * float(self.cfg.get("speed", 1.0))
            self.sim_time += dt_sim
            for inst in self.scen.housekeeping(t_wall):
                self._scenario_ended(inst, "expired")
                for kid in inst.meta.get("children", []):
                    if kid in self.scen.inst and self.scen.inst[kid].state != "running":
                        self._scenario_ended(self.scen.inst[kid], "expired")
            mods, eff = self.scen.build(t_wall, {"ptr_loading_pct": self.ptr_loading})
            self.effects = eff
            topo = self._build_topology()
            self.topo = topo
            meter_iv = float(self.cfg.get("meter_interval_s", 60.0))
            bucket = int(self.sim_time // 900)
            hourly = self.last_bucket is not None and bucket != self.last_bucket and bucket % 4 == 0
            want_meter = ((t_wall - self.last_meter_pub) >= meter_iv and not kick) or hourly
            mi = np.array([0]) if want_meter else np.array([], dtype=int)
            res = self.engine.compute(np.array([self.sim_time]), self.pstate, topo, mods, dt_sim, meter_t_idx=mi,
                                      warm=not self.pstate.initialised, sim_cfg=self.cfg)
            if not res.extra["solver"].get("converged", True) and t_wall - self._warned_solver > 60:
                self._warned_solver = t_wall
                log.warning("power flow did not converge (max dV %.2e pu after %s passes) — network is beyond its voltage-stability limit; values are bounded but approximate",
                            res.extra["solver"]["max_dv_pu"], res.extra["solver"]["outer_iterations"])
            envs, self.seq = build_envelopes(g, res, 0, 0 if want_meter else None, self.seq, t_wall, self.sim_time, eff.comm_lost)
            if want_meter:
                self.last_meter_pub = t_wall
            strs = self.ring.push_many(envs)
            ws_items: list[tuple[str, str, str]] = []
            for e, s in zip(envs, strs):
                self.latest[e["asset_id"]] = e
                if self.mqtt:
                    self.mqtt.publish(topic_for(e), s)
                ws_items.append((e["asset_type"], e["asset_id"], s))
            if "distribution_transformer" in res.blocks:
                self.last_dt_s_kva = np.where(res.dt_supplied[0], res.blocks["distribution_transformer"]["s_kva"][0], self.last_dt_s_kva)
            self.ptr_loading = res.blocks["power_transformer"]["loading_pct"][0].copy()
            # alarms / conditions / outages
            self.alarms.evaluate(res, self.sim_time)
            self._conditions(res, topo, eff)
            self._track_outages(res.dt_supplied[0])
            if self.last_bucket is None:
                self.last_bucket = bucket
            elif bucket != self.last_bucket:
                self._persist(res, bucket)
                self.last_bucket = bucket
            if t_wall - self.last_save > 4:      # registers + clock are persisted every tick-ish so a hard restart never rewinds them
                self.save_runtime_state()
            if kick:
                # an API-triggered tick has nobody to broadcast to: queue everything (incl. the events/alarms it just produced) for the async loop
                for it_ in ws_items:
                    self._push_ws(*it_)
            else:
                ws_items.extend(self.drain_ws())
            self.tick_ms = (time.perf_counter() - t0) * 1000
            self.tick_count += 1
            self.tick_ms_avg += (self.tick_ms - self.tick_ms_avg) / min(self.tick_count, 50)
            return ws_items

    def _persist(self, res, bucket: int) -> None:
        ts = np.array([iso_sec(self.sim_time)])
        has_meter = bool(res.blocks.get("smart_meter"))
        blocks = copy_blocks(self.grid, res, ts, ts if (has_meter and bucket % 4 == 0) else None,
                             types=["substation", "power_transformer", "feeder", "distribution_transformer", "solar_pv", "bess"] + (["smart_meter"] if has_meter and bucket % 4 == 0 else []))
        if not blocks:
            return
        raw = get_engine().raw_connection()
        try:
            copy_into(raw, blocks)
            raw.commit()
        except Exception:
            raw.rollback()
            log.exception("persist failed (likely duplicate timestamp)")
        finally:
            raw.close()

    def _conditions(self, res, topo: Topology, eff: Effects) -> None:
        g, cfg = self.grid, self.cfg
        desired: dict = {}
        for f in range(g.F):
            if not topo.head_ok[f]:
                cb = g.fdr_cb[f]
                trip = self.sw.get(cb, {}).get("trip")
                desired[(g.fdr_ids[f], "feeder_outage")] = ("feeder", 3 if trip else 2, 0.0, None, "", f"Feeder {g.fdr_ids[f]} de-energised ({'protection trip' if trip else 'breaker open'})")
        for d in eff.dt_out:
            desired[(g.dt_ids[d], "transformer_failure")] = ("distribution_transformer", 3, None, None, "", f"Distribution transformer {g.dt_ids[d]} failed/tripped")
        for p in eff.ptr_out:
            desired[(g.ptr_ids[p], "transformer_failure")] = ("power_transformer", 3, None, None, "", f"Power transformer {g.ptr_ids[p]} failed/tripped")
        for a in eff.comm_lost:
            meta = g.asset_meta.get(a)
            if meta and meta[0] not in ("smart_meter", "consumer"):
                desired[(a, "comm_failure")] = (meta[0], 2, None, None, "", f"Communication lost with {a}")
        f_hz = float(res.freq[0])
        lo, hi = float(cfg["alarm_freq_low_hz"]), float(cfg["alarm_freq_high_hz"])
        clo, chi = float(cfg["alarm_freq_critical_low_hz"]), float(cfg["alarm_freq_critical_high_hz"])
        if f_hz <= lo or f_hz >= hi:
            sev = 3 if (f_hz <= clo or f_hz >= chi) else 2
            desired[("SYSTEM", "frequency_deviation")] = ("system", sev, f_hz, lo if f_hz <= lo else hi, "Hz", f"System frequency {f_hz:.3f} Hz outside {lo}–{hi} Hz")
        self.alarms.set_conditions(desired, self.sim_time)

    # ------------------------------------------------------------------ outages (OMS)
    def _cause(self, d: int) -> tuple[str, str, str]:
        g, eff = self.grid, self.effects
        f = int(g.dt_feeder[d])
        if d in eff.dt_out:
            return "Distribution transformer failure", g.dt_ids[d], "distribution_transformer"
        p = int(g.fdr_ptr[f])
        if p in eff.ptr_out:
            return "Power transformer failure", g.ptr_ids[p], "power_transformer"
        cb = g.fdr_cb[f]
        if not self.closed.get(cb, True):
            return ("Feeder fault — breaker tripped" if self.sw.get(cb, {}).get("trip") else "Feeder breaker open (switching)"), g.fdr_ids[f], "feeder"
        return "Section isolated by open switch", g.fdr_ids[f], "feeder"

    def _track_outages(self, supplied: np.ndarray) -> None:
        prev = self.prev_supplied
        self.prev_supplied = supplied.copy()
        if prev is None:
            return
        off = np.where(prev & ~supplied)[0]
        on = np.where(~prev & supplied)[0]
        g = self.grid
        if len(off):
            groups: dict[tuple[str, str, str], list[int]] = {}
            for d in off:
                cause, scope, stype = self._cause(int(d))
                groups.setdefault((cause, scope, stype), []).append(int(d))
            for (cause, scope, stype), dts in groups.items():
                rows, ami, ids_ = [], [], []
                n_cons = 0
                for d in dts:
                    self._outage_n += 1
                    oid = f"OUT-{self._outage_n:06d}"
                    self.open_outage[d] = oid
                    meters = [g.met_ids[i] for i in range(g.m_starts[d], g.m_starts[d] + g.m_counts[d])]
                    cons = [c for c in (g.m_consumer[i] for i in range(g.m_starts[d], g.m_starts[d] + g.m_counts[d])) if c]
                    n_cons += len(cons)
                    rows.append(dict(outage_id=oid, asset_id=g.dt_ids[d], asset_type="distribution_transformer", feeder_id=g.fdr_ids[int(g.dt_feeder[d])],
                                     substation_id=g.sub_ids[int(g.dt_sub[d])], scope_asset_id=scope, start_ts=_dt(self.sim_time), end_ts=None, state="open", cause=cause,
                                     restoration_method=None, affected_consumers=len(cons), consumer_ids=cons, crew_status="unassigned", details={}))
                    ami += [dict(ts=_dt(self.sim_time), meter_id=mt, dt_id=g.dt_ids[d], type="last_gasp", details={"outage_id": oid}) for mt in meters]
                    ids_.append(oid)
                with session_scope() as db:
                    db.execute(insert(m.Outage), rows)
                    if ami:
                        db.execute(insert(m.AmiEvent), ami)
                self.emit_event("outage_started", "critical" if stype != "distribution_transformer" else "major", scope, stype,
                                f"Outage: {scope} — {len(dts)} DT(s), {n_cons} consumers without supply ({cause})",
                                {"cause": cause, "affected_dts": [g.dt_ids[d] for d in dts], "affected_consumers": n_cons, "outage_ids": ids_})
        if len(on):
            note = self.restore_note[0] if self.restore_note and time.time() - self.restore_note[1] < 120 else "automatic (fault cleared)"
            by_scope: dict[tuple[str, str], list[int]] = {}
            ami = []
            with session_scope() as db:
                for d in on:
                    oid = self.open_outage.pop(int(d), None)
                    if not oid:
                        continue
                    row = db.get(m.Outage, oid)
                    if row:
                        row.state, row.end_ts, row.restoration_method = "restored", _dt(self.sim_time), note
                        by_scope.setdefault((row.scope_asset_id or row.asset_id, row.asset_type), []).append(int(d))
                        ami += [dict(ts=_dt(self.sim_time), meter_id=g.met_ids[i], dt_id=g.dt_ids[int(d)], type="power_restored", details={"outage_id": oid})
                                for i in range(g.m_starts[d], g.m_starts[d] + g.m_counts[d])]
                if ami:
                    db.execute(insert(m.AmiEvent), ami)
            for (scope, stype), dts in by_scope.items():
                self.emit_event("outage_restored", "info", scope, stype, f"Supply restored: {scope} — {len(dts)} DT(s) ({note})",
                                {"restored_dts": [g.dt_ids[d] for d in dts], "method": note})

    # ================================================================== status / views
    def totals(self) -> dict:
        subs = [e for e in (self.latest.get(a) for a in (self.grid.sub_ids if self.grid else [])) if e]
        gen = 0.0
        for a in (self.grid.sol_ids if self.grid else []):
            e = self.latest.get(a)
            gen += e["values"].get("p_kw", 0.0) if e else 0.0
        for a in (self.grid.bess_ids if self.grid else []):
            e = self.latest.get(a)
            gen += max(e["values"].get("p_kw", 0.0), 0.0) if e else 0.0
        outs = {self._cause(d)[1] for d in self.open_outage}
        return {"demand_kw": round(sum(e["values"].get("p_kw", 0.0) for e in subs), 1), "demand_kvar": round(sum(e["values"].get("q_kvar", 0.0) for e in subs), 1),
                "generation_kw": round(gen, 1), "active_alarms": self.alarms.active_count(), "active_outages": len(outs),
                "active_outage_dts": len(self.open_outage), "active_scenarios": len(self.scen.active()) if self.scen else 0}

    def counts(self) -> dict:
        g = self.grid
        if not g:
            return {k: 0 for k in ("substations", "feeders", "power_transformers", "distribution_transformers", "meters", "consumers", "solar", "bess", "switches")}
        return {"substations": g.S, "feeders": g.F, "power_transformers": g.P, "distribution_transformers": g.D, "meters": g.M, "consumers": g.M,
                "solar": len(g.sol_ids), "bess": len(g.bess_ids), "switches": len(g.switch_ids)}

    def status(self) -> dict:
        now = time.time()
        main_connected = bool(self.last_api_call_at and now - self.last_api_call_at < 60) or self.ws_count() > 0
        return {"state": self.state, "loaded": self.loaded, "sim_time": iso_sec(self.sim_time), "wall_time": iso_sec(now), "speed": float(self.cfg.get("speed", 1.0)),
                "tick_s": float(self.cfg.get("tick_s", 5.0)), "meter_interval_s": float(self.cfg.get("meter_interval_s", 60.0)),
                "mqtt": self.mqtt.status() if self.mqtt else {"enabled": False, "connected": False},
                "ws_clients": self.ws_count(), "counts": self.counts(), "totals": self.totals() if self.loaded else {},
                "main_app": {"last_api_call_at": iso_sec(self.last_api_call_at) if self.last_api_call_at else None,
                             "last_ingest_seen_at": iso_sec(self.last_ingest_seen_at) if self.last_ingest_seen_at else None,
                             "client": self.last_ext_client, "connected": main_connected},
                "tick_ms": round(self.tick_ms, 1), "tick_ms_avg": round(self.tick_ms_avg, 1), "seq": self.seq, "playback": self.playback,
                "history_job": self.history_job}

    def drain_ws(self) -> list[tuple[str, str, str]]:
        with self._ws_lock:          # tiny dedicated lock: never blocks behind a running tick
            items, self.pending_ws = self.pending_ws, []
        return items

    def touch_external(self, name: str, path: str) -> None:
        now = time.time()
        self.last_api_call_at = now
        self.last_ext_client = name
        if path.startswith(("/api/v1/telemetry", "/api/v1/scada", "/api/v1/ami", "/api/v1/gis", "/api/v1/network")):
            self.last_ingest_seen_at = now


# singleton -------------------------------------------------------------------------------------
runtime = SimRuntime()


async def run_loop(rt: SimRuntime, ws) -> None:
    """Asynchronous driver. Wakes every 0.2 s: runs a tick when one is due (every `tick_s`), and ALWAYS flushes the outbound WS queue so events/alarms
    raised by API calls (scenario start/stop, switching) reach WebSocket clients within ~200 ms. Also heartbeats status."""
    loop = asyncio.get_running_loop()
    last_beat = 0.0
    next_tick = 0.0
    while True:
        now = time.time()
        try:
            if rt.state == "running" and rt.loaded and now >= next_tick:
                dt_wall = now - (rt.last_wall_tick or now)
                rt.last_wall_tick = now
                next_tick = now + float(rt.cfg.get("tick_s", 5.0))
                items = await loop.run_in_executor(None, rt.tick, dt_wall)
            else:
                items = rt.drain_ws()
            if items:
                await ws.broadcast(items)
            if now - last_beat > 10:
                last_beat = now
                st = rt.status()
                if rt.mqtt:
                    rt.mqtt.publish(topic("sim/status"), {k: st[k] for k in ("state", "sim_time", "speed", "seq", "totals")} | {"counts": st["counts"]}, retain=True)
                await ws.broadcast([("__status__", "", dumps({"type": "status", **{k: st[k] for k in ("state", "sim_time", "speed", "totals")}}))])
        except Exception:  # pragma: no cover
            log.exception("sim loop error")
        await asyncio.sleep(0.2)
