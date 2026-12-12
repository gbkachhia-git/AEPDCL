"""WebSocket delivery on the `alerts` channel: org-scope filtering, hidden routing hints, per-user notification frames."""
from __future__ import annotations

from sqlalchemy import text

from tests.alerts.helpers import make_alert

API = "/api/v1"


def recv_until(ws, pred, limit=40):
    for _ in range(limit):
        m = ws.receive_json()
        if pred(m):
            return m
    raise AssertionError("expected frame not received")


def drain_until_pong(ws):
    ws.send_json({"action": "ping"})
    seen = []
    for _ in range(60):
        m = ws.receive_json()
        if m.get("type") == "pong":
            return seen
        seen.append(m)
    raise AssertionError("no pong")


def subscribe(ws, *channels):
    ws.send_json({"action": "subscribe", "channels": list(channels)})
    recv_until(ws, lambda m: m.get("type") == "subscribed")


def test_alert_frames_respect_org_scope_and_hide_routing_hints(client, auth, tokens, net):
    from app.core.db import get_engine
    from app.core.deps import clear_principal_cache, clear_scope_cache

    with get_engine().begin() as c:  # operator is scoped to Zone 2; the alert's asset is in Zone 1
        c.execute(text("UPDATE users SET scope_org_unit_id=(SELECT id FROM org_units WHERE unit_id='Z2') WHERE username='operator'"))
    clear_principal_cache()
    clear_scope_cache()
    try:
        with client.websocket_connect(f"/ws/live?token={tokens['control_room_operator']}") as ws_op, \
                client.websocket_connect(f"/ws/live?token={tokens['electrical_engineer']}") as ws_eng:
            subscribe(ws_op, "alerts")
            subscribe(ws_eng, "alerts")
            aid = make_alert("DT-0001", "overloading", "critical")
            f = recv_until(ws_eng, lambda m: m.get("type") == "alert_new")
            assert f["channel"] == "alerts" and f["alert"]["id"] == aid and f["alert"]["severity"] == "critical"
            assert all(not k.startswith("_") for k in f)  # routing hints never reach clients
            assert f["alert"]["asset"]["asset_id"] == "DT-0001" and f["alert"]["links"]["gis"]
            client.post(f"{API}/alerts/{aid}/ack", json={}, headers=auth["electrical_engineer"])
            u = recv_until(ws_eng, lambda m: m.get("type") == "alert_update")
            assert u["alert"]["state"] == "acknowledged"
            leaked = [m for m in drain_until_pong(ws_op) if str(m.get("type", "")).startswith("alert")]
            assert leaked == []  # the Zone-2 operator receives nothing about a Zone-1 asset
    finally:
        with get_engine().begin() as c:
            c.execute(text("UPDATE users SET scope_org_unit_id=NULL WHERE username='operator'"))
        clear_principal_cache()
        clear_scope_cache()


def test_cleared_frame_and_per_user_notification_frames(client, auth, tokens, net, engine):
    from datetime import datetime, timedelta, timezone

    from tests.alerts.helpers import mkrow

    with client.websocket_connect(f"/ws/live?token={tokens['management_viewer']}") as ws_view, \
            client.websocket_connect(f"/ws/live?token={tokens['electrical_engineer']}") as ws_eng:
        subscribe(ws_view, "alerts")
        subscribe(ws_eng, "alerts")
        t0 = datetime.now(timezone.utc)
        for s in (0, 5):
            engine.process_rows([mkrow("FDR-SS01-01", "feeder", t0 + timedelta(seconds=s), loading_pct=95.0)], now=t0 + timedelta(seconds=s))
        new = recv_until(ws_eng, lambda m: m.get("type") == "alert_new")
        assert new["alert"]["category"] == "overloading" and new["alert"]["data_class"] == "measured"
        for s in (10, 15, 20):
            engine.process_rows([mkrow("FDR-SS01-01", "feeder", t0 + timedelta(seconds=s), loading_pct=30.0)], now=t0 + timedelta(seconds=s))
        cleared = recv_until(ws_eng, lambda m: m.get("type") == "alert_cleared")
        assert cleared["alert"]["condition_active"] is False and cleared["alert"]["cleared_at"]
        # a manual escalation notifies the escalation roles (management viewer) — and only them — in-app
        aid = new["alert"]["id"]
        client.post(f"{API}/alerts/{aid}/escalate", json={"note": "need a decision"}, headers=auth["electrical_engineer"])
        n = recv_until(ws_view, lambda m: m.get("type") == "notification")
        assert n["notification"]["kind"] == "escalation" and n["notification"]["username"] == "viewer" and n["notification"]["alert_id"] == aid
        others = [m for m in drain_until_pong(ws_eng) if m.get("type") == "notification"]
        assert others == []  # the engineer is not an escalation target
