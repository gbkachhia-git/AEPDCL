"""DEMO 3 — feeder outage: detection, affected assets/consumers, GIS/SLD, restoration recommendation (tie <= 5 km),
human approval (ops:switch), execution ON THE SIMULATOR, restored telemetry."""
from __future__ import annotations

import pytest

from conftest import Api, wait_until

pytestmark = pytest.mark.demo

FEEDER = "FDR-SS01-02"


def _dts(operator: Api) -> list[str]:
    items = operator.j(f"/assets?type=distribution_transformer&feeder_id={FEEDER}&page_size=100")["items"]
    return sorted(i["asset_id"] for i in items)


@pytest.fixture(scope="module")
def outage(sim: Api, operator: Api, sim_guard):
    paths = sim.j(f"/switching/alternate-paths?feeder_id={FEEDER}")["paths"]
    assert paths, f"{FEEDER} has no alternate supply path in the simulator"
    sc = sim.pj("/scenarios/start", {"code": "feeder_outage", "target_asset_id": FEEDER, "severity": "high", "duration_s": 1500, "params": {}})
    sid = sc["scenario_id"]
    yield {"scenario_id": sid, "dts": _dts(operator), "paths": paths}
    sim.post("/scenarios/stop", {"scenario_id": sid})
    # the module-level restore (sim_guard) puts every switch back to the baseline


def test_d3_01_outage_detected_in_main(operator: Api, outage):
    def active():
        for o in operator.j("/outages/active")["items"]:
            if o.get("feeder_id") == FEEDER or FEEDER in str(o.get("asset_id", "")):
                return o
    o = wait_until(active, timeout=150, interval=3, what="outage detected for the feeder")
    assert o["state"] in ("active", "open", "ongoing") or o.get("start_time") or o.get("started_at")
    outage["outage"] = o


def test_d3_02_affected_assets_and_consumers(operator: Api, outage):
    o = outage["outage"]
    aff = set(o.get("affected_asset_ids") or [])
    dts = set(outage["dts"])
    assert len(dts) == 4
    assert dts <= aff or len(aff & dts) >= 1, (sorted(dts), sorted(aff)[:10])
    totals = operator.j("/outages/active")["totals"]
    assert totals["customers_affected"] > 0 and totals["dts"] >= 1
    impact = operator.j(f"/assets/{FEEDER}/impact")
    ac = impact["affected_consumers"]
    n_consumers = ac if isinstance(ac, int) else len(ac or [])
    assert n_consumers == 40, (n_consumers, impact["count_by_type"])  # 10 consumers per DT x 4 DTs
    adt = impact["affected_dts"]
    assert (adt if isinstance(adt, int) else len(adt)) == 4


def test_d3_03_gis_and_sld_show_outage(operator: Api, engineer: Api, outage):
    def gis_de():
        feats = operator.j("/gis/features?layer=distribution_transformers")["features"]
        sel = [f for f in feats if f["properties"]["asset_id"] in outage["dts"]]
        return sel if sel and all(f["properties"].get("de") or f["properties"]["status_class"] in ("deenergised", "de_energised", "outage") for f in sel) else None
    wait_until(gis_de, timeout=90, interval=3, what="GIS marking the downstream DTs de-energised")
    doc = engineer.pj("/sld/generate", {"scope": {"type": "substation", "id": "SS01"}, "save": False})["doc"]
    live = operator.pj("/sld/live", {"doc": doc})
    dead = [d for d in outage["dts"] if live["nodes"].get(d) and live["nodes"][d].get("energised") is False]
    assert dead, "SLD overlay should show at least one affected DT as de-energised"


def test_d3_04_agent_recommends_restoration(operator: Api, outage):
    run = operator.pj("/agents/runs", {"workflow": "feeder_outage", "params": {"feeder_id": FEEDER}})
    rid = run.get("id") or run.get("run_id")
    r = wait_until(lambda: (lambda x: x if (x.get("run") or x).get("status") in ("awaiting_approval", "completed", "failed") else None)(operator.j(f"/agents/runs/{rid}")),
                   timeout=300, interval=3, what="feeder_outage run")
    top = r.get("run") or r
    assert top["status"] == "awaiting_approval", (top["status"], top.get("summary"))
    assert not any(s.get("kind") == "execute" for s in r["steps"])
    props = r["proposals"]
    assert props and all(p["status"] == "pending" for p in props)
    detail = operator.j(f"/agents/proposals/{props[0]['id']}")
    outage["proposal"] = detail
    text = str(detail)
    assert "SW-TIE" in text, "the restoration plan must use a tie switch"
    # every tie suggested by the simulator for this feeder is <= 5 km
    assert all((p.get("length_km") or 0) <= 5.0 for p in outage["paths"]), outage["paths"]


def test_d3_05_engineer_cannot_approve_switching(engineer: Api, outage):
    r = engineer.post(f"/agents/proposals/{outage['proposal']['id']}/approve", {"comment": "no ops:switch"})
    assert r.status_code == 403, f"engineer (no ops:switch) must be refused, got {r.status_code}: {r.text[:200]}"


def test_d3_06_operator_approval_executes_on_simulator(operator: Api, sim: Api, outage):
    pid = outage["proposal"]["id"]
    operator.pj(f"/agents/proposals/{pid}/approve", {"comment": "e2e: approve restoration"})
    p = wait_until(lambda: (lambda x: x if x["status"] in ("executed", "failed") else None)(operator.j(f"/agents/proposals/{pid}")),
                   timeout=240, interval=3, what="restoration execution")
    assert p["status"] == "executed", p.get("execution")
    ref = p["approval_ref"]
    assert ref.startswith("APR-")
    log = sim.j("/switching/log?limit=60")
    entries = log.get("items", log)
    mine = [e for e in entries if e.get("approval_ref") == ref]
    real = [e for e in mine if not e.get("dry_run") and e.get("status") == "executed"]
    dry = [e for e in mine if e.get("dry_run")]
    assert len(real) >= 2, f"expected the approved plan to execute >= 2 switchings on the simulator, got {[(e['asset_id'], e['action'], e['status']) for e in mine]}"
    assert len(dry) >= len(real), "every real switching must be preceded by a simulator dry-run validation"
    assert all(e.get("requested_by") == "operator" for e in mine)
    assert not [e for e in mine if e.get("status") == "rejected"], [(e["asset_id"], e["action"]) for e in mine if e.get("status") == "rejected"]
    assert any(str(e["asset_id"]).startswith("SW-TIE") and e["action"] == "close" for e in real), "plan must close a tie switch"
    outage["approval_ref"] = ref


def test_d3_07_supply_restored(sim: Api, operator: Api, outage):
    def energised():
        ok = 0
        for d in outage["dts"]:
            it = sim.j(f"/telemetry/latest?asset_id={d}")["items"][0]["values"]
            if (it.get("v_pu") or 0) > 0.8 and (it.get("loading_pct") or 0) > 0:
                ok += 1
        return ok == len(outage["dts"])
    wait_until(energised, timeout=120, interval=3, what="all four DTs energised again in the simulator")
    # and the main application sees it (outage restored / affected list empty for those DTs)
    def main_ok():
        for o in operator.j("/outages/active")["items"]:
            if set(outage["dts"]) & set(o.get("affected_asset_ids") or []):
                return False
        return True
    wait_until(main_ok, timeout=150, interval=3, what="main app showing the DTs restored")
