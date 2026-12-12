"""Scenario engine: every scenario changes the targeted telemetry as documented, and restores after stop."""
from __future__ import annotations

import time

import numpy as np
import pytest

from tests.conftest import API, KEY, tick, val

DT = "DT-0010"
FDR = "FDR-SS02-02"
SUB = "SS03"


def start(client, code, target=None, severity="medium", duration=None, **params):
    r = client.post(f"{API}/scenarios/start", headers=KEY, json={"code": code, "target_asset_id": target, "severity": severity, "duration_s": duration, "params": params})
    assert r.status_code == 200, r.text
    return r.json()


def stop(client, sid):
    r = client.post(f"{API}/scenarios/{sid}/stop", headers=KEY)
    assert r.status_code == 200, r.text
    return r.json()


def active_alarm(client, atype=None, asset=None):
    items = client.get(f"{API}/alarms?state=active&limit=1000", headers=KEY).json()["items"]
    return [a for a in items if (atype is None or a["type"] == atype) and (asset is None or a["asset_id"] == asset)]


# ------------------------------------------------------------------------------------------------ catalog / validation
def test_catalog_lists_all_14_with_param_schemas(client):
    cat = client.get(f"{API}/scenarios/catalog", headers=KEY).json()
    codes = [c["code"] for c in cat]
    assert codes == ["normal", "transformer_overload", "feeder_overload", "low_voltage", "high_voltage", "feeder_outage", "transformer_failure",
                     "communication_failure", "high_technical_losses", "abnormal_power_factor", "solar_fluctuation", "sudden_load_increase",
                     "frequency_deviation", "multi_event"]
    for c in cat:
        assert c["severity_levels"] == ["low", "medium", "high", "critical"] and "default_duration_s" in c and "requires_target" in c and "target_types" in c
        for p in c["params"]:
            assert {"key", "label", "type", "default"} <= set(p) and p["type"] in ("number", "string", "boolean", "select")
    ov = next(c for c in cat if c["code"] == "transformer_overload")
    assert ov["severity_presets"]["critical"]["target_loading_pct"] > ov["severity_presets"]["low"]["target_loading_pct"]
    assert ov["requires_target"] and "distribution_transformer" in ov["target_types"]


def test_start_validation(client):
    assert client.post(f"{API}/scenarios/start", headers=KEY, json={"code": "bogus"}).status_code == 422
    assert client.post(f"{API}/scenarios/start", headers=KEY, json={"code": "feeder_outage"}).status_code == 422                       # target required
    assert client.post(f"{API}/scenarios/start", headers=KEY, json={"code": "feeder_outage", "target_asset_id": DT}).status_code == 422  # wrong target type
    assert client.post(f"{API}/scenarios/start", headers=KEY, json={"code": "feeder_outage", "target_asset_id": "NOPE-1"}).status_code == 422
    assert client.post(f"{API}/scenarios/start", headers=KEY, json={"code": "normal", "severity": "extreme"}).status_code == 422
    assert client.post(f"{API}/scenarios/stop", headers=KEY, json={}).status_code == 422
    assert client.post(f"{API}/scenarios/SCN-999999/stop", headers=KEY).status_code == 404


# ------------------------------------------------------------------------------------------------ per-scenario effects
def test_transformer_overload_dt(client, rt):
    tick(rt, 2)
    base = val(rt, DT, "loading_pct")
    t_base = val(rt, DT, "temp_c")
    s = start(client, "transformer_overload", DT, "high", target_loading_pct=130, ramp_s=0, thermal_speedup=300)
    assert s["state"] == "running" and s["scenario_id"].startswith("SCN-") and s["effect_summary"]["description"]
    tick(rt, 4)
    assert 120 <= val(rt, DT, "loading_pct") <= 142, "loading must reach the target"
    assert val(rt, DT, "loading_pct") > base + 20
    assert val(rt, DT, "temp_c") > t_base + 1.0, "oil temperature follows I² heating"
    assert any(a["type"] == "overload" for a in active_alarm(client, "overload", DT)), "overload alarm raised on the DT"
    stop(client, s["scenario_id"])
    tick(rt, 3)
    assert val(rt, DT, "loading_pct") < 100
    assert not active_alarm(client, "overload", DT), "alarm cleared after restore"


def test_transformer_overload_power_transformer(client, rt):
    tick(rt, 2)
    ptr = "PTR-SS04-1"
    base = val(rt, ptr, "loading_pct")
    s = start(client, "transformer_overload", ptr, "medium", target_loading_pct=115, ramp_s=0)
    tick(rt, 14)                                       # feedback controller converges
    assert 105 <= val(rt, ptr, "loading_pct") <= 130 and val(rt, ptr, "loading_pct") > base * 1.3
    stop(client, s["scenario_id"])
    tick(rt, 3)
    assert val(rt, ptr, "loading_pct") < 100


def test_feeder_overload(client, rt):
    tick(rt, 2)
    base = val(rt, FDR, "loading_pct")
    s = start(client, "feeder_overload", FDR, "high", target_loading_pct=118, ramp_s=0)
    tick(rt, 3)
    assert 110 <= val(rt, FDR, "loading_pct") <= 130
    assert val(rt, FDR, "p_kw") > 0, "feeder stays energised while overloaded"
    assert active_alarm(client, "overload", FDR)
    stop(client, s["scenario_id"])
    tick(rt, 3)
    assert val(rt, FDR, "loading_pct") < 100


def test_low_voltage_substation(client, rt):
    tick(rt, 3)
    pt = "PTR-SS03-1"
    base = val(rt, pt, "v_pu")
    s = start(client, "low_voltage", SUB, "critical", voltage_pu=0.84, ramp_s=0)
    tick(rt, 3)
    low = val(rt, pt, "v_pu")
    assert low < base - 0.08 and low < 0.95
    assert [a for a in active_alarm(client, "undervoltage") if a["asset_id"].startswith(("SS03", "FDR-SS03"))], "undervoltage alarm on the affected substation"
    stop(client, s["scenario_id"])
    tick(rt, 3)
    assert val(rt, pt, "v_pu") > base - 0.03


def test_low_voltage_feeder_degraded_conductor(client, rt):
    tick(rt, 3)
    base = val(rt, FDR, "v_min_pu")
    s = start(client, "low_voltage", FDR, "critical", r_multiplier=8, ramp_s=0)
    tick(rt, 3)
    v_event = val(rt, FDR, "v_min_pu")
    assert v_event < base - 0.02
    stop(client, s["scenario_id"])
    tick(rt, 3)
    v_after = val(rt, FDR, "v_min_pu")
    assert v_after > v_event + 0.015 and v_after > base - 0.02, "voltage recovers once the conductor degradation ends (load noise ≈ ±1 %)"


def test_high_voltage(client, rt):
    tick(rt, 3)
    pt = "PTR-SS05-1"
    base = val(rt, pt, "v_pu")
    s = start(client, "high_voltage", "SS05", "high", voltage_pu=1.11, ramp_s=0)
    tick(rt, 3)
    assert val(rt, pt, "v_pu") > base + 0.06 and val(rt, pt, "v_pu") > 1.06
    assert [a for a in active_alarm(client, "overvoltage") if "SS05" in a["asset_id"]]
    stop(client, s["scenario_id"])
    tick(rt, 3)
    assert val(rt, pt, "v_pu") < base + 0.03


def test_feeder_outage_and_auto_reclose(client, rt):
    g = rt.grid
    f = "FDR-SS06-03"
    dts = [d for d in g.dt_ids if g.asset_meta[d][2] == f]
    tick(rt, 2, meters=True)
    assert val(rt, dts[0], "p_kw") > 10
    s = start(client, "feeder_outage", f, "critical", fault_segment=2)
    assert s["effect_summary"]["fault_switch"] == f"SW-{f}-02" and "restoration_hint" in s["effect_summary"]
    tick(rt, 2, meters=True)
    cb = g.fdr_cb[g.fdr_idx[f]]
    sw = {x["asset_id"]: x for x in client.get(f"{API}/switching/switches?feeder_id={f}&limit=100", headers=KEY).json()["items"]}
    assert sw[cb]["state"] == "open" and sw[cb]["trip"] is True, "protection tripped the head breaker"
    assert val(rt, f, "p_kw") == 0 and val(rt, f, "v_ll_kv") == 0
    for d in dts:
        assert val(rt, d, "loading_pct") == 0 and val(rt, d, "v_ll_kv") == 0
    meters = [g.met_ids[i] for i in range(g.m_starts[g.dt_idx[dts[0]]], g.m_starts[g.dt_idx[dts[0]]] + g.m_counts[g.dt_idx[dts[0]]])]
    assert all(val(rt, m_, "supply_ok") is False and val(rt, m_, "v_r") == 0 for m_ in meters), "meters report loss of supply"
    assert active_alarm(client, "feeder_outage", f) and active_alarm(client, "feeder_outage", f)[0]["severity"] == "critical"
    opened = client.get(f"{API}/oms/outages?state=open&feeder_id={f}", headers=KEY).json()
    assert opened["total"] == len(dts) and all(o["scope_asset_id"] == f and o["state"] == "open" for o in opened["items"])
    assert opened["items"][0]["affected_consumers"] == 10 and opened["items"][0]["cause"].startswith("Feeder fault")
    ev = client.get(f"{API}/events?type=outage_started,equipment_fault&limit=20", headers=KEY).json()["items"]
    assert any(e["asset_id"] == f and e["type"] == "outage_started" and len(e["details"]["affected_dts"]) == len(dts) for e in ev)
    ami = client.get(f"{API}/ami/events?type=last_gasp&limit=500", headers=KEY).json()["items"]
    assert {i["dt_id"] for i in ami} >= set(dts)                                   # last-gasp events from the dead meters
    assert rt.status()["totals"]["active_outages"] >= 1
    stop(client, s["scenario_id"])
    tick(rt, 2, meters=True)
    sw2 = {x["asset_id"]: x for x in client.get(f"{API}/switching/switches?feeder_id={f}&limit=100", headers=KEY).json()["items"]}
    assert sw2[cb]["state"] == "closed" and sw2[cb]["trip"] is False and sw2[cb]["operated_by"] == "auto-reclose"
    assert val(rt, dts[0], "loading_pct") > 10 and val(rt, meters[0], "supply_ok") is True
    assert not active_alarm(client, "feeder_outage", f)
    closed = client.get(f"{API}/oms/outages?state=restored&feeder_id={f}", headers=KEY).json()
    assert closed["total"] >= len(dts) and closed["items"][0]["end_ts"]


def test_transformer_failure_dt(client, rt):
    g = rt.grid
    d = "DT-0100"
    tick(rt, 2, meters=True)
    s = start(client, "transformer_failure", d, "critical", mode="instant_trip")
    tick(rt, 2, meters=True)
    assert val(rt, d, "p_kw") == 0 and val(rt, d, "v_ll_kv") == 0
    i = g.dt_idx[d]
    assert all(val(rt, g.met_ids[k], "supply_ok") is False for k in range(g.m_starts[i], g.m_starts[i] + g.m_counts[i]))
    f = g.asset_meta[d][2]
    assert val(rt, f, "p_kw") > 0, "the feeder itself stays live; only the failed DT's consumers lose supply"
    assert active_alarm(client, "transformer_failure", d)
    o = client.get(f"{API}/oms/outages?state=open", headers=KEY).json()["items"]
    assert any(x["asset_id"] == d and x["cause"] == "Distribution transformer failure" for x in o)
    stop(client, s["scenario_id"])
    tick(rt, 2, meters=True)
    assert val(rt, d, "loading_pct") > 10 and not active_alarm(client, "transformer_failure", d)


def test_transformer_failure_overheat_then_trip(client, rt):
    d = "DT-0101"
    tick(rt, 2)
    t0 = val(rt, d, "temp_c")
    s = start(client, "transformer_failure", d, "high", mode="overheat_then_trip", ramp_s=30)
    inst = rt.scen.inst[s["scenario_id"]]
    inst.run_s += 25                                    # scenario clock is wall-time; jump 25 s into the 30 s overheat ramp
    tick(rt, 4)
    assert val(rt, d, "temp_c") > t0 + 3 and val(rt, d, "loading_pct") > 100, "overheats and overloads before tripping"
    inst.run_s += 40                                    # advance the scenario clock beyond the ramp
    tick(rt, 2)
    assert val(rt, d, "loading_pct") == 0, "trips after the overheat ramp"


def test_communication_failure_stops_publishing(client, rt):
    g = rt.grid
    f = "FDR-SS07-01"
    under = {a for a, (_t, _s, ff) in g.asset_meta.items() if ff == f}
    tick(rt, 1, meters=True)
    s = start(client, "communication_failure", f, "high")
    assert s["effect_summary"]["assets"] >= 50
    msgs = tick(rt, 2, meters=True)
    published = {j for t_, j, _ in msgs if not t_.startswith("__")}          # telemetry + status frames, not events/alarms
    assert not (published & under), "no telemetry/status may be published for assets under the failed feeder"
    assert "FDR-SS07-02" in published and "FDR-SS08-01" in published, "other assets keep publishing"
    last = rt.latest[f]["ts"]
    tick(rt, 2)
    assert rt.latest[f]["ts"] == last, "`latest` freezes at the last reported value so the consumer can detect staleness"
    assert [a for a in active_alarm(client, "comm_failure") if a["asset_id"] == f]
    assert client.get(f"{API}/events?type=comm_failure&limit=5", headers=KEY).json()["items"]
    stop(client, s["scenario_id"])
    msgs = tick(rt, 1)
    assert f in {j for _t, j, _ in msgs}, "publishing resumes"


def test_communication_failure_percent_of_meters(client, rt):
    s = start(client, "communication_failure", None, "medium", percent_meters=10)
    assert s["effect_summary"]["assets"] == 200
    msgs = tick(rt, 1, meters=True)
    meters_published = [j for t, j, _ in msgs if t == "smart_meter"]
    assert len(meters_published) == 1800


def test_high_technical_losses(client, rt):
    f = "FDR-SS04-02"
    tick(rt, 3)
    base = val(rt, f, "loss_pct")
    s = start(client, "high_technical_losses", f, "critical", r_multiplier=6, dt_loss_multiplier=4, ramp_s=0)
    tick(rt, 3)
    assert val(rt, f, "loss_pct") > 2.0 * base and val(rt, f, "loss_pct") > 6
    assert val(rt, f, "thd_v_pct") is not None
    stop(client, s["scenario_id"])
    tick(rt, 3)
    assert val(rt, f, "loss_pct") < 1.5 * base + 0.5


def test_abnormal_power_factor(client, rt):
    f = "FDR-SS08-02"
    tick(rt, 3)
    base = val(rt, f, "pf")
    s = start(client, "abnormal_power_factor", f, "high", power_factor=0.68, ramp_s=0)
    tick(rt, 3)
    pf = val(rt, f, "pf")
    assert pf < 0.78 and pf < base - 0.1
    assert val(rt, f, "q_kvar") > 0.8 * val(rt, f, "p_kw") * 0.6
    stop(client, s["scenario_id"])
    tick(rt, 3)
    assert val(rt, f, "pf") > base - 0.03


def test_abnormal_power_factor_leading(client, rt):
    f = "FDR-SS09-01"
    tick(rt, 2)
    s = start(client, "abnormal_power_factor", f, "high", power_factor=0.8, mode="leading", ramp_s=0)
    tick(rt, 3)
    assert val(rt, f, "q_kvar") < val(rt, f, "p_kw") * 0.3, "leading load injects reactive power (net Q falls / goes negative)"


def test_solar_fluctuation_modulates_output(rt):
    """Engine-level: at noon the cloud-modulation changes plant output over the scenario period (wall-time driven wave)."""
    from datetime import datetime, timedelta, timezone
    from app.scenarios.catalog import resolve_params
    g = rt.grid
    noon = datetime(2026, 3, 4, 12, 0, tzinfo=timezone(timedelta(hours=5, minutes=30))).timestamp()
    inst = rt.scen.start("solar_fluctuation", None, "high", None, {"ramp_s": 0, "period_s": 60, "depth": 0.9}, 1000.0, None, "test")
    outs = []
    for k in range(12):
        mods, _eff = rt.scen.build(1000.0 + k * 5.0, {})
        res = rt.engine.compute(np.array([noon]), rt.pstate, rt.switching.topo(), mods, 5.0, commit=False, meter_t_idx=np.array([], dtype=int))
        outs.append(float(res.blocks["solar_pv"]["p_kw"].sum()))
    rt.scen.stop(inst.id, 1100.0)
    base = float(rt.engine.compute(np.array([noon]), rt.pstate, rt.switching.topo(), rt.scen.build(1200.0, {})[0], 5.0, commit=False,
                                   meter_t_idx=np.array([], dtype=int)).blocks["solar_pv"]["p_kw"].sum())
    assert min(outs) < 0.6 * base and max(outs) > 1.5 * min(outs), "output swings strongly when clouds pass"


def test_sudden_load_increase(client, rt):
    f = "FDR-SS05-04"
    tick(rt, 3)
    base = val(rt, f, "p_kw")
    s = start(client, "sudden_load_increase", f, "high", increase_pct=50, ramp_s=0)
    tick(rt, 3)
    ratio = val(rt, f, "p_kw") / base
    assert 1.3 < ratio < 1.65
    stop(client, s["scenario_id"])
    tick(rt, 3)
    assert val(rt, f, "p_kw") / base < 1.1


def test_frequency_deviation(client, rt):
    tick(rt, 3)
    base = val(rt, "SS01", "freq_hz")
    s = start(client, "frequency_deviation", None, "high", delta_hz=0.8, direction="under", ramp_s=0)
    tick(rt, 3)
    f = val(rt, "SS01", "freq_hz")
    assert f < base - 0.6 and f < 49.5
    assert val(rt, "FDR-SS01-01", "freq_hz") < 49.5 and val(rt, "DT-0001", "freq_hz") < 49.5, "frequency is a grid-wide quantity"
    assert active_alarm(client, "frequency_deviation")
    stop(client, s["scenario_id"])
    tick(rt, 3)
    assert val(rt, "SS01", "freq_hz") > 49.8 and not active_alarm(client, "frequency_deviation")
    s2 = start(client, "frequency_deviation", None, "high", delta_hz=0.7, direction="over", ramp_s=0)
    tick(rt, 3)
    assert val(rt, "SS01", "freq_hz") > 50.5
    stop(client, s2["scenario_id"])


def test_multi_event_and_normal(client, rt):
    s = start(client, "multi_event", None, "high")
    assert len(s["children"]) == 4
    act = client.get(f"{API}/scenarios?state=active", headers=KEY).json()
    assert act["total"] == 5
    tick(rt, 3)
    assert rt.status()["totals"]["active_scenarios"] == 5
    n = start(client, "normal")
    assert n["state"] in ("expired", "stopped")
    assert client.get(f"{API}/scenarios?state=active", headers=KEY).json()["total"] == 0
    allq = client.get(f"{API}/scenarios?state=all&limit=50", headers=KEY).json()["items"]
    assert any(x["scenario_id"] == s["scenario_id"] and x["state"] in ("stopped", "expired") for x in allq)


def test_multi_event_parent_stop_stops_children(client):
    s = start(client, "multi_event", None, "medium")
    assert client.get(f"{API}/scenarios?state=active", headers=KEY).json()["total"] == 1 + len(s["children"])
    stop(client, s["scenario_id"])
    assert client.get(f"{API}/scenarios?state=active", headers=KEY).json()["total"] == 0


# ------------------------------------------------------------------------------------------------ lifecycle
def test_pause_resume_stop_and_expiry(client, rt):
    tick(rt, 3)
    base = val(rt, FDR, "p_kw")
    s = start(client, "sudden_load_increase", FDR, "high", increase_pct=60, ramp_s=0)
    sid = s["scenario_id"]
    tick(rt, 2)
    boosted = val(rt, FDR, "p_kw")
    assert boosted > 1.35 * base
    p = client.post(f"{API}/scenarios/{sid}/pause", headers=KEY).json()
    assert p["state"] == "paused"
    tick(rt, 2)
    assert val(rt, FDR, "p_kw") < 1.15 * base, "paused scenario has no effect"
    r = client.post(f"{API}/scenarios/{sid}/resume", headers=KEY).json()
    assert r["state"] == "running"
    tick(rt, 2)
    assert val(rt, FDR, "p_kw") > 1.35 * base
    got = client.get(f"{API}/scenarios/{sid}", headers=KEY).json()
    assert got["state"] == "running" and got["target_metrics"]["p_kw"] > 0 and got["elapsed_s"] >= 0
    stop(client, sid)
    assert client.get(f"{API}/scenarios/{sid}", headers=KEY).json()["state"] == "stopped"
    # expiry
    s2 = start(client, "sudden_load_increase", FDR, "low", duration=1)
    assert s2["remaining_s"] is not None and s2["duration_s"] == 1
    time.sleep(1.3)
    tick(rt, 1)
    assert client.get(f"{API}/scenarios/{s2['scenario_id']}", headers=KEY).json()["state"] == "expired"
    ev = client.get(f"{API}/events?type=scenario_stopped&limit=5", headers=KEY).json()["items"]
    assert ev and ev[0]["details"]["scenario_id"] in (s2["scenario_id"], sid)


def test_ramp_is_gradual(client, rt):
    tick(rt, 2)
    base = val(rt, FDR, "p_kw")
    s = start(client, "sudden_load_increase", FDR, "high", increase_pct=80, ramp_s=1000)
    tick(rt, 2)
    early = val(rt, FDR, "p_kw")
    assert base * 0.98 < early < base * 1.1, "with a long ramp the effect barely shows at first"
    rt.scen.inst[s["scenario_id"]].run_s += 500                  # half-way through the ramp
    tick(rt, 1)
    mid = val(rt, FDR, "p_kw")
    assert base * 1.2 < mid < base * 1.6


def test_scenario_events_emitted(client, rt):
    s = start(client, "frequency_deviation", None, "low")
    stop(client, s["scenario_id"])
    ev = client.get(f"{API}/events?limit=10", headers=KEY).json()["items"]
    types = [e["type"] for e in ev]
    assert "scenario_started" in types and "scenario_stopped" in types
    e = next(e for e in ev if e["type"] == "scenario_started" and e["details"].get("scenario_id") == s["scenario_id"])
    assert e["details"]["code"] == "frequency_deviation" and e["severity"] in ("info", "warning", "major", "critical")
