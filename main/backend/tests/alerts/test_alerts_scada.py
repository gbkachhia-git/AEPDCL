"""External (SCADA) alarms/events are linked to — not duplicated by — our own alerts."""
from __future__ import annotations

import sys
import types
from datetime import datetime, timezone

from app.core.bus import bus
from tests.alerts.helpers import alerts_in_db, make_alert

API = "/api/v1"


def handle(alarm=None, event=None):
    from app.core.db import SessionLocal
    from app.modules.alerts import scada, service as svc

    db = SessionLocal()
    try:
        em = svc.Emitter()
        res = scada.handle_alarm(db, em, alarm) if alarm else scada.handle_event(db, em, event)
        db.commit()
        em.flush()
        return res
    finally:
        db.close()


def alarm(**kw):
    return {"source": "SCADA", "alarm_id": 900, "asset_id": "DT-0001", "type": "overload", "severity": "major", "state": "active", "value": 118.2, "threshold": 100.0,
            "unit": "%", "raised_at": datetime.now(timezone.utc).isoformat(), "message": "DT-0001 overload 118 %", **kw}


def test_scada_alarm_without_matching_alert_creates_a_scada_sourced_alert_and_clears_with_it(client, net):
    a, action = handle(alarm())
    assert action == "created"
    [row] = alerts_in_db()
    assert (row.source, row.category, row.severity, row.external_ref) == ("scada", "overloading", "high", "SCADA:900")
    assert row.value == 118.2 and row.evidence["scada_alarms"][0]["alarm_id"] == 900 and row.data_class == "measured"
    a2, action = handle(alarm(state="cleared", cleared_at=datetime.now(timezone.utc).isoformat()))
    assert action == "cleared" and alerts_in_db()[0].condition_active is False


def test_scada_alarm_is_linked_to_the_rule_engine_alert_for_the_same_asset_and_category(client, net):
    rid = make_alert("DT-0001", "overloading", "high")
    a, action = handle(alarm())
    assert action == "linked" and a.id == rid
    rows = alerts_in_db()
    assert len(rows) == 1 and rows[0].source == "rule"  # no duplicate; our alert keeps its own lifecycle
    assert rows[0].evidence["scada_alarms"][0]["message"].startswith("DT-0001")
    handle(alarm())  # same alarm again → no duplicate evidence entry
    assert len(alerts_in_db()[0].evidence["scada_alarms"]) == 1
    _, action = handle(alarm(state="cleared"))
    assert action == "linked" and alerts_in_db()[0].condition_active is True  # a rule alert is cleared by its own hysteresis, not by SCADA


def test_unknown_alarm_types_and_severities_map_safely(client, net):
    handle(alarm(alarm_id=1, type="mystery_trip", severity="warning", asset_id="FDR-SS01-01"))
    [a] = alerts_in_db()
    assert a.category == "scada_alarm" and a.severity == "medium"
    assert handle({"source": "SCADA", "alarm_id": 2, "type": "overload"}) == (None, "ignored")  # no asset


def test_equipment_fault_event_becomes_a_transformer_failure_alert_and_other_events_are_ignored(client, net):
    ev = {"source": "SCADA", "event_id": 5, "type": "equipment_fault", "asset_id": "DT-0003", "severity": "critical", "ts": datetime.now(timezone.utc).isoformat(), "title": "DT-0003 winding fault"}
    _, action = handle(event=ev)
    assert action == "created"
    [a] = alerts_in_db()
    assert (a.category, a.severity, a.source) == ("transformer_failure", "critical", "scada") and a.title == "DT-0003 winding fault"
    assert handle(event={**ev, "type": "switching"}) == (None, "ignored")


def test_bus_topics_drive_the_same_handlers(client, net):
    bus.publish("source.alarm", alarm(alarm_id=77, asset_id="FDR-SS01-02", type="undervoltage", severity="critical", value=0.88, threshold=0.9, unit="pu"))
    [a] = alerts_in_db()
    assert (a.asset_id, a.category, a.severity) == ("FDR-SS01-02", "undervoltage", "critical")
    bus.publish("source.alarm", "garbage")  # malformed payloads are ignored, never raised
    assert len(alerts_in_db()) == 1


def test_scada_sourced_alerts_are_not_echoed_back_to_external_systems(client, net, monkeypatch, set_setting):
    calls = []
    mod = types.ModuleType("app.modules.integration.publisher")
    mod.publish_insight = lambda **kw: calls.append(kw) or []
    monkeypatch.setitem(sys.modules, "app.modules.integration.publisher", mod)
    set_setting("alerts.auto_publish_enabled", True)
    handle(alarm(severity="critical"))
    assert alerts_in_db()[0].source == "scada" and calls == []
