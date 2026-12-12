"""Model builder + load-flow API on the factory network. Numbers returned by the API are RE-COMPUTED independently in the tests."""
from __future__ import annotations

import cmath
import math

import pytest

from app.modules.loadflow import service as svc
from app.modules.loadflow.model_builder import BuildOptions, build_model
from tests.loadflow.conftest import DT_LOAD_KW, T0, hours, put_telemetry, seed_telemetry

pytestmark = pytest.mark.db


def run_api(client, H, user="engineer", **body):
    r = client.post("/api/v1/loadflow/run", json=body, headers=H[user])
    assert r.status_code == 200, r.text
    return r.json()


# ------------------------------------------------------------------------------------------------ builder
def test_builder_maps_registry_to_a_complete_model(net, db):
    b = build_model(db, BuildOptions())
    m = b.model
    assert len(m.buses) == 12            # 33 kV bus, 11 kV bus, 2 feeder heads, 4 x (HV tap + LV)
    assert len(m.lines) == 7             # 2 head lines + 4 feeder->DT + 1 tie
    assert len(m.trafos) == 5            # PTR + 4 DT
    assert len(m.loads) == 4 and len(m.ext_grids) == 1
    assert not [i for i in m.validate() if i.level == "error"]
    tie = next(s for s in m.switches if s.asset_id == "SW-TIE-001")
    assert tie.closed is False           # normally-open tie is modelled as an OPEN line switch
    ptr = next(t for t in m.trafos if t.kind == "power")
    assert (ptr.vn_hv_kv, ptr.vn_lv_kv) == (33.0, 11.0) and ptr.tap_side == "lv"  # simulator convention (validated on real data)
    # loads come from the measurements, not from rating
    assert sum(l.p_mw for l in m.loads) == pytest.approx(sum(DT_LOAD_KW.values()) / 1000.0)
    assert b.snapshot["dt_loads_measured"] == 4


def test_missing_telemetry_uses_flagged_fallbacks(lf_client, H, db):
    from tests.factories import load_sample_network
    from tests.loadflow.conftest import wipe

    wipe()
    load_sample_network(lf_client, H["sysadmin"])
    b = build_model(db, BuildOptions())
    els = {f["element"] for f in b.fallbacks}
    assert {"DT-0001", "DT-0002", "DT-0003", "DT-0004"} <= els                  # every DT load is a documented fallback
    assert any("slack" in f["reason"] or f["element"] == "GS-01" for f in b.fallbacks)
    assert sum(l.p_mw for l in b.model.loads) == pytest.approx(4 * 0.5 * 0.5 * 0.92)  # 50 % of 500 kVA at pf 0.92 each
    db.rollback()  # end the read transaction before TRUNCATE (otherwise the wipe waits for this session forever)
    wipe()


# ------------------------------------------------------------------------------------------------ API: physics recomputed
def test_run_balance_and_independent_physics(net, lf_client, H, db):
    out = run_api(lf_client, H, scope="network")
    assert out["converged"] and out["data_class"] == "calculated"
    res = out["result"]
    pb = res["power_balance"]
    # (1) balance recomputed from the element rows, not read from the summary
    gen = sum(e["p_mw"] for e in res["ext_grid_results"]) + sum(d["p_mw"] for d in res["der_results"])
    load = sum(l["p_mw"] for l in res["load_results"])
    loss = sum(x["pl_mw"] for x in res["line_results"]) + sum(x["pl_mw"] for x in res["trafo_results"])
    assert abs(gen - load - loss) < 1e-6
    assert abs(pb["mismatch_mw"]) < 1e-6 and abs(pb["mismatch_mvar"]) < 1e-6
    # (2) served load equals the measured load
    assert load == pytest.approx(sum(DT_LOAD_KW.values()) / 1000.0, rel=1e-9)
    # (3) every line segment re-solved from its own sending-end P,Q with the model's R,X  (V_to = V_from - Z * conj(S/V), per phase)
    run = svc.run_load_flow(db, scope="network")
    bus = {b["bus"]: b for b in run.result["bus_results"]}
    checked = 0
    for ln in run.model.lines:
        r = next(x for x in run.result["line_results"] if x["line"] == ln.id)
        if r["status"] != "energized" or abs(r["p_from_mw"]) < 1e-6:
            continue
        vn = run.model.bus(ln.from_bus).vn_kv
        vf = bus[ln.from_bus]["vm_pu"] * vn / math.sqrt(3) * cmath.exp(1j * math.radians(bus[ln.from_bus]["va_deg"]))
        s_ph = complex(r["p_from_mw"], r["q_from_mvar"]) / 3.0
        i = (s_ph / vf).conjugate()
        z = complex(ln.r_ohm_per_km, ln.x_ohm_per_km) * ln.length_km  # ohm;  MVA / kV = kA;  ohm * kA = kV
        vt = vf - z * i
        assert abs(abs(vt) * math.sqrt(3) / vn - bus[ln.to_bus]["vm_pu"]) < 2e-4, ln.id
        checked += 1
    assert checked >= 4
    # (4) line loading is the current over the model's rating
    for ln in run.model.lines:
        r = next(x for x in run.result["line_results"] if x["line"] == ln.id)
        if r["status"] == "energized" and r["i_ka"]:
            assert r["loading_percent"] == pytest.approx(100.0 * max(r["i_from_ka"], r["i_to_ka"]) / (ln.max_i_ka * ln.parallel), rel=1e-6)
    # (5) transformer loading ~ apparent power over rating (current vs power based: a few percent apart at most)
    for t in run.result["trafo_results"]:
        if t["kind"] == "distribution":
            s = math.hypot(t["p_lv_mw"], t["q_lv_mvar"]) / t["sn_mva"] * 100
            assert abs(t["loading_percent"] - s) < 6.0


def test_losses_and_source_attribution_close(net, lf_client, H):
    res = run_api(lf_client, H, scope="network")["result"]
    sources = res["source_contribution"]
    assert sum(s["share_pct"] for s in sources if s["kind"] == "grid") == pytest.approx(100.0, abs=1e-6)
    traced = sum(a["p_mw"] for a in res["load_attribution"])
    assert traced == pytest.approx(sum(l["p_mw"] for l in res["load_results"]), rel=1e-6)
    for a in res["load_attribution"]:
        assert sum(s["share_pct"] for s in a["sources"]) == pytest.approx(100.0, abs=1e-6)


def test_scopes_and_focus(net, lf_client, H):
    sub = run_api(lf_client, H, scope="substation", scope_id="SS01")
    fdr = run_api(lf_client, H, scope="feeder", scope_id="FDR-SS01-01")
    assert sub["result"]["summary"]["n_buses"] == fdr["result"]["summary"]["n_buses"]  # a feeder is solved inside its substation network
    foc = [b for b in fdr["result"]["bus_results"] if b["in_focus"]]
    assert 0 < len(foc) < len(fdr["result"]["bus_results"])
    assert {l["feeder_id"] for l in fdr["result"]["line_results"] if l["in_focus"]} == {"FDR-SS01-01"}
    bad = lf_client.post("/api/v1/loadflow/run", json={"scope": "feeder", "scope_id": "NOPE"}, headers=H["engineer"])
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "loadflow_error"
    miss = lf_client.post("/api/v1/loadflow/run", json={"scope": "feeder"}, headers=H["engineer"])
    assert miss.status_code == 422


def test_historical_timestamp_selects_the_right_snapshot(net, lf_client, H, db):
    t1 = T0 + hours(2)
    seed_telemetry(db, t1, scale=2.0, latest=True)  # later, double load, becomes 'latest'
    old = run_api(lf_client, H, scope="network", ts=(T0 + hours(0.25)).isoformat())
    new = run_api(lf_client, H, scope="network")
    hist2 = run_api(lf_client, H, scope="network", ts=(t1 + hours(0.1)).isoformat())
    base = sum(DT_LOAD_KW.values()) / 1000.0
    assert old["snapshot"]["mode"] == "historical" and old["result"]["summary"]["total_load_mw"] == pytest.approx(base)
    assert new["snapshot"]["mode"] == "latest" and new["result"]["summary"]["total_load_mw"] == pytest.approx(2 * base)
    assert hist2["result"]["summary"]["total_load_mw"] == pytest.approx(2 * base)
    none = run_api(lf_client, H, scope="network", ts=(T0 - hours(5)).isoformat())  # before any data -> documented fallbacks, flagged
    assert len(none["fallbacks"]) >= 4


def test_open_breaker_deenergises_feeder_and_tie_closure_restores(net, lf_client, H, db):
    from sqlalchemy import text

    db.execute(text("UPDATE assets SET switch_state='open' WHERE asset_id='CB-SS01-02'"))
    db.commit()
    out = run_api(lf_client, H, scope="network")["result"]
    unserved = out["power_balance"]["unserved_load_mw"]
    assert unserved == pytest.approx((DT_LOAD_KW["DT-0003"] + DT_LOAD_KW["DT-0004"]) / 1000.0)
    assert {b["bus"] for b in out["bus_results"] if b["status"] == "de_energized"} >= {"DT-0003.LV", "DT-0004.LV"}
    ov = lf_client.get(f"/api/v1/loadflow/studies/{run_api(lf_client, H, scope='network')['study_id']}/overlay", headers=H["engineer"]).json()["overlay"]
    assert ov["FDR-SS01-02"]["level"] == "de_energized" and ov["DT-0003"]["level"] == "de_energized"
    run = svc.run_load_flow(db, scope="network", mods=[{"op": "set_switch", "switch": "SW-TIE-001", "closed": True}])
    assert run.converged and run.result["power_balance"]["unserved_load_mw"] == pytest.approx(0.0, abs=1e-9)  # restored through the tie
    db.execute(text("UPDATE assets SET switch_state='closed' WHERE asset_id='CB-SS01-02'"))
    db.commit()


def test_limits_override_changes_classification_not_numbers(net, lf_client, H):
    a = run_api(lf_client, H, scope="network")
    b = run_api(lf_client, H, scope="network", limits={"voltage_normal_low": 1.03, "voltage_warning_low": 0.99})
    assert a["result"]["summary"]["min_vm_pu"] == pytest.approx(b["result"]["summary"]["min_vm_pu"])
    assert b["result"]["summary"]["n_violations"] > a["result"]["summary"]["n_violations"]
    assert any(v["type"] == "undervoltage" for v in b["result"]["violations"])


def test_overload_is_flagged_critical_in_result_and_overlay(net, db):
    run = svc.run_load_flow(db, scope="network", mods=[{"op": "scale_load", "target": {"feeder_id": "FDR-SS01-01"}, "factor": 4.5}])
    dt = next(t for t in run.result["trafo_results"] if t["trafo"] == "DT-0001")
    assert dt["loading_percent"] > 100 and dt["level"] == "critical"
    assert any(v["element"] == "DT-0001" and v["type"] == "overload" for v in run.result["violations"])
    assert svc.overlay_for(run)["DT-0001"]["level"] == "critical"


def test_faults_endpoint_levels_decrease_downstream(net, lf_client, H):
    r = lf_client.get("/api/v1/loadflow/faults?scope=network", headers=H["engineer"])
    assert r.status_code == 200
    ik = {b["bus"]: b["ikss_ka"]["3ph"] for b in r.json()["result"]["buses"]}
    assert ik["BUS-SS01-33"] > 0 and ik["BUS-SS01-A"] > 0
    assert ik["DT-0001.HV"] < ik["BUS-SS01-A"]                      # impedance of the feeder lowers the fault level
    assert all(v >= b["ikss_ka"]["2ph"] * 1.1 for b in r.json()["result"]["buses"] for v in [b["ikss_ka"]["3ph"]])  # I2 = sqrt(3)/2 I3


def test_rbac_matrix(net, lf_client, H):
    body = {"scope": "network"}
    assert lf_client.post("/api/v1/loadflow/run", json=body, headers=H["operator"]).status_code == 403   # read-only role
    assert lf_client.get("/api/v1/loadflow/scopes", headers=H["operator"]).status_code == 200
    assert lf_client.get("/api/v1/loadflow/scopes", headers=H["viewer"]).status_code == 403
    assert lf_client.post("/api/v1/loadflow/run", json=body).status_code == 401
    assert lf_client.post("/api/v1/whatif/preview", json={"scope": "network", "mods": [{"op": "scale_load", "factor": 1.1}]}, headers=H["operator"]).status_code == 403
    assert lf_client.post("/api/v1/loadflow/run", json=body, headers=H["engineer"]).status_code == 200
