"""DEMO 2 — transformer overload: simulator scenario -> main detects -> GIS/SLD/load-flow -> agent investigation ->
human approval -> publish -> the simulator's receiver really stored the message (checksum verified)."""
from __future__ import annotations

import pytest

from conftest import Api, sha256_canonical, wait_until

pytestmark = pytest.mark.demo

DT = "DT-0042"


def _loading(api: Api, asset: str) -> float | None:
    items = api.j(f"/telemetry/latest?asset_ids={asset}")["items"]
    return items[0]["values"].get("loading_pct") if items else None


@pytest.fixture(scope="module")
def overload(sim: Api, operator: Api, sim_guard):
    """Start the simulator scenario once for the whole module; always stop it afterwards."""
    asset = operator.j(f"/assets/{DT}")
    sc = sim.pj("/scenarios/start", {"code": "transformer_overload", "target_asset_id": DT, "severity": "high", "duration_s": 1500,
                                      "params": {"target_loading_pct": 150, "ramp_s": 10}})
    sid = sc["scenario_id"]
    yield {"scenario_id": sid, "asset": asset}
    sim.post("/scenarios/stop", {"scenario_id": sid})


def test_d2_01_simulator_telemetry_shows_overload(sim: Api, overload):
    def over():
        for i in sim.j(f"/telemetry/latest?asset_id={DT}")["items"]:
            return i["values"]["loading_pct"] > 100 and i
    it = wait_until(over, timeout=90, interval=2, what="simulator DT loading > 100 %")
    assert it["values"]["loading_pct"] > 100


def test_d2_02_main_receives_and_shows_overload(operator: Api, overload):
    wait_until(lambda: (_loading(operator, DT) or 0) > 100, timeout=90, interval=2, what="main telemetry_latest loading > 100 %")


def test_d2_03_overload_alert_raised(operator: Api, overload):
    def alert():
        items = operator.j(f"/alerts?asset_id={DT}&active=true&page_size=50")["items"]
        hit = [a for a in items if "overload" in (a.get("category") or "").lower()]
        return hit[0] if hit else None
    a = wait_until(alert, timeout=150, interval=3, what="overloading alert for the transformer")
    assert a["severity"] in ("critical", "high")
    detail = operator.j(f"/alerts/{a['id']}")
    assert detail["evidence"] and detail.get("timeline") is not None


def test_d2_04_gis_colour_changes(operator: Api, overload):
    def critical():
        feats = operator.j("/gis/features?layer=distribution_transformers")["features"]
        f = next(f for f in feats if f["properties"]["asset_id"] == DT)
        return f if f["properties"]["status_class"] in ("critical", "overloaded") else None
    f = wait_until(critical, timeout=60, interval=3, what="GIS feature turning critical")
    assert f["properties"]["color"].lower() == "#d64545", f["properties"]["color"]
    assert f["properties"]["loading_pct"] > 100


def test_d2_05_sld_overlay_red(operator: Api, engineer: Api, overload):
    sub = overload["asset"]["substation_id"]
    doc = engineer.pj("/sld/generate", {"scope": {"type": "substation", "id": sub}, "save": False})["doc"]
    live = operator.pj("/sld/live", {"doc": doc})
    n = live["nodes"].get(DT)
    assert n is not None, f"{DT} not present in the {sub} SLD"
    assert n["level"] in ("critical", "overloaded"), n


def test_d2_06_load_flow_flags_overload(engineer: Api, overload):
    feeder = overload["asset"]["feeder_id"]
    run = engineer.pj("/loadflow/run", {"scope": "feeder", "scope_id": feeder})
    res = run["result"]
    assert res["converged"] is True
    assert abs(res["power_balance"]["mismatch_mw"]) < 1e-4, "power balance must close"
    tr = {t["asset_id"]: t for t in res["trafo_results"]}
    assert tr[DT]["loading_percent"] > 100, tr[DT]
    assert any(v.get("element") == DT or v.get("asset_id") == DT for v in res["violations"]), res["violations"][:3]
    assert run["data_class"] == "calculated"


@pytest.fixture(scope="module")
def investigation(operator: Api, overload):
    run = operator.pj("/agents/runs", {"workflow": "transformer_overload", "params": {"asset_id": DT}})
    rid = run.get("id") or run.get("run_id")

    def done():
        r = operator.j(f"/agents/runs/{rid}")
        status = (r.get("run") or r).get("status")
        return r if status in ("awaiting_approval", "completed", "failed", "cancelled") else None
    r = wait_until(done, timeout=240, interval=3, what="agent run to finish")
    return {"id": rid, "run": r}


def test_d2_07_agents_investigate_and_propose(operator: Api, investigation):
    run = investigation["run"]
    top = run.get("run") or run
    assert top["status"] == "awaiting_approval", top["status"]
    steps = run["steps"]
    tools = [s["tool"] for s in steps]
    assert len(steps) >= 8 and any("loadflow" in t or "load_flow" in t for t in tools), tools
    assert all(s["status"] in ("ok", "completed", "success") for s in steps), [(s["tool"], s["status"]) for s in steps if s["status"] not in ("ok", "completed", "success")]
    assert not any(s.get("kind") == "execute" for s in steps), "no execute-class step may run before approval"
    props = run["proposals"]
    assert props and all(p["status"] == "pending" for p in props)


def test_d2_08_approval_publishes_and_receiver_stores(operator: Api, sim: Api, investigation):
    props = investigation["run"]["proposals"]
    pub = props[0]  # whatever the workflow recommended (e.g. capacity_upgrade / load transfer); approval publishes it
    assert pub["target_asset_id"] == DT
    ap = operator.pj(f"/agents/proposals/{pub['id']}/approve", {"comment": "e2e: approved overload recommendation"})
    assert str(ap.get("approval_ref", "")).startswith("APR-") or ap

    def executed():
        p = operator.j(f"/agents/proposals/{pub['id']}")
        return p if p["status"] in ("executed", "failed") else None
    p = wait_until(executed, timeout=180, interval=3, what="approved proposal execution")
    assert p["status"] == "executed", p.get("execution") or p
    approval_ref = p["approval_ref"]
    assert approval_ref.startswith("APR-")

    # main's outbound log: acked + checksum verified
    msgs = operator.j(f"/integration/messages?direction=outbound&asset_id={DT}&page_size=50")["items"]
    mine = [m for m in msgs if m.get("status") == "acked"]
    assert mine, [(m.get("status"), m.get("system")) for m in msgs]
    systems = {m["system"].upper() for m in mine}
    assert len(systems) >= 1

    # the SIMULATOR's own store holds the message (not a faked success)
    rec = sim.j(f"/integration/received?asset_id={DT}&limit=100")["items"]
    assert rec, "simulator receiver has no message for the asset"
    found = None
    for r in rec:
        d = sim.j(f"/integration/received/{r['receipt_id']}")
        body = d.get("body") or d.get("payload")
        if body and body.get("approval_ref") == approval_ref:
            found = (r, d, body)
            break
    assert found, f"no receiver record carrying approval_ref {approval_ref}"
    r, d, body = found
    assert body["approved_by"] == "operator", body.get("approved_by")
    assert d["checksum"] == sha256_canonical(body), "receiver checksum must equal SHA-256 of the canonical stored body"
    # main's own verification flag
    full = operator.j(f"/integration/messages/{next(m['id'] for m in mine if m.get('message_id') == r['message_id'])}")
    assert full.get("checksum_match") is True
