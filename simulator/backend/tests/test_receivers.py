"""Receivers: the simulated external systems must really store what the main platform sends and acknowledge it."""
from __future__ import annotations

import hashlib
import json
import time
import uuid

import paho.mqtt.client as mqtt
import pytest

from tests.conftest import API, KEY, wait_until


def canonical(body: dict) -> str:
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def insight(**over) -> dict:
    b = {"message_id": str(uuid.uuid4()), "correlation_id": str(uuid.uuid4()), "target_system": "SCADA", "kind": "overload_prediction", "severity": "high",
         "asset_id": "DT-0042", "asset_type": "distribution_transformer", "title": "Predicted overload on DT-0042 — évening peak 118 %",
         "summary": "Loading forecast 118 % at 20:30", "recommendation": {"actions": [{"type": "load_transfer", "detail": "shift 2 consumers"}], "expected_impact": {"loading_pct": 92.0}},
         "evidence": {"forecast": [91.2, 104.5, 118.0], "confidence": 0.82}, "data_class": "forecast", "generated_at": "2026-11-11T14:35:00Z",
         "generated_by": "agent:load_forecasting", "approved_by": "operator", "approval_ref": "APR-777", "schema_version": "1.0"}
    b.update(over)
    return b


def post(client, body, path="/integration/receive-insight", headers=KEY):
    return client.post(f"{API}{path}", headers=headers, json=body)


def test_valid_message_is_stored_and_acknowledged(client):
    body = insight()
    r = post(client, body)
    assert r.status_code == 200
    ack = r.json()
    assert ack["ack"] is True and ack["stored"] is True and ack["duplicate"] is False
    assert ack["receipt_id"].startswith("RCP-") and ack["message_id"] == body["message_id"] and ack["target_system"] == "SCADA"
    assert ack["received_at"].endswith("Z") and ack["latency_ms"] >= 0
    # checksum is the SHA-256 of the canonical JSON of the body as sent -> the sender can verify what was stored
    assert ack["checksum"] == "sha256:" + hashlib.sha256(canonical(body).encode("utf-8")).hexdigest()
    # the receiver really persisted it (read back through a separate endpoint)
    got = client.get(f"{API}/integration/received/{ack['receipt_id']}", headers=KEY).json()
    assert got["body"] == body and got["checksum"] == ack["checksum"] and got["channel"] == "rest" and got["sender"] == "default"
    listed = client.get(f"{API}/integration/received?target_system=SCADA&asset_id=DT-0042", headers=KEY).json()
    assert any(i["receipt_id"] == ack["receipt_id"] for i in listed["items"])
    # re-hashing the stored body reproduces the checksum (integrity)
    assert "sha256:" + hashlib.sha256(canonical(got["body"]).encode()).hexdigest() == got["checksum"]


def test_duplicate_message_id_is_idempotent(client):
    body = insight()
    a1 = post(client, body).json()
    a2 = post(client, body).json()
    assert a2["duplicate"] is True and a2["receipt_id"] == a1["receipt_id"] and a2["checksum"] == a1["checksum"]
    items = client.get(f"{API}/integration/received?asset_id=DT-0042&limit=1000", headers=KEY).json()["items"]
    assert sum(1 for i in items if i["message_id"] == body["message_id"]) == 1, "never stored twice"


@pytest.mark.parametrize("system,alias", [("SCADA", "scada"), ("OMS", "oms"), ("GIS", "gis"), ("MDMS", "ami"), ("ERP", "erp"), ("ASSET", "assetmgmt"), ("BILLING", "billing")])
def test_per_system_inboxes(client, system, alias):
    body = insight()
    body.pop("target_system")                                      # implicit from the inbox path
    r = post(client, body, f"/{alias}/inbox")
    assert r.status_code == 200 and r.json()["target_system"] == system
    stored = client.get(f"{API}/integration/received/{r.json()['receipt_id']}", headers=KEY).json()
    assert stored["target_system"] == system and "target_system" not in stored["body"]
    assert r.json()["checksum"] == "sha256:" + hashlib.sha256(canonical(body).encode()).hexdigest()


def test_inbox_rejects_mismatched_target(client):
    r = post(client, insight(target_system="OMS"), "/scada/inbox")
    assert r.status_code == 422 and "SCADA" in json.dumps(r.json())


def test_validation_errors_422(client):
    for bad in ({}, insight(kind="nonsense"), insight(target_system="MARS"), insight(severity="apocalyptic"), insight(title=""), insight(message_id="x")):
        r = post(client, bad)
        assert r.status_code == 422, bad
        assert r.json()["ack"] is False and r.json()["error"]
    nested = insight()
    nested.pop("title")
    assert any("title" in json.dumps(e) for e in post(client, nested).json()["error"])
    assert client.post(f"{API}/integration/receive-insight", headers=KEY, content=b"not-json", ).status_code == 422


def test_auth_401_403(client, tokens):
    assert client.post(f"{API}/integration/receive-insight", json=insight()).status_code == 401
    assert client.post(f"{API}/integration/receive-insight", headers={"X-API-Key": "wrong"}, json=insight()).status_code == 401
    assert client.post(f"{API}/integration/receive-insight", headers=tokens["simviewer"], json=insight()).status_code == 403   # viewer: read only
    assert client.post(f"{API}/integration/receive-insight", headers=tokens["simoperator"], json=insight()).status_code == 200  # operator may publish
    assert client.get(f"{API}/integration/received").status_code == 401


def test_fault_injection_offline_reject_slow(client, tokens):
    assert client.put(f"{API}/integration/receiver-config", headers=tokens["simviewer"], json={"mode": "offline"}).status_code == 403
    assert client.put(f"{API}/integration/receiver-config", headers=KEY, json={"mode": "bogus"}).status_code == 422
    # offline => 503, nothing stored
    client.put(f"{API}/integration/receiver-config", headers=KEY, json={"mode": "offline"})
    b = insight()
    r = post(client, b)
    assert r.status_code == 503 and r.json()["ack"] is False
    assert client.get(f"{API}/integration/received?limit=1000", headers=KEY).json()["items"] and \
        not any(i["message_id"] == b["message_id"] for i in client.get(f"{API}/integration/received?limit=1000", headers=KEY).json()["items"])
    # reject next 2 then recover => sender retry/back-off can be demonstrated
    client.put(f"{API}/integration/receiver-config", headers=KEY, json={"mode": "reject_next_n", "n": 2})
    assert [post(client, b).status_code for _ in range(3)] == [500, 500, 200]
    assert client.get(f"{API}/integration/receiver-config", headers=KEY).json()["mode"] == "normal"
    # slow mode
    client.put(f"{API}/integration/receiver-config", headers=KEY, json={"mode": "slow", "delay_ms": 400})
    t0 = time.time()
    assert post(client, insight()).status_code == 200
    assert time.time() - t0 >= 0.4
    client.put(f"{API}/integration/receiver-config", headers=KEY, json={"mode": "normal"})


def test_stats(client):
    for _ in range(2):
        post(client, insight(target_system="OMS"))
    s = client.get(f"{API}/integration/stats", headers=KEY).json()
    assert s["total_received"] >= 2 and s["per_system"]["OMS"]["received"] >= 2 and s["per_system"]["OMS"]["last_received_at"]
    assert set(s["per_system"]) == {"SCADA", "OMS", "GIS", "MDMS", "ERP", "ASSET", "BILLING"}
    assert s["per_system"]["OMS"]["avg_latency_ms"] is not None and "receiver_config" in s


def test_mqtt_insight_roundtrip_with_ack(client):
    """discom/ai-insights (inbound) is stored exactly like the REST receiver and acknowledged on …/ack."""
    acks, ready = [], []
    c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"t-{uuid.uuid4().hex[:6]}")
    c.on_message = lambda cl, u, m: acks.append(json.loads(m.payload)) if m.topic == "discomtest/ai-insights/ack" else None   # dev broker routes loosely
    c.on_subscribe = lambda *a, **k: ready.append(1)
    c.connect("127.0.0.1", 1883)
    c.subscribe("discomtest/ai-insights/ack", qos=1)
    c.loop_start()
    assert wait_until(lambda: ready, 5)
    body = insight(target_system="GIS", kind="fault_detection")
    c.publish("discomtest/ai-insights", json.dumps(body), qos=1)
    ack = wait_until(lambda: acks[0] if acks else None, 10)
    c.loop_stop()
    assert ack and ack["ack"] is True and ack["message_id"] == body["message_id"] and ack["target_system"] == "GIS"
    assert ack["checksum"] == "sha256:" + hashlib.sha256(canonical(body).encode()).hexdigest()
    stored = client.get(f"{API}/integration/received/{ack['receipt_id']}", headers=KEY).json()
    assert stored["channel"] == "mqtt" and stored["body"] == body
