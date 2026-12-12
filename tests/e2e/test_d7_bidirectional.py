"""DEMO 7 — bidirectional integration: abnormal condition -> alert -> AI recommendation -> approval -> publish to >= 2 external systems ->
the simulator's receivers REALLY stored the messages (checksum verified) -> logs show acked + verified; retry path through receiver
fault injection; an offline receiver is reported as FAILED (never a faked success)."""
from __future__ import annotations

import pytest

from conftest import Api, sha256_canonical, wait_until

pytestmark = pytest.mark.demo

# Own transformer for this demo: D2 and D6 overload DT-0042, and re-using it right after their teardown raced the simulator's
# restore + alert hysteresis (final run: the agent read DT-0042 at 47 % although the overload had been seen a moment earlier).
DT = "DT-0077"


def _stored_bodies(sim: Api, asset: str, approval_ref: str) -> list[tuple[dict, dict]]:
    out = []
    for r in sim.j(f"/integration/received?asset_id={asset}&limit=200")["items"]:
        d = sim.j(f"/integration/received/{r['receipt_id']}")
        body = d.get("body") or d.get("payload") or {}
        if body.get("approval_ref") == approval_ref:
            out.append((d, body))
    return out


def test_d7_01_approved_recommendation_reaches_two_systems(operator: Api, sim: Api, sim_guard):
    sc = sim.pj("/scenarios/start", {"code": "transformer_overload", "target_asset_id": DT, "severity": "high", "duration_s": 1200,
                                      "params": {"target_loading_pct": 150, "ramp_s": 10}})
    try:
        # wait for the REAL overload first: an overload alert left over from an earlier scenario clears with hysteresis and would pass the alert check at once
        wait_until(lambda: ((operator.j(f"/telemetry/latest?asset_ids={DT}")["items"] or [{"values": {}}])[0]["values"].get("loading_pct") or 0) > 100,
                   timeout=90, interval=2, what="main telemetry shows the overload")
        wait_until(lambda: any("overload" in (a.get("category") or "").lower()
                               for a in operator.j(f"/alerts?asset_id={DT}&active=true&page_size=50")["items"]),
                   timeout=180, interval=3, what="overload alert")
        run = operator.pj("/agents/runs", {"workflow": "transformer_overload", "params": {"asset_id": DT}})
        rid = run.get("id") or run.get("run_id")
        r = wait_until(lambda: (lambda x: x if (x.get("run") or x).get("status") in ("awaiting_approval", "completed", "failed") else None)(operator.j(f"/agents/runs/{rid}")),
                       timeout=300, interval=3, what="agent investigation")
        top = r.get("run") or r
        assert r["proposals"], (top["status"], str(top.get("summary"))[:400], [(x["tool"], x["status"]) for x in r["steps"]][-5:])
        prop = r["proposals"][0]
        operator.pj(f"/agents/proposals/{prop['id']}/approve", {"comment": "e2e D7 approve"})
        p = wait_until(lambda: (lambda x: x if x["status"] in ("executed", "failed") else None)(operator.j(f"/agents/proposals/{prop['id']}")),
                       timeout=240, interval=3, what="publication")
        assert p["status"] == "executed", p.get("execution")
        ref = p["approval_ref"]

        msgs = [m for m in operator.j(f"/integration/messages?direction=outbound&asset_id={DT}&page_size=100")["items"] if m.get("status") == "acked"]
        systems = {m["system"].upper() for m in msgs}
        assert len(systems) >= 2, f"insight must reach at least two external systems, got {systems}"
        stored = _stored_bodies(sim, DT, ref)
        assert {d["target_system"] for d, _ in stored} >= systems & {"SCADA", "OMS", "GIS", "MDMS", "ERP", "ASSET", "BILLING"} - {"?"} or len(stored) >= 2
        assert len(stored) >= 2, f"the simulator must hold one stored message per target system, found {len(stored)}"
        for d, body in stored:
            assert d["checksum"] == sha256_canonical(body), "receiver checksum must equal SHA-256 of the canonical stored body"
            assert body["approved_by"] == "operator" and body["approval_ref"] == ref
            assert body["data_class"] in ("ai_inferred", "calculated", "forecast")
        # main's own log marks them verified
        for m in msgs[:4]:
            full = operator.j(f"/integration/messages/{m['id']}")
            assert full["checksum_match"] is True and full["status"] == "acked"
    finally:
        sim.post("/scenarios/stop", {"scenario_id": sc["scenario_id"]})


def _publish(api: Api, title: str) -> dict:
    return api.pj("/integration/outbound/publish", {"kind": "alert", "severity": "high", "asset_id": DT, "asset_type": "distribution_transformer",
                                                          "title": title, "summary": "e2e bidirectional test message (safe to ignore)",
                                                          "targets": ["SCADA"], "protocol": "rest"})


def test_d7_02_retry_through_receiver_faults(sysadmin: Api, operator: Api, sim: Api, restore):
    # RBAC: the manual outbound publisher needs integration:publish — the control-room operator does not hold it
    assert operator.post("/integration/outbound/publish", {"kind": "alert", "severity": "low", "title": "x", "summary": "x", "targets": ["SCADA"]}).status_code == 403
    sim.put("/integration/receiver-config", {"mode": "reject_next_n", "n": 2})
    out = _publish(sysadmin, "e2e retry path")
    res = out["results"][0]
    assert res["status"] == "acked" and out["all_acked"] is True, out
    m = sysadmin.j(f"/integration/messages/{res['log_id']}")
    assert (m.get("attempts") or 0) >= 2, "the sender must have retried after the receiver rejected the first attempts"
    assert m["checksum_match"] is True
    sim.put("/integration/receiver-config", {"mode": "normal"})


def test_d7_03_offline_receiver_is_failed_not_faked_then_retry_succeeds(sysadmin: Api, sim: Api, restore):
    sim.put("/integration/receiver-config", {"mode": "offline"})
    out = _publish(sysadmin, "e2e offline path")
    res = out["results"][0]
    assert res["status"] == "failed" and out["all_acked"] is False, "an unreachable receiver must be reported as FAILED"
    mid = res["message_id"]
    assert not [r for r in sim.j(f"/integration/received?asset_id={DT}&limit=200")["items"] if r["message_id"] == mid], "nothing may be stored while offline"
    sim.put("/integration/receiver-config", {"mode": "normal"})
    retry = sysadmin.pj(f"/integration/messages/{res['log_id']}/retry", {})
    assert (retry.get("status") or (retry.get("result") or {}).get("status")) == "acked", retry
    stored = [r for r in sim.j(f"/integration/received?asset_id={DT}&limit=200")["items"] if r["message_id"] == mid]
    assert len(stored) == 1, "retry must reuse the same message_id and be stored exactly once (idempotent receiver)"
