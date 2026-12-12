"""Notifications, reminders, escalation timing (injected clock), delivery adapters, outward publication."""
from __future__ import annotations

import sys
import types
from datetime import datetime, timedelta, timezone

from sqlalchemy import text

from tests.alerts.helpers import alerts_in_db, make_alert, notifications_in_db, set_raised_at

API = "/api/v1"
NOW = datetime.now(timezone.utc).replace(microsecond=0)


def cycle(now):
    from app.core.db import SessionLocal
    from app.modules.alerts import notifications as nt

    db = SessionLocal()
    try:
        return nt.run_escalation_cycle(db, now=now)
    finally:
        db.close()


def test_new_critical_alert_notifies_responders_in_scope_only_for_notify_threshold(client, auth, net):
    make_alert("DT-0001", severity="medium")
    assert notifications_in_db() == []  # below alerts.notify_min_severity (high)
    make_alert("DT-0002", "undervoltage", severity="critical")
    rows = notifications_in_db(kind="new")
    users = {n.username for n in rows}
    assert {"operator", "engineer"} <= users and "viewer" not in users  # responders hold alerts:ack; the management viewer does not
    assert {n.channel for n in rows} >= {"inapp", "email"}  # critical ⇒ multi-channel
    assert all(n.status in ("sent", "logged") for n in rows)  # in-app = sent, e-mail/SMS without SMTP/webhook = persisted log-sink record


def test_reminder_after_5_min_then_escalation_after_15_min(client, auth, net):
    aid = make_alert("DT-0001", severity="critical")
    set_raised_at(aid, NOW - timedelta(minutes=6))
    assert cycle(NOW) == {"reminders": 1, "escalations": 0}
    a = alerts_in_db()[0]
    assert a.reminders_sent == 1 and a.escalation_level == 0
    assert {n.username for n in notifications_in_db(kind="reminder")} >= {"operator", "engineer"}
    assert cycle(NOW + timedelta(seconds=30)) == {"reminders": 0, "escalations": 0}  # next reminder only after 10 min of age
    assert cycle(NOW + timedelta(minutes=10)) == {"reminders": 0, "escalations": 1}  # age 16 min ≥ 15
    a = alerts_in_db()[0]
    assert a.escalation_level == 1 and a.escalated_at is not None
    esc = notifications_in_db(kind="escalation")
    assert {n.username for n in esc} == {"discomadmin", "viewer"}  # alerts.escalation_roles = discom_admin, management_viewer
    assert {n.channel for n in esc} == {"inapp", "email", "sms"}
    assert {n.status for n in esc if n.channel in ("email", "sms")} == {"logged"}
    assert cycle(NOW + timedelta(minutes=30))["escalations"] == 0  # escalates once (reminders may continue up to the cap)
    from app.core.db import get_engine

    with get_engine().connect() as c:
        rows = c.execute(text("SELECT actor_name FROM audit_log WHERE action IN ('alert.escalate','alert.reminder','notification.deliver')")).all()
    assert rows and {r[0] for r in rows} == {"system"}  # delivery + escalation are audit-logged


def test_acknowledged_and_low_severity_alerts_are_not_escalated(client, auth, net):
    a1 = make_alert("DT-0001", severity="critical")
    a2 = make_alert("DT-0002", "undervoltage", severity="low")
    for a in (a1, a2):
        set_raised_at(a, NOW - timedelta(minutes=20))
    client.post(f"{API}/alerts/{a1}/ack", json={}, headers=auth["operator"])
    assert cycle(NOW) == {"reminders": 0, "escalations": 0}


def test_timings_come_from_settings_and_reminders_are_capped(client, auth, net, set_setting):
    aid = make_alert("DT-0001", severity="high")
    set_raised_at(aid, NOW - timedelta(minutes=16))
    set_setting("alerts.escalate_after_min", 30)
    assert cycle(NOW)["escalations"] == 0
    set_setting("alerts.escalate_after_min", 10)
    assert cycle(NOW)["escalations"] == 1
    # reminders: 3 max (default); another alert aged 40 min yields at most 3 over repeated cycles
    b = make_alert("DT-0002", "undervoltage", severity="medium")
    set_raised_at(b, NOW - timedelta(minutes=40))
    for _ in range(6):
        cycle(NOW)
    assert [x for x in alerts_in_db() if x.id == b][0].reminders_sent == 3  # capped by alerts.max_reminders


def test_escalation_always_reaches_in_app_even_if_the_user_disabled_it(client, auth, net):
    assert client.put(f"{API}/alerts/notification-prefs", json={"inapp": False, "email": False, "sms": False}, headers=auth["viewer"]).status_code == 200
    aid = make_alert("DT-0001", severity="critical")
    r = client.post(f"{API}/alerts/{aid}/escalate", json={"note": "supervisor please"}, headers=auth["operator"])
    assert r.status_code == 200 and r.json()["escalation_level"] == 1
    mine = client.get(f"{API}/alerts/notifications", headers=auth["viewer"]).json()
    assert mine["total"] >= 1 and mine["items"][0]["kind"] == "escalation"  # admin constraint overrides the user preference
    assert {n.channel for n in notifications_in_db(kind="escalation", username="viewer")} == {"inapp", "email", "sms"}
    assert client.post(f"{API}/alerts/{aid}/escalate", json={}, headers=auth["viewer"]).status_code == 403


def test_failed_email_delivery_is_recorded_not_raised(client, auth, net, monkeypatch):
    monkeypatch.setenv("SMTP_HOST", "127.0.0.1")
    monkeypatch.setenv("SMTP_PORT", "1")  # nothing listens here → connection refused
    aid = make_alert("DT-0001", severity="critical")
    client.post(f"{API}/alerts/{aid}/escalate", json={}, headers=auth["operator"])
    emails = [n for n in notifications_in_db(kind="escalation", channel="email")]
    assert emails and all(n.status == "failed" and n.attempts == 1 and n.error for n in emails)
    assert all(n.status == "sent" for n in notifications_in_db(kind="escalation", channel="inapp"))


def test_housekeeping_closes_stale_cleared_alerts(client, auth, net):
    from app.core.db import SessionLocal, get_engine
    from app.modules.alerts import notifications as nt

    aid = make_alert("DT-0001", severity="medium")
    with get_engine().begin() as c:
        c.execute(text("UPDATE alerts SET condition_active=false, cleared_at=:t WHERE id=:i"), {"t": NOW - timedelta(hours=30), "i": aid})
    db = SessionLocal()
    assert nt.housekeeping(db, now=NOW) == 1
    db.close()
    assert alerts_in_db()[0].state == "closed"


def _fake_publisher(monkeypatch, results):
    calls = []

    class R:
        def __init__(self, **kw):
            self.__dict__.update(kw)

        def as_dict(self):
            return dict(self.__dict__)

    mod = types.ModuleType("app.modules.integration.publisher")

    def publish_insight(**kw):
        calls.append(kw)
        return [R(**r) for r in results]

    mod.publish_insight = publish_insight
    monkeypatch.setitem(sys.modules, "app.modules.integration.publisher", mod)
    return calls


def test_critical_alert_is_published_outward_and_result_recorded(client, auth, net, monkeypatch, set_setting):
    ok = dict(target_system="SCADA", protocol="rest", status="acked", receipt_id="RCP-1", verified=True, latency_ms=4.0, error=None)
    bad = dict(target_system="OMS", protocol="rest", status="failed", receipt_id=None, verified=False, latency_ms=None, error="HTTP 503")
    calls = _fake_publisher(monkeypatch, [ok, bad])
    set_setting("alerts.auto_publish_enabled", True)
    make_alert("FDR-SS01-01", "feeder_outage", "critical")
    a = alerts_in_db()[0]
    assert len(calls) == 1 and calls[0]["kind"] == "fault_detection" and calls[0]["asset_id"] == "FDR-SS01-01" and calls[0]["correlation_id"] == f"alert:{a.id}"
    assert calls[0]["generated_by"] == "alerts.engine" and calls[0]["recommendation"]["actions"] and calls[0]["data_class"] == "measured"
    assert a.publish_status == "partial" and a.published_at is not None
    d = client.get(f"{API}/alerts/{a.id}", headers=auth["operator"]).json()
    ev = [e for e in d["timeline"] if e["action"] == "published"][0]
    assert {t["target_system"]: t["status"] for t in ev["detail"]["targets"]} == {"SCADA": "acked", "OMS": "failed"}
    make_alert("DT-0002", "undervoltage", "medium")  # below alerts.auto_publish_min_severity → not published
    assert len(calls) == 1


def test_publication_is_skipped_gracefully_when_the_hub_is_unavailable(client, auth, net, monkeypatch, set_setting):
    monkeypatch.setitem(sys.modules, "app.modules.integration.publisher", None)  # import raises
    set_setting("alerts.auto_publish_enabled", True)
    make_alert("DT-0001", severity="critical")
    a = alerts_in_db()[0]
    assert a.publish_status == "unavailable"  # alert creation itself is unaffected
