"""Switching engine: validation rules, execution, alternate paths and the restoration workflow of an outaged feeder."""
from __future__ import annotations

from tests.conftest import API, KEY, tick, val


def cmd(client, asset, action, **kw):
    r = client.post(f"{API}/switching/command", headers=KEY, json={"asset_id": asset, "action": action, "requested_by": "pytest", **kw})
    assert r.status_code == 200, r.text
    return r.json()


def rule(res, name):
    return next(v for v in res["validation"] if v["rule"] == name)


def switches(client, feeder):
    return {x["asset_id"]: x for x in client.get(f"{API}/switching/switches?feeder_id={feeder}&limit=100", headers=KEY).json()["items"]}


def first_tie(client):
    a = client.get(f"{API}/network/assets/SW-TIE-001", headers=KEY).json()
    return "SW-TIE-001", a["attrs"]["feeder_a"], a["attrs"]["feeder_b"], a["attrs"]


# ------------------------------------------------------------------------------------------------ rules
def test_isolator_requires_open_breaker(client, rt):
    f = "FDR-SS01-02"
    cb, iso = f"CB-SS01-02", f"ISO-SS01-02"
    r = cmd(client, iso, "open")
    assert r["status"] == "rejected" and rule(r, "isolator_requires_open_breaker")["passed"] is False
    assert switches(client, f)[iso]["state"] == "closed", "rejected command must not change state"
    ok = cmd(client, cb, "open", reason="planned shutdown")
    assert ok["status"] == "executed" and ok["new_state"] == "open" and ok["de_energized_assets"], "opening the breaker de-energises the feeder"
    assert all(d.startswith("DT-") for d in ok["de_energized_assets"]) and len(ok["de_energized_assets"]) == 4
    r2 = cmd(client, iso, "open")
    assert r2["status"] == "executed" and rule(r2, "isolator_requires_open_breaker")["passed"] is True
    tick(rt, 1)
    assert val(rt, f, "p_kw") == 0
    assert switches(client, f)[iso]["state"] == "open"
    # re-close order: breaker cannot... isolator first, then breaker
    assert cmd(client, iso, "close")["status"] == "executed"
    back = cmd(client, cb, "close")
    assert back["status"] == "executed" and len(back["restored_assets"]) == 4
    tick(rt, 1)
    assert val(rt, f, "p_kw") > 0


def test_state_change_and_unknown_and_not_switchable(client):
    r = cmd(client, "CB-SS01-01", "close")
    assert r["status"] == "rejected" and rule(r, "state_change")["passed"] is False and "already closed" in r["reasons"][0]
    u = cmd(client, "NOPE-99", "open")
    assert u["status"] == "rejected" and rule(u, "asset_exists")["passed"] is False
    n = cmd(client, "DT-0001", "open")
    assert n["status"] == "rejected" and rule(n, "switchable_type")["passed"] is False
    assert client.post(f"{API}/switching/command", headers=KEY, json={"asset_id": "CB-SS01-01", "action": "toggle"}).status_code == 422


def test_radial_rule_rejects_parallelling_two_live_sources(client, rt):
    tie, fa, fb, _ = first_tie(client)
    r = cmd(client, tie, "close")
    assert r["status"] == "rejected"
    v = rule(r, "radial_no_loop")
    assert v["passed"] is False and "loop" in v["message"].lower()
    assert switches(client, fa)[tie]["state"] == "open"


def test_dry_run_changes_nothing(client, rt):
    f = "FDR-SS02-01"
    sw = f"SW-{f}-01"
    r = cmd(client, sw, "open", dry_run=True)
    assert r["status"] == "simulated" and r["new_state"] == "open" and r["executed_at"] is None
    assert switches(client, f)[sw]["state"] == "closed"
    assert r["de_energized_assets"], "dry run reports the consequence (downstream DTs would lose supply)"


def test_command_id_idempotent_replay(client, rt):
    sw = "SW-FDR-SS03-01-01"
    first = cmd(client, sw, "open", command_id="CMD-TEST-IDEMP-1")
    assert first["status"] == "executed"
    again = cmd(client, sw, "open", command_id="CMD-TEST-IDEMP-1")
    assert again["status"] == "executed" and again["idempotent_replay"] is True and again["command_id"] == "CMD-TEST-IDEMP-1"
    log = client.get(f"{API}/switching/log?asset_id={sw}", headers=KEY).json()["items"]
    assert sum(1 for x in log if x["command_id"] == "CMD-TEST-IDEMP-1") == 1
    assert log[0]["requested_by"] == "pytest" and log[0]["result"]["status"] == "executed"
    ev = client.get(f"{API}/events?type=switching&limit=5", headers=KEY).json()["items"]
    assert ev[0]["asset_id"] == sw and ev[0]["details"]["command_id"] == "CMD-TEST-IDEMP-1"


def test_switch_status_published_and_listed(client, rt):
    sw = "SW-FDR-SS04-01-01"
    cmd(client, sw, "open", approval_ref="APR-123", reason="isolate section")
    rec = switches(client, "FDR-SS04-01")[sw]
    assert rec["state"] == "open" and rec["operated_by"] == "pytest" and rec["reason"] == "isolate section"
    env = client.get(f"{API}/telemetry/latest?asset_id={sw}&asset_type=switch", headers=KEY).json()["items"][0]
    assert env["retained"] and env["values"]["state"] == "open" and env["source"] == "SIM-SWITCH"
    log = client.get(f"{API}/switching/log?limit=5", headers=KEY).json()["items"]
    assert any(x["approval_ref"] == "APR-123" for x in log)


def test_opening_sectionaliser_cuts_downstream_and_closing_restores(client, rt):
    f = "FDR-SS05-01"
    sw = f"SW-{f}-02"
    r = cmd(client, sw, "open")
    assert r["status"] == "executed"
    dts = r["de_energized_assets"]
    assert len(dts) == 2, "DT3 and DT4 are downstream of section 2"
    tick(rt, 1)
    assert all(val(rt, d, "loading_pct") == 0 for d in dts)
    back = cmd(client, sw, "close")
    assert sorted(back["restored_assets"]) == sorted(dts)
    tick(rt, 1)
    assert all(val(rt, d, "loading_pct") > 5 for d in dts)


# ------------------------------------------------------------------------------------------------ restoration workflow
def test_alternate_paths_endpoint(client, rt):
    tie, fa, fb, attrs = first_tie(client)
    p = client.get(f"{API}/switching/alternate-paths?feeder_id={fa}", headers=KEY).json()
    assert p["feeder_id"] == fa and p["paths"]
    path = next(x for x in p["paths"] if x["tie_switch_id"] == tie)
    assert path["neighbour_feeder_id"] == fb and path["tie_state"] == "open" and path["neighbour_energised"] is True
    assert path["restorable_dts"] and all(d.startswith("DT-") for d in path["restorable_dts"])
    for k in ("spare_capacity_kva", "restorable_load_kva", "feasible", "neighbour_loading_pct", "neighbour_substation_id"):
        assert k in path
    assert client.get(f"{API}/switching/alternate-paths?feeder_id=NOPE", headers=KEY).status_code == 404


def test_full_restoration_workflow_isolate_reclose_tie(client, rt):
    tie, fa, fb, attrs = first_tie(client)
    g = rt.grid
    dts_a = [d for d in g.dt_ids if g.asset_meta[d][2] == fa]
    assert len(dts_a) == 4
    cb = g.fdr_cb[g.fdr_idx[fa]]
    pre_b = {d: val(rt, d, "loading_pct") for d in dts_a}
    tick(rt, 2)
    s = client.post(f"{API}/scenarios/start", headers=KEY, json={"code": "feeder_outage", "target_asset_id": fa, "severity": "critical", "params": {"fault_segment": 2}}).json()
    fault_sw = s["effect_summary"]["fault_switch"]
    assert fault_sw == f"SW-{fa}-02"
    tick(rt, 2, meters=True)
    assert switches(client, fa)[cb]["trip"] is True
    assert all(val(rt, d, "loading_pct") == 0 for d in dts_a)
    nb_before = val(rt, fb, "loading_pct")
    paths = client.get(f"{API}/switching/alternate-paths?feeder_id={fa}", headers=KEY).json()["paths"]
    assert any(p["tie_switch_id"] == tie for p in paths)

    # 1) re-closing the breaker onto the fault is refused
    bad = cmd(client, cb, "close")
    assert bad["status"] == "rejected" and rule(bad, "no_fault_energization")["passed"] is False
    # 2) isolate the faulted section
    iso = cmd(client, fault_sw, "open")
    assert iso["status"] == "executed" and iso["restored_assets"] == []
    # 3) re-close the breaker -> upstream DTs (1,2) restored
    rec = cmd(client, cb, "close")
    assert rec["status"] == "executed" and sorted(rec["restored_assets"]) == sorted(dts_a[:2]), rec
    assert rule(rec, "no_fault_energization")["passed"] is True
    # 4) close the tie -> downstream DTs (3,4) back-fed from the neighbour feeder
    tr = cmd(client, tie, "close")
    assert tr["status"] == "executed" and sorted(tr["restored_assets"]) == sorted(dts_a[2:]), tr
    assert rule(tr, "alternate_source_capacity")["passed"] is True and "kVA" in rule(tr, "alternate_source_capacity")["message"]
    tick(rt, 2, meters=True)
    assert all(val(rt, d, "loading_pct") > 5 and val(rt, d, "v_ll_kv") > 0.35 for d in dts_a), "all DTs energised again"
    assert val(rt, fb, "loading_pct") > nb_before + 3, "neighbour feeder now carries the restored load"
    assert val(rt, fb, "p_kw") > 0
    # outage records closed with the switching method recorded
    open_now = client.get(f"{API}/oms/outages?state=open&feeder_id={fa}", headers=KEY).json()
    assert open_now["total"] == 0
    done = client.get(f"{API}/oms/outages?state=restored&feeder_id={fa}", headers=KEY).json()["items"]
    assert len(done) >= 4 and all(o["end_ts"] for o in done)
    assert any("switching" in (o["restoration_method"] or "") for o in done)
    ev = client.get(f"{API}/events?type=outage_restored&limit=10", headers=KEY).json()["items"]
    assert any(e["asset_id"] == fa for e in ev)
    # ending the scenario clears the fault; the feeder stays healthy (no loop: section isolated by the open switch)
    client.post(f"{API}/scenarios/{s['scenario_id']}/stop", headers=KEY)
    tick(rt, 2)
    assert val(rt, fa, "loading_pct") > 5 and val(rt, fb, "loading_pct") > nb_before + 3
    assert not [a for a in client.get(f"{API}/alarms?state=active&limit=500", headers=KEY).json()["items"] if a["type"] == "feeder_outage" and a["asset_id"] == fa]


def test_power_transformer_failure_blocks_breaker_close(client, rt):
    s = client.post(f"{API}/scenarios/start", headers=KEY, json={"code": "transformer_failure", "target_asset_id": "PTR-SS06-3", "severity": "critical",
                                                                    "params": {"mode": "instant_trip"}}).json()
    tick(rt, 2)
    g = rt.grid
    fl = [f for f in g.fdr_ids if g.fdr_ptr[g.fdr_idx[f]] == g.ptr_idx["PTR-SS06-3"]]
    assert fl and all(val(rt, f, "p_kw") == 0 for f in fl), "feeders on the failed transformer's section are dead"
    cb = g.fdr_cb[g.fdr_idx[fl[0]]]
    opened = cmd(client, cb, "open")
    assert opened["status"] in ("executed", "rejected")
    if opened["status"] == "executed":
        r = cmd(client, cb, "close")
        assert r["status"] == "rejected" and rule(r, "source_available")["passed"] is False
    client.post(f"{API}/scenarios/{s['scenario_id']}/stop", headers=KEY)
