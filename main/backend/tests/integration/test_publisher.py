"""Outbound publisher (bidirectional integration) against the REAL simulator receivers.

The decisive check: after `publish_insight` reports `acked`, the message is fetched BACK from the simulator's own
store (`/integration/received/{receipt}`) and its body + checksum are compared with what we sent. Receiver fault
injection (`/integration/receiver-config`) proves retries, and that a dead receiver yields `failed` — never a fake success."""
from __future__ import annotations

import uuid
import time

import pytest
from sqlalchemy import select

from app.core.bus import bus
from app.core.db import session_scope
from app.modules.integration import publisher
from app.modules.integration.models import IntegrationMessage, IntegrationRoute


@pytest.fixture(autouse=True)
def receiver_reset(sim, synced):
    sim.put("/integration/receiver-config", json={"mode": "normal"})
    yield
    sim.put("/integration/receiver-config", json={"mode": "normal"})


@pytest.fixture()
def fast_retries(monkeypatch):
    vals = {"integration.outbound.max_attempts": 3, "integration.outbound.backoff_s": 0.05}
    monkeypatch.setattr(publisher, "_setting", lambda k, d: vals.get(k, d))


def pub(**over):
    kw = dict(kind="overload_prediction", severity="high", asset_id="DT-0001", asset_type="distribution_transformer",
              title="Transformer DT-0001 predicted to exceed 100% loading", summary="Forecast crosses rating in 42 min (pytest)",
              recommendation={"actions": [{"type": "transfer_load", "detail": "Close tie SW-TIE-001 after operator approval"}], "expected_impact": {"loading_pct": 78}},
              evidence={"forecast_peak_pct": 112.4, "confidence": 0.9}, generated_by="agent:grid_monitoring", approved_by="pytest", approval_ref="APR-PYTEST",
              correlation_id="run-pytest-1", targets=["SCADA"])
    kw.update(over)
    return publisher.publish_insight(**kw)


def log_row(log_id):
    with session_scope() as s:
        m = s.get(IntegrationMessage, log_id)
        s.expunge(m)
        return m


def test_publish_is_acked_verified_and_really_stored_by_the_receiver(client, sim):
    acked = []
    unsub = bus.subscribe("integration.acked", lambda t, p: acked.append(p))
    try:
        res = pub(targets=["SCADA", "OMS"])
    finally:
        unsub()
    assert {r.target_system for r in res} == {"SCADA", "OMS"}
    for r in res:
        assert r.status == "acked" and r.verified and r.attempts == 1 and r.receipt_id and r.latency_ms is not None
        m = log_row(r.log_id)
        assert m.status == "acked" and m.verified is True and m.request_checksum == m.ack_checksum and m.http_status == 200
        # ---- the decisive part: read it back from the RECEIVER's own store
        got = sim.get(f"/integration/received/{r.receipt_id}")
        assert got.status_code == 200, got.text
        rec = got.json()
        assert rec["target_system"] == r.target_system and rec["message_id"] == r.message_id and rec["asset_id"] == "DT-0001"
        assert rec["checksum"] == m.request_checksum == publisher.body_checksum(m.request_body)
        assert rec["body"]["recommendation"]["actions"][0]["type"] == "transfer_load"
        assert rec["body"]["approved_by"] == "pytest" and rec["body"]["approval_ref"] == "APR-PYTEST" and rec["body"]["data_class"] == "ai_inferred"
    assert len(acked) == 2 and all(a["ack"]["ack"] is True for a in acked)  # bus + WebSocket announce only after verification


def test_rule_alert_with_internal_measured_label_is_delivered_not_422(client, sim):
    """Regression (UI audit): threshold/SCADA alerts carry the internal label data_class="measured"; the receivers only accept
    ai_inferred|calculated|forecast and answered HTTP 422 for every such alert (hundreds of FAILED rows in the message log)."""
    r = pub(kind="alert", severity="critical", data_class="measured", evidence={"metric": "loading_pct", "value": 118.0}, title="Overloading probe (pytest)")[0]
    assert r.status == "acked" and r.verified, r.error
    got = sim.get(f"/integration/received/{r.receipt_id}").json()["body"]
    assert got["data_class"] == "calculated" and got["evidence"]["source_data_class"] == "measured" and got["evidence"]["value"] == 118.0
    assert publisher.outbound_data_class("forecast", None) == ("forecast", {})


def test_retry_of_a_message_stored_with_the_old_label_is_normalised(client, sim):
    r = pub(kind="alert", severity="high", title="Old-label retry probe (pytest)")[0]
    with session_scope() as s:  # emulate a row written before the mapping existed
        m = s.get(IntegrationMessage, r.log_id)
        m.request_body = {**m.request_body, "message_id": f"old-label-retry-{uuid.uuid4().hex[:12]}", "data_class": "measured"}
        m.status = "failed"
    res = publisher.retry_message(r.log_id)
    assert res is not None and res.status == "acked", res
    assert log_row(r.log_id).request_body["data_class"] == "calculated"


def test_receiver_counts_increase_per_system(client, sim):
    before = sim.get("/integration/stats").json()["per_system"]
    pub(targets=["OMS"], title="OMS stats probe (pytest)")
    after = sim.get("/integration/stats").json()["per_system"]
    assert after["OMS"]["received"] == before["OMS"]["received"] + 1


def test_duplicate_send_is_idempotent_at_the_receiver(client, sim):
    r = pub()[0]
    # replay the SAME message_id by hand: the receiver must answer with the original receipt, not store a second copy
    m = log_row(r.log_id)
    resp = sim.post("/scada/inbox", json=m.request_body)
    assert resp.status_code in (200, 202)
    j = resp.json()
    assert j["ack"] is True and j["duplicate"] is True and j["receipt_id"] == r.receipt_id
    n = sim.get("/integration/received", params={"limit": 500, "target_system": "SCADA"}).json()["items"]
    assert sum(1 for x in n if x["message_id"] == r.message_id) == 1


def test_transient_rejects_are_retried_then_succeed(client, sim, fast_retries):
    assert sim.put("/integration/receiver-config", json={"mode": "reject_next_n", "n": 2}).status_code == 200
    r = pub(title="Retry path (pytest)")[0]
    assert r.status == "acked" and r.verified and r.attempts == 3
    m = log_row(r.log_id)
    log = m.attempt_log
    assert [a["status"] for a in log] == ["failed", "failed", "acked"] and log[0]["http"] >= 500
    assert sim.get(f"/integration/received/{r.receipt_id}").json()["message_id"] == r.message_id  # stored exactly once, after the retries


def test_offline_receiver_means_failed_never_faked_success(client, sim, fast_retries):
    sim.put("/integration/receiver-config", json={"mode": "offline"})
    r = pub(title="Offline receiver (pytest)")[0]
    assert r.status == "failed" and r.verified is False and r.receipt_id is None and r.attempts == 3 and "503" in (r.error or "")
    m = log_row(r.log_id)
    assert m.status == "failed" and m.verified is False and m.acked_at is None
    # the receiver truly has nothing
    items = sim.get("/integration/received", params={"limit": 500}).json()["items"]
    assert all(x["message_id"] != r.message_id for x in items)
    # operator fixes the receiver → retry re-sends the SAME message and it is acked
    sim.put("/integration/receiver-config", json={"mode": "normal"})
    retry = publisher.retry_message(r.log_id)
    assert retry.status == "acked" and retry.verified and retry.message_id == r.message_id
    assert log_row(r.log_id).status == "acked"


def test_wrong_checksum_from_receiver_is_not_accepted(client, monkeypatch):
    class Liar:
        def __init__(self, row):
            pass

        def push(self, body):
            return {"http_status": 200, "latency_ms": 1.0, "endpoint": "fake://receiver",
                    "body": {"ack": True, "stored": True, "message_id": body["message_id"], "receipt_id": "RCP-FAKE", "checksum": "sha256:" + "0" * 64}}

        def close(self):
            pass

    monkeypatch.setattr(publisher.adapters, "build", lambda row: Liar(row))
    r = pub(title="Checksum mismatch (pytest)")[0]
    assert r.status == "failed" and r.verified is False and "checksum mismatch" in r.error and r.attempts == 1  # integrity error: not retried
    assert log_row(r.log_id).status == "failed"


def test_not_stored_ack_is_not_accepted(client, monkeypatch):
    class Lazy:
        def __init__(self, row):
            pass

        def push(self, body):
            return {"http_status": 200, "latency_ms": 1.0, "endpoint": "fake://r", "body": {"ack": True, "stored": False, "checksum": publisher.body_checksum(body)}}

        def close(self):
            pass

    monkeypatch.setattr(publisher.adapters, "build", lambda row: Lazy(row))
    r = pub(title="Not stored (pytest)")[0]
    assert r.status == "failed" and "stored" in r.error


def test_client_errors_are_not_retried(client, monkeypatch):
    calls = []

    class Reject:
        def __init__(self, row):
            pass

        def push(self, body):
            calls.append(1)
            return {"http_status": 422, "latency_ms": 1.0, "endpoint": "fake://r", "body": {"ack": False, "error": "validation"}}

        def close(self):
            pass

    monkeypatch.setattr(publisher.adapters, "build", lambda row: Reject(row))
    r = pub(title="422 (pytest)")[0]
    assert r.status == "failed" and len(calls) == 1 and "422" in r.error


def test_mqtt_variant_is_acked_over_the_ack_topic(client, sim, mqtt_ok):
    from app.modules.ingestion.mqtt_hub import mqtt_hub

    mqtt_hub.stop()
    mqtt_hub.configure(host="127.0.0.1", port=1883, user=None, password=None, prefix="discom", connector_key="sim-scada-mqtt")
    mqtt_hub.start()
    try:
        end = time.time() + 15
        while not mqtt_hub.connected and time.time() < end:
            time.sleep(0.2)
        assert mqtt_hub.connected
        publisher._ack_handler_installed = False  # noqa: SLF001 — handler must be (re)registered on the fresh client
        r = pub(targets=[("SCADA", "mqtt")], title="MQTT outbound (pytest)")[0]
        assert r.protocol == "mqtt" and r.status == "acked" and r.verified, r
        rec = next((x for x in sim.get("/integration/received", params={"limit": 200}).json()["items"] if x["message_id"] == r.message_id), None)
        assert rec is not None and rec["channel"] == "mqtt" and rec["checksum"] == publisher.body_checksum(log_row(r.log_id).request_body)
    finally:
        mqtt_hub.stop()


def test_route_resolution_follows_editable_routes(client, synced):
    assert sorted(publisher.resolve_targets("power_loss", "low")) == [("ERP", "rest"), ("MDMS", "rest")]
    assert sorted(publisher.resolve_targets("fault_detection", "high")) == [("OMS", "rest"), ("SCADA", "rest")]
    assert publisher.resolve_targets("alert", "low") == [("SCADA", "rest")]  # below min severity → safe default
    assert sorted(t for t, _ in publisher.resolve_targets("alert", "high")) == ["OMS", "SCADA"]
    assert publisher.resolve_targets("anything", "critical") == [("SCADA", "rest")]  # wildcard route is seeded disabled
    with session_scope() as s:
        s.add(IntegrationRoute(name="pytest wildcard", kind="*", min_severity="critical", target_system="GIS", protocol="rest", enabled=True))
    try:
        assert ("GIS", "rest") in publisher.resolve_targets("alert", "critical")
    finally:
        with session_scope() as s:
            for r in s.scalars(select(IntegrationRoute).where(IntegrationRoute.name == "pytest wildcard")):
                s.delete(r)


def test_publisher_never_raises_and_reports_failure_when_connector_missing(client, monkeypatch):
    monkeypatch.setattr(publisher, "_connector_for", lambda system: None)
    r = pub(title="No connector (pytest)")[0]
    assert r.status == "failed" and "no enabled REST connector" in r.error


def test_websocket_receives_integration_frames(client, auth, sim):
    tok = auth["discomadmin"]["Authorization"].split()[1]
    with client.websocket_connect(f"/ws/live?token={tok}") as ws:
        assert ws.receive_json()["type"] == "hello"
        ws.send_json({"action": "subscribe", "channels": ["integration"]})
        assert ws.receive_json()["type"] == "subscribed"
        r = pub(title="WS announce (pytest)")[0]
        frames = []
        for _ in range(5):
            f = ws.receive_json()
            frames.append(f)
            if f.get("type") == "message_acked":
                break
    ack = next(f for f in frames if f.get("type") == "message_acked")
    assert ack["channel"] == "integration" and ack["message"]["message_id"] == r.message_id and ack["message"]["verified"] is True
