"""Load flow on the REAL simulator network (marker `sim`; skipped when the simulator on :8001 is unreachable).

Loads the simulator's default network + telemetry through the public interfaces (tests/loadflow/sim_loader.py), then proves:
  * the whole 490-bus network converges, balances, and agrees with the simulator's own measurements (validation thresholds)
  * demo D4: a transformer-overload scenario started in the simulator shows up as a >100 % transformer in the load flow,
    is critical in the overlay, and a normal-vs-overloaded comparison reports the deviation (scenario is always stopped).
"""
from __future__ import annotations

import json
import time
import urllib.request

import pytest

from app.modules.loadflow import service as svc
from tests.loadflow import sim_loader as sim
from tests.loadflow.conftest import wipe

pytestmark = [pytest.mark.sim, pytest.mark.db]


def _sim_up() -> bool:
    try:
        sim.sim_get("/sim/status")
        return True
    except Exception:  # noqa: BLE001
        return False


def _sim_post(path: str, body: dict) -> dict:
    req = urllib.request.Request(f"{sim.SIM}{path}", data=json.dumps(body).encode(), headers={"X-API-Key": sim.KEY, "Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


@pytest.fixture(scope="module")
def real(lf_client, H):
    if not _sim_up():
        pytest.skip("simulator not reachable on :8001")
    from app.core.db import SessionLocal

    wipe()
    res = sim.load_network(lf_client, H["sysadmin"])
    assert not res["assets"]["errors"] and not res["connections"]["errors"], (res["assets"]["errors"][:2], res["connections"]["errors"][:2])
    db = SessionLocal()
    sim.load_telemetry(db, hours=1.0)
    yield db
    db.close()
    wipe()


def test_whole_network_converges_balances_and_matches_the_registry(real):
    run = svc.run_load_flow(real, scope="network")
    r = run.result
    assert run.converged and abs(r["power_balance"]["mismatch_mw"]) < 1e-6 and abs(r["power_balance"]["mismatch_mvar"]) < 1e-6
    s = r["summary"]
    assert (s["n_buses"], s["n_lines"], s["n_trafos"]) == (490, 275, 230)
    assert len([t for t in r["trafo_results"] if t["kind"] == "distribution"]) == 200 == len(r["load_results"])
    assert len([t for t in r["trafo_results"] if t["kind"] == "power"]) == 30
    assert len(r["ext_grid_results"]) == 10 and run.timings_ms["total"] < 5000        # RFP: whole network well under 5 s


def test_agrees_with_simulator_measurements(real):
    run = svc.run_load_flow(real, scope="network", options={"trace_sources": False})
    from app.modules.loadflow.validation import validate_vs_measured

    v = {m["metric"]: m for m in validate_vs_measured(real, run)["metrics"]}
    assert v["PTR 11 kV bus voltage"]["mae_pct_of_measured"] < 0.5        # tap convention + slack from measurements reproduce the OLTC result
    assert v["DT secondary (LV) voltage"]["mae_pct_of_measured"] < 0.5
    assert v["Feeder head voltage"]["mae_pct_of_measured"] < 0.5
    assert v["Feeder head active power"]["mae_pct_of_measured"] < 1.5
    assert v["Feeder technical losses (lines + DTs)"]["mae_pct_of_measured"] < 5.0
    assert v["Substation 33 kV import (sum of PTR HV P)"]["mae_pct_of_measured"] < 1.0


def _wait_loading(dt: str, above: float | None = None, below: float | None = None, timeout: float = 60.0) -> float:
    t0 = time.time()
    while time.time() - t0 < timeout:
        it = [i for i in sim.sim_get("/telemetry/latest", asset_id=dt)["items"] if i["asset_id"] == dt][0]
        v = it["values"]["loading_pct"]
        if (above is not None and v > above) or (below is not None and v < below):
            return v
        time.sleep(2)
    raise AssertionError(f"{dt} loading never crossed the threshold (last {v})")


def test_d4_normal_vs_overloaded_scenario(real, lf_client, H):
    dt = "DT-0001"
    normal = svc.run_load_flow(real, scope="network")
    st_n = svc.save_run(real, normal, name="D4 normal", baseline=True)
    sid = None
    try:
        started = _sim_post("/scenarios/start", {"code": "transformer_overload", "target_asset_id": dt, "severity": "high", "duration_s": 600, "params": {}})
        sid = started["scenario_id"]
        _wait_loading(dt, above=100.0)
        sim.load_telemetry(real, hours=0.02)                                    # ingest the abnormal state (history + latest)
        over = svc.run_load_flow(real, scope="network")
        st_o = svc.save_run(real, over, name="D4 overloaded")
        row = next(t for t in over.result["trafo_results"] if t["trafo"] == dt)
        assert row["loading_percent"] > 100 and row["level"] == "critical"
        assert any(v["element"] == dt and v["type"] == "overload" for v in over.result["violations"])
        ov = svc.overlay_for(over)
        assert ov[dt]["level"] == "critical" and ov[dt]["color"] == over.limits.colours["critical"]
        cmp_ = svc.compare_studies(real, [st_n.study_id, st_o.study_id])
        d = next(x for x in cmp_["trafos"] if x["id"] == dt)
        assert d["loading_percent_delta"][1] > 20                              # the deviation versus the normal run is reported
        assert next(h for h in cmp_["headline"] if h["metric"] == "n_critical")["delta_vs_base"][1] >= 1
        # relief options are real load-flow-verified proposals (never executed)
        relief = svc.overload_relief_options(real, dt)
        assert relief["requires_human_approval"] is True and relief["result"]["overloaded"] is True
    finally:
        _sim_post("/scenarios/stop", {"all": True})
    _wait_loading(dt, below=100.0)
    sim.load_telemetry(real, hours=0.02)
    again = svc.run_load_flow(real, scope="network")
    assert next(t for t in again.result["trafo_results"] if t["trafo"] == dt)["loading_percent"] < 100
