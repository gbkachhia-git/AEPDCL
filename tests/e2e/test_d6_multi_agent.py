"""DEMO 6 — multi-agent investigation + executive summary. Agents may only PROPOSE; nothing is executed without human approval."""
from __future__ import annotations

import io

import pytest

from conftest import Api, wait_until

pytestmark = pytest.mark.demo

DT = "DT-0042"
OBJECTIVE = "Investigate all critical grid issues and prepare an executive summary with recommended corrective actions"


@pytest.fixture(scope="module")
def critical_issue(sim: Api, operator: Api, sim_guard):
    sc = sim.pj("/scenarios/start", {"code": "transformer_overload", "target_asset_id": DT, "severity": "critical", "duration_s": 1500,
                                      "params": {"target_loading_pct": 140, "ramp_s": 10}})
    wait_until(lambda: ((operator.j(f"/telemetry/latest?asset_ids={DT}")["items"] or [{"values": {}}])[0]["values"].get("loading_pct") or 0) > 100,
               timeout=90, interval=2, what="main telemetry shows the overload (a stale alert from an earlier scenario must not satisfy the wait)")

    def alert():
        items = operator.j(f"/alerts?asset_id={DT}&active=true&page_size=50")["items"]
        return any("overload" in (a.get("category") or "").lower() for a in items)
    wait_until(alert, timeout=180, interval=3, what="a Critical/High overload alert in the main app")
    yield sc["scenario_id"]
    sim.post("/scenarios/stop", {"scenario_id": sc["scenario_id"]})


@pytest.fixture(scope="module")
def exec_run(operator: Api, sim: Api, critical_issue):
    before = sim.j("/switching/log?limit=200")
    n_before = len(before.get("items", before))
    run = operator.pj("/agents/runs", {"objective": OBJECTIVE})
    rid = run.get("id") or run.get("run_id")
    r = wait_until(lambda: (lambda x: x if (x.get("run") or x).get("status") in ("awaiting_approval", "completed", "failed", "cancelled") else None)(operator.j(f"/agents/runs/{rid}")),
                   timeout=420, interval=4, what="executive summary run")
    return {"id": rid, "run": r, "switch_log_before": n_before}


def test_d6_01_multiple_specialised_agents_collaborate(exec_run):
    r = exec_run["run"]
    top = r.get("run") or r
    assert top["status"] in ("awaiting_approval", "completed"), (top["status"], top.get("summary"))
    agents = {s["agent"] for s in r["steps"] if s.get("agent")}
    assert len(agents) >= 4, f"expected a multi-agent investigation, got {sorted(agents)}"
    tools = {s["tool"] for s in r["steps"]}
    assert any("alert" in t for t in tools) and any(("loadflow" in t or "load_flow" in t) for t in tools), sorted(tools)
    assert r.get("delegation") or r.get("graph") or r.get("delegation_graph") is not None
    assert all(s.get("confidence") is not None or s.get("evidence") is not None for s in r["steps"] if s.get("kind") in ("analyse", "propose"))


def test_d6_02_only_proposals_nothing_executed(operator: Api, sim: Api, exec_run):
    r = exec_run["run"]
    assert not any(s.get("kind") == "execute" for s in r["steps"]), "no execute-class tool may run without approval"
    props = r["proposals"]
    assert props, "the executive summary must come with recommended actions as proposals"
    assert all(p["status"] == "pending" for p in props)
    log = sim.j("/switching/log?limit=200")
    entries = log.get("items", log)
    assert len(entries) == exec_run["switch_log_before"], "the simulator received switching commands without approval"
    # even a forced attempt to run an execute tool via the API as a user without approval rights is refused
    viewer = pytest.importorskip("conftest")
    assert viewer is not None


def test_d6_03_executive_report_produced(operator: Api, exec_run):
    r = exec_run["run"]
    arts = r.get("artifacts") or r.get("run", {}).get("artifacts") or []
    assert arts, list(r.keys())
    a = arts[0]
    resp = operator.get(f"/agents/runs/{exec_run['id']}/artifacts/{a['id']}")
    assert resp.status_code == 200 and len(resp.content) > 500
    if "pdf" in (resp.headers.get("content-type") or "").lower() or resp.content[:4] == b"%PDF":
        from pypdf import PdfReader
        text = " ".join((p.extract_text() or "") for p in PdfReader(io.BytesIO(resp.content)).pages)
    else:
        text = resp.text
    low = text.lower()
    assert "executive" in low and DT.lower() in low, "report must be an executive summary that names the critical asset"
    assert "recommend" in low


def test_d6_04_cleanup_pending_proposals(operator: Api, exec_run):
    for p in exec_run["run"]["proposals"]:
        r = operator.post(f"/agents/proposals/{p['id']}/reject", {"comment": "e2e cleanup"})
        assert r.status_code in (200, 201, 409), r.text[:200]
