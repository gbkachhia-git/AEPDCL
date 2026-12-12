"""WebSocket hub: auth (4401), subscriptions & permissions, delivery, throttling/coalescing, thread-safe publish."""
from __future__ import annotations

import threading
import time

import pytest
from starlette.websockets import WebSocketDisconnect

from app.core.ws_hub import hub

API = "/api/v1"


def recv_until(ws, pred, limit=20):
    for _ in range(limit):
        msg = ws.receive_json()
        if pred(msg):
            return msg
    raise AssertionError("expected message not received")


def test_ws_rejects_missing_and_invalid_token_with_4401(client):
    for url in ("/ws/live", "/ws/live?token=garbage"):
        with client.websocket_connect(url) as ws:
            with pytest.raises(WebSocketDisconnect) as e:
                ws.receive_json()
            assert e.value.code == 4401


def test_ws_hello_lists_permitted_channels(client, tokens):
    with client.websocket_connect(f"/ws/live?token={tokens['management_viewer']}") as ws:
        hello = ws.receive_json()
        assert hello["type"] == "hello" and hello["user"] == "viewer"
        assert set(hello["channels"]) == {"telemetry", "alerts", "events", "topology", "sim"}      # no integration/agents
    with client.websocket_connect(f"/ws/live?token={tokens['system_admin']}") as ws:
        assert set(ws.receive_json()["channels"]) == {"telemetry", "alerts", "events", "integration", "agents", "topology", "sim"}


def test_subscribe_denied_channels_and_unsubscribe(client, tokens):
    with client.websocket_connect(f"/ws/live?token={tokens['management_viewer']}") as ws:
        ws.receive_json()
        ws.send_json({"action": "subscribe", "channels": ["alerts", "integration", "agents", "telemetry:FDR-1", "bogus"]})
        ack = ws.receive_json()
        assert ack["type"] == "subscribed" and set(ack["channels"]) == {"alerts", "telemetry:FDR-1"} and set(ack["denied"]) == {"integration", "agents", "bogus"}
        ws.send_json({"action": "unsubscribe", "channels": ["alerts"]})
        assert ws.receive_json()["subscriptions"] == ["telemetry:FDR-1"]
        ws.send_json({"action": "ping"})
        assert ws.receive_json()["type"] == "pong"
        ws.send_json({"action": "dance"})
        assert ws.receive_json()["type"] == "error"
        ws.send_json(["not", "an", "object"])
        assert ws.receive_json()["type"] == "error"


def test_published_frames_reach_only_matching_subscribers(client, tokens):
    with client.websocket_connect(f"/ws/live?token={tokens['control_room_operator']}") as a, \
            client.websocket_connect(f"/ws/live?token={tokens['control_room_operator']}") as b:
        a.receive_json(); b.receive_json()
        a.send_json({"action": "subscribe", "channels": ["alerts", "telemetry:FDR-SS01-01"]}); a.receive_json()
        b.send_json({"action": "subscribe", "channels": ["telemetry:type:distribution_transformer"]}); b.receive_json()

        hub.publish("alerts", {"type": "alert_new", "alert": {"id": 1, "severity": "critical"}})        # thread-safe from the test thread
        hub.publish("telemetry", {"asset_id": "FDR-SS01-01", "asset_type": "feeder", "ts": "2026-11-11T10:00:00Z", "values": {"p_kw": 1200}})
        hub.publish("telemetry", {"asset_id": "DT-0001", "asset_type": "distribution_transformer", "ts": "2026-11-11T10:00:00Z", "values": {"p_kw": 300}})

        m1 = recv_until(a, lambda m: m.get("type") == "alert_new")
        assert m1["channel"] == "alerts" and m1["alert"]["severity"] == "critical"
        m2 = recv_until(a, lambda m: m.get("type") == "telemetry")
        assert m2["channel"] == "telemetry" and m2["asset_id"] == "FDR-SS01-01" and m2["values"] == {"p_kw": 1200}
        mb = recv_until(b, lambda m: m.get("type") == "telemetry")
        assert mb["asset_id"] == "DT-0001"                                    # b never sees the feeder or the alert
        hub.publish("events", {"type": "event", "event": {"x": 1}})
        a.send_json({"action": "ping"})
        got = [a.receive_json()["type"], ]
        assert got == ["pong"]                                                # a is not subscribed to events


def test_telemetry_is_coalesced_per_asset_at_throttle_rate(client, tokens):
    with client.websocket_connect(f"/ws/live?token={tokens['control_room_operator']}") as ws:
        hello = ws.receive_json()
        hz = hello["throttle_hz"]
        ws.send_json({"action": "subscribe", "channels": ["telemetry"]}); ws.receive_json()
        for i in range(50):                                                    # burst far above the allowed rate
            hub.publish("telemetry", {"asset_id": "FDR-A", "asset_type": "feeder", "ts": f"t{i}", "values": {"p_kw": i}})
        hub.publish("telemetry", {"asset_id": "FDR-B", "asset_type": "feeder", "ts": "t0", "values": {"p_kw": 7}})
        deadline, seen = time.time() + 3 / hz + 2, []
        while time.time() < deadline and not any(f.get("asset_id") == "FDR-B" or any(x.get("asset_id") == "FDR-B" for x in f.get("items", [])) for f in seen):
            seen.append(ws.receive_json())
        items = [x for f in seen for x in (f["items"] if f["type"] == "telemetry_batch" else [f])]
        a_vals = [x["values"]["p_kw"] for x in items if x["asset_id"] == "FDR-A"]
        assert a_vals == [49]                                                  # only the latest sample per asset is sent
        assert any(f["type"] == "telemetry_batch" for f in seen) or len(items) == 2


def test_publish_from_worker_thread_is_safe(client, tokens):
    with client.websocket_connect(f"/ws/live?token={tokens['system_admin']}") as ws:
        ws.receive_json()
        ws.send_json({"action": "subscribe", "channels": ["integration"]}); ws.receive_json()
        t = threading.Thread(target=lambda: hub.publish("integration", {"type": "message_acked", "message_id": "m1"}))
        t.start(); t.join()
        m = recv_until(ws, lambda m: m.get("type") == "message_acked")
        assert m["channel"] == "integration" and m["message_id"] == "m1"


def test_hub_stats_endpoint(client, auth):
    s = client.get(f"{API}/ws/stats", headers=auth["sysadmin"]).json()
    assert {"clients", "published", "subscriptions", "dropped"} <= set(s) and s["published"] > 0
