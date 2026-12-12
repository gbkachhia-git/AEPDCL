"""Alert lifecycle through the REST API: RBAC, audit trail, scope filtering, filters/summary/detail, rules CRUD."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text

from tests.alerts.helpers import alerts_in_db, make_alert, mkrow

API = "/api/v1"


def audit_actions() -> list[str]:
    from app.core.db import get_engine

    with get_engine().connect() as c:
        return [r[0] for r in c.execute(text("SELECT action FROM audit_log WHERE entity_type='alert' ORDER BY id"))]


def test_full_lifecycle_with_audit_and_timeline(client, auth, net):
    aid = make_alert()
    op, eng = auth["operator"], auth["engineer"]
    r = client.post(f"{API}/alerts/{aid}/ack", json={"note": "looking"}, headers=op)
    assert r.status_code == 200 and r.json()["state"] == "acknowledged" and r.json()["acknowledged_by"] == "operator"
    assert client.post(f"{API}/alerts/{aid}/ack", json={}, headers=op).status_code == 409  # already acknowledged
    r = client.post(f"{API}/alerts/{aid}/assign", json={"assignee": "engineer", "note": "please check the DT"}, headers=op)
    assert r.status_code == 200 and r.json()["state"] == "assigned" and r.json()["assigned_to"] == "engineer"
    assert client.post(f"{API}/alerts/{aid}/assign", json={"assignee": "nobody"}, headers=op).status_code == 422
    r = client.post(f"{API}/alerts/{aid}/comments", json={"body": "Load transferred to FDR-SS01-02"}, headers=eng)
    assert r.status_code == 201
    assert client.post(f"{API}/alerts/{aid}/resolve", json={"note": ""}, headers=op).status_code == 422  # resolution note required
    r = client.post(f"{API}/alerts/{aid}/resolve", json={"note": "Load shifted via tie; loading back to 70 %"}, headers=op)
    assert r.status_code == 200 and r.json()["state"] == "resolved" and r.json()["resolved_by"] == "operator"
    assert client.post(f"{API}/alerts/{aid}/reopen", json={"note": "recurs"}, headers=op).json()["state"] == "open"
    client.post(f"{API}/alerts/{aid}/resolve", json={"note": "fixed for good"}, headers=op)
    r = client.post(f"{API}/alerts/{aid}/close", json={}, headers=op)
    assert r.status_code == 200 and r.json()["state"] == "closed"
    d = client.get(f"{API}/alerts/{aid}", headers=op).json()
    actions = [e["action"] for e in d["timeline"]]
    assert actions[0] == "raised" and "acknowledged" in actions and "assigned" in actions and "comment" in actions and actions[-1] == "closed"
    assert d["comments"][0]["author"] == "engineer"
    # every mutation is in the append-only audit log
    got = audit_actions()
    for want in ("alert.raise", "alert.acknowledge", "alert.assign", "alert.comment", "alert.resolve", "alert.reopen", "alert.close"):
        assert want in got, want


def test_assignment_creates_in_app_notification_for_assignee(client, auth, net):
    aid = make_alert()
    client.post(f"{API}/alerts/{aid}/assign", json={"assignee": "engineer"}, headers=auth["operator"])
    r = client.get(f"{API}/alerts/notifications", headers=auth["engineer"]).json()
    assert r["total"] >= 1 and r["items"][0]["kind"] == "assignment" and r["items"][0]["channel"] == "inapp"
    assert client.get(f"{API}/alerts/notifications?unread=true", headers=auth["engineer"]).json()["total"] >= 1
    assert client.post(f"{API}/alerts/notifications/read", json={}, headers=auth["engineer"]).json()["marked"] >= 1
    assert client.get(f"{API}/alerts/notifications?unread=true", headers=auth["engineer"]).json()["total"] == 0


@pytest.mark.parametrize("role,action,expected", [
    ("management_viewer", "ack", 403), ("management_viewer", "assign", 403), ("management_viewer", "resolve", 403),
    ("gis_engineer", "ack", 403), ("ai_analyst", "ack", 403),
    ("control_room_operator", "ack", 200), ("electrical_engineer", "ack", 200),
])
def test_rbac_matrix_on_lifecycle_actions(client, auth, net, role, action, expected):
    aid = make_alert()
    body = {"assignee": "engineer"} if action == "assign" else ({"note": "fixed it properly"} if action == "resolve" else {})
    assert client.post(f"{API}/alerts/{aid}/{action}", json=body, headers=auth[role]).status_code == expected


def test_read_access_and_unauthenticated(client, auth, net):
    make_alert()
    assert client.get(f"{API}/alerts").status_code == 401
    for role in ("management_viewer", "control_room_operator"):
        assert client.get(f"{API}/alerts", headers=auth[role]).status_code == 200
    assert client.get(f"{API}/alerts", headers=auth["gis_engineer"]).status_code == 403  # gis_engineer has no alerts:read
    # viewer can read but not comment
    aid = alerts_in_db()[0].id
    assert client.post(f"{API}/alerts/{aid}/comments", json={"body": "x"}, headers=auth["management_viewer"]).status_code == 403


def test_list_filters_sorting_search_and_summary(client, auth, net):
    make_alert("DT-0001", "overloading", "critical")
    make_alert("DT-0002", "undervoltage", "medium")
    make_alert("FDR-SS01-01", "feeder_outage", "critical")
    make_alert("FDR-SS01-02", "power_factor", "low")
    h = auth["operator"]
    assert client.get(f"{API}/alerts", headers=h).json()["total"] == 4
    assert client.get(f"{API}/alerts?severity=critical", headers=h).json()["total"] == 2
    assert client.get(f"{API}/alerts?severity=critical,low", headers=h).json()["total"] == 3
    assert client.get(f"{API}/alerts?category=undervoltage", headers=h).json()["items"][0]["asset_id"] == "DT-0002"
    assert client.get(f"{API}/alerts?feeder_id=FDR-SS01-01", headers=h).json()["total"] >= 2  # DT-0001, DT-0002 and the feeder itself
    assert client.get(f"{API}/alerts?q=feeder", headers=h).json()["total"] >= 1
    items = client.get(f"{API}/alerts?sort=-severity&page_size=10", headers=h).json()["items"]
    ranks = {"critical": 4, "high": 3, "medium": 2, "low": 1}
    assert [ranks[i["severity"]] for i in items] == sorted((ranks[i["severity"]] for i in items), reverse=True)
    assert client.get(f"{API}/alerts?sort=bogus", headers=h).status_code == 422
    assert client.get(f"{API}/alerts?range=1h", headers=h).json()["total"] == 4
    assert client.get(f"{API}/alerts?from={(datetime.now(timezone.utc) + timedelta(hours=1)).isoformat().replace('+', '%2B')}", headers=h).json()["total"] == 0
    s = client.get(f"{API}/alerts/summary", headers=h).json()
    assert s["totals"]["active"] == 4 and s["totals"]["unacknowledged"] == 4 and s["by_severity"]["critical"] == 2
    assert s["by_category"]["overloading"] == 1 and s["data_class"] == "measured"
    aid = client.get(f"{API}/alerts?category=overloading", headers=h).json()["items"][0]["id"]
    client.post(f"{API}/alerts/{aid}/ack", json={}, headers=h)
    s = client.get(f"{API}/alerts/summary", headers=h).json()
    assert s["totals"]["unacknowledged"] == 3 and s["totals"]["active"] == 4
    assert client.get(f"{API}/alerts?unacknowledged=true", headers=h).json()["total"] == 3
    # bulk acknowledge skips what cannot be acknowledged
    ids = [i["id"] for i in client.get(f"{API}/alerts", headers=h).json()["items"]]
    r = client.post(f"{API}/alerts/bulk-ack", json={"ids": ids}, headers=h).json()
    assert len(r["acknowledged"]) == 3 and r["skipped"][0]["reason"] == "invalid_transition"


def test_org_scope_hides_out_of_scope_alerts(client, auth, net):
    from app.core.db import get_engine
    from app.core.deps import clear_principal_cache, clear_scope_cache

    aid = make_alert("DT-0001")  # asset lives in Z1-C1-D1-S1
    with get_engine().begin() as c:  # scope the operator to the OTHER zone's subdivision
        c.execute(text("UPDATE users SET scope_org_unit_id = (SELECT id FROM org_units WHERE unit_id='Z2-C1-D1-S1') WHERE username='operator'"))
    clear_principal_cache()
    clear_scope_cache()
    try:
        h = auth["operator"]
        assert client.get(f"{API}/alerts", headers=h).json()["total"] == 0
        assert client.get(f"{API}/alerts/{aid}", headers=h).status_code == 404  # existence is not revealed
        assert client.post(f"{API}/alerts/{aid}/ack", json={}, headers=h).status_code == 404
        assert client.get(f"{API}/alerts/summary", headers=h).json()["totals"]["all"] == 0
        with get_engine().begin() as c:  # scope to the matching subdivision's ancestor -> visible again
            c.execute(text("UPDATE users SET scope_org_unit_id = (SELECT id FROM org_units WHERE unit_id='Z1') WHERE username='operator'"))
        clear_principal_cache()
        clear_scope_cache()
        assert client.get(f"{API}/alerts", headers=h).json()["total"] == 1
    finally:
        with get_engine().begin() as c:
            c.execute(text("UPDATE users SET scope_org_unit_id = NULL WHERE username='operator'"))
        clear_principal_cache()
        clear_scope_cache()


def test_detail_has_evidence_trend_and_applicable_limits(client, auth, net):
    from app.core.db import SessionLocal
    from app.modules.telemetry import repository as repo

    now = datetime.now(timezone.utc).replace(microsecond=0)
    db = SessionLocal()
    rows = [repo.normalize_message({"asset_id": "DT-0001", "asset_type": "distribution_transformer", "ts": (now - timedelta(minutes=5 * k)).isoformat(),
                                    "values": {"loading_pct": 60.0 + (40 - k) * 1.2}}) for k in range(40)]
    repo.bulk_insert(db, rows)
    db.close()
    aid = make_alert("DT-0001", evidence={"ts": now.isoformat(), "first_ts": (now - timedelta(minutes=10)).isoformat()})
    d = client.get(f"{API}/alerts/{aid}", headers=auth["operator"]).json()
    assert d["trend"]["field"] == "loading_pct" and len(d["trend"]["points"]) > 5 and d["trend"]["data_class"] == "measured"
    assert [lv["severity"] for lv in d["trend"]["limits"]][0] == "critical"  # limit lines the UI draws come from the rule (settings-resolved)
    assert d["mitigation"] and d["links"]["loadflow"] == "/loadflow?asset=DT-0001" and d["category_label"] == "Overloading"
    assert d["evidence"]["first_ts"]


def test_rules_crud_edit_changes_engine_behaviour_and_is_audited(client, auth, net, engine):
    h_eng, h_op = auth["engineer"], auth["operator"]
    rules = client.get(f"{API}/alerts/rules", headers=h_op).json()["items"]
    assert len(rules) >= 15
    load = next(r for r in rules if r["code"] == "LOAD_OVER")
    assert load["resolved_levels"][0]["value"] == 120.0 and any(lv.get("setting") == "threshold.loading.high_max" for lv in load["resolved_levels"])
    assert client.put(f"{API}/alerts/rules/{load['id']}", json={"enabled": False}, headers=h_op).status_code == 403  # operator cannot configure
    # edit: raise the critical step to 140 % and require 1 sample
    new_levels = [{"severity": "critical", "op": "gt", "value": 140.0}, {"severity": "high", "op": "gt", "setting": "threshold.loading.high_max"}]
    r = client.put(f"{API}/alerts/rules/{load['id']}", json={"levels": new_levels, "for_samples": 1}, headers=h_eng)
    assert r.status_code == 200 and r.json()["resolved_levels"][0]["value"] == 140.0 and r.json()["updated_by"] == "engineer"
    from app.modules.alerts.rules import ENGINE

    ENGINE.process_rows([mkrow("DT-0001", "distribution_transformer", loading_pct=130.0)])
    [a] = alerts_in_db()
    assert a.severity == "high"  # 130 % is no longer 'critical' under the edited rule, and 1 sample sufficed
    # validation
    assert client.put(f"{API}/alerts/rules/{load['id']}", json={"levels": [{"severity": "high", "op": "gt"}]}, headers=h_eng).status_code == 422
    assert client.put(f"{API}/alerts/rules/{load['id']}", json={"levels": [{"severity": "high", "op": "gt", "setting": "no.such.key"}]}, headers=h_eng).status_code == 422
    assert client.put(f"{API}/alerts/rules/{load['id']}", json={"for_samples": 0}, headers=h_eng).status_code == 422
    # reset to seeded defaults
    r = client.post(f"{API}/alerts/rules/{load['id']}/reset", headers=h_eng)
    assert r.status_code == 200 and r.json()["resolved_levels"][0]["value"] == 120.0 and r.json()["for_samples"] == 2
    # custom rule
    body = {"code": "DT_LOW_PF", "name": "DT low PF", "category": "power_factor", "metric": "pf", "applies_to": ["distribution_transformer"], "levels": [{"severity": "low", "op": "lt", "value": 0.85}]}
    r = client.post(f"{API}/alerts/rules", json=body, headers=h_eng)
    assert r.status_code == 201 and r.json()["is_builtin"] is False
    assert client.post(f"{API}/alerts/rules", json=body, headers=h_eng).status_code == 409
    assert client.post(f"{API}/alerts/rules", json={**body, "code": "BAD_METRIC", "metric": "nope"}, headers=h_eng).status_code == 422
    assert client.delete(f"{API}/alerts/rules/{r.json()['id']}", headers=h_eng).status_code == 204
    assert client.delete(f"{API}/alerts/rules/{load['id']}", headers=h_eng).status_code == 409  # built-in rules can only be disabled
    from app.core.db import get_engine

    with get_engine().connect() as c:
        acts = [x[0] for x in c.execute(text("SELECT action FROM audit_log WHERE entity_type='alert_rule'"))]
    assert {"alert_rule.update", "alert_rule.reset", "alert_rule.create", "alert_rule.delete"} <= set(acts)


def test_catalogue_assignees_prefs_and_engine_status(client, auth, net):
    c = client.get(f"{API}/alerts/categories", headers=auth["viewer"]).json()
    assert {"feeder_outage", "overvoltage", "abnormal_losses", "equipment_health"} <= {x["code"] for x in c["categories"]}
    assert c["severities"] == ["critical", "high", "medium", "low"]
    users = {u["username"] for u in client.get(f"{API}/alerts/assignees", headers=auth["operator"]).json()["items"]}
    assert {"operator", "engineer"} <= users and "viewer" not in users
    r = client.put(f"{API}/alerts/notification-prefs", json={"sms": True, "min_severity": "high"}, headers=auth["operator"]).json()
    assert r["sms"] is True and r["min_severity"] == "high" and r["constraints"]["critical_alerts_always_in_app"]
    assert client.put(f"{API}/alerts/notification-prefs", json={"min_severity": "urgent"}, headers=auth["operator"]).status_code == 422
    st = client.get(f"{API}/alerts/engine/status", headers=auth["operator"]).json()
    assert st["engine"]["rules_loaded"] >= 10 and "workers" in st
    assert client.post(f"{API}/alerts/engine/run?rule=COMM_FAIL", headers=auth["operator"]).status_code == 403
    r = client.post(f"{API}/alerts/engine/run?rule=COMM_FAIL", headers=auth["engineer"])
    assert r.status_code == 200 and "COMM_FAIL" in r.json()["ran"]
    assert client.post(f"{API}/alerts/engine/run?rule=NOPE", headers=auth["engineer"]).status_code == 404
