"""User/role administration, privilege-escalation guards, append-only audit trail and exports."""
from __future__ import annotations

import io

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

API = "/api/v1"


def _uid(client, auth, username):
    return client.get(f"{API}/admin/users", headers=auth["sysadmin"], params={"q": username}).json()["items"][0]["id"]


def test_user_crud_and_audit_trail(client, auth):
    r = client.post(f"{API}/admin/users", headers=auth["discomadmin"], json={
        "username": "NewOperator", "password": "Valid@1234", "full_name": "New Op", "roles": ["control_room_operator"]})
    assert r.status_code == 201, r.text
    u = r.json()
    assert u["username"] == "newoperator" and u["roles"] == ["control_room_operator"] and u["is_active"] is True
    assert "password" not in u and "password_hash" not in u
    # duplicate + weak password + unknown role
    assert client.post(f"{API}/admin/users", headers=auth["sysadmin"], json={"username": "newoperator", "password": "Valid@1234", "roles": ["ai_analyst"]}).status_code == 409
    assert client.post(f"{API}/admin/users", headers=auth["sysadmin"], json={"username": "weakpw", "password": "abc", "roles": ["ai_analyst"]}).status_code == 422
    assert client.post(f"{API}/admin/users", headers=auth["sysadmin"], json={"username": "badrole", "password": "Valid@1234", "roles": ["nope"]}).status_code == 422
    # update
    r = client.put(f"{API}/admin/users/{u['id']}", headers=auth["discomadmin"], json={"full_name": "Renamed", "email": "r@x.org"})
    assert r.status_code == 200 and r.json()["full_name"] == "Renamed"
    # list filters
    items = client.get(f"{API}/admin/users", headers=auth["sysadmin"], params={"role": "control_room_operator", "active": True}).json()
    assert "newoperator" in [x["username"] for x in items["items"]] and items["total"] >= 2
    # audit has create + update, with the actor, and never contains the password
    rows = client.get(f"{API}/admin/audit", headers=auth["sysadmin"], params={"entity_type": "user", "entity_id": u["id"]}).json()["items"]
    actions = {x["action"] for x in rows}
    assert {"user.create", "user.update"} <= actions
    assert all(x["actor_name"] == "discomadmin" for x in rows)
    assert "Valid@1234" not in str(rows)
    # delete
    assert client.delete(f"{API}/admin/users/{u['id']}", headers=auth["discomadmin"]).status_code == 200
    assert client.get(f"{API}/admin/users/{u['id']}", headers=auth["sysadmin"]).status_code == 404


def test_privilege_escalation_is_blocked(client, auth):
    # discom_admin lacks admin:roles, so it may not hand out system_admin
    r = client.post(f"{API}/admin/users", headers=auth["discomadmin"], json={"username": "sneaky", "password": "Valid@1234", "roles": ["system_admin"]})
    assert r.status_code == 403 and r.json()["error"]["code"] == "privilege_escalation"
    # nor change a sysadmin's roles/password
    sid = _uid(client, auth, "sysadmin")
    assert client.put(f"{API}/admin/users/{sid}/roles", headers=auth["discomadmin"], json={"roles": ["management_viewer"]}).status_code == 403
    assert client.post(f"{API}/admin/users/{sid}/reset-password", headers=auth["discomadmin"], json={"new_password": "Hacked@123"}).status_code == 403
    # an operator holds neither admin:users nor anything to escalate with
    assert client.post(f"{API}/admin/users", headers=auth["operator"], json={"username": "x1", "password": "Valid@1234", "roles": ["management_viewer"]}).status_code == 403


def test_cannot_lock_yourself_out(client, auth):
    sid = _uid(client, auth, "sysadmin")
    r = client.post(f"{API}/admin/users/{sid}/deactivate", headers=auth["sysadmin"])
    assert r.status_code == 400 and r.json()["error"]["code"] == "cannot_deactivate_self"
    assert client.delete(f"{API}/admin/users/{sid}", headers=auth["sysadmin"]).status_code == 400


def test_role_change_takes_effect_and_forces_relogin(client, auth):
    client.post(f"{API}/admin/users", headers=auth["sysadmin"], json={"username": "rolechg", "password": "Valid@1234", "roles": ["management_viewer"]})
    uid = _uid(client, auth, "rolechg")
    tok = client.post(f"{API}/auth/login", json={"username": "rolechg", "password": "Valid@1234"}).json()["access_token"]
    h = {"Authorization": f"Bearer {tok}"}
    assert client.get(f"{API}/admin/users", headers=h).status_code == 403
    assert client.put(f"{API}/admin/users/{uid}/roles", headers=auth["sysadmin"], json={"roles": ["discom_admin"]}).status_code == 200
    assert client.get(f"{API}/auth/me", headers=h).status_code == 401  # token_version bumped
    tok2 = client.post(f"{API}/auth/login", json={"username": "rolechg", "password": "Valid@1234"}).json()["access_token"]
    assert client.get(f"{API}/admin/users", headers={"Authorization": f"Bearer {tok2}"}).status_code == 200


def test_custom_role_lifecycle(client, auth):
    r = client.post(f"{API}/admin/roles", headers=auth["sysadmin"], json={"name": "shift_supervisor", "description": "Shift", "permissions": ["dashboard:read", "alerts:read"]})
    assert r.status_code == 201 and r.json()["permissions"] == ["alerts:read", "dashboard:read"]
    assert client.post(f"{API}/admin/roles", headers=auth["sysadmin"], json={"name": "shift_supervisor", "permissions": []}).status_code == 409
    assert client.put(f"{API}/admin/roles/shift_supervisor", headers=auth["sysadmin"], json={"permissions": ["nonexistent:perm"]}).status_code == 422
    assert client.put(f"{API}/admin/roles/shift_supervisor", headers=auth["sysadmin"], json={"permissions": ["dashboard:read", "gis:read"]}).status_code == 200
    # discom_admin cannot edit roles (no admin:roles)
    assert client.put(f"{API}/admin/roles/shift_supervisor", headers=auth["discomadmin"], json={"permissions": []}).status_code == 403
    # system_admin role is protected; built-in roles cannot be deleted
    assert client.put(f"{API}/admin/roles/system_admin", headers=auth["sysadmin"], json={"permissions": ["dashboard:read"]}).status_code == 400
    assert client.delete(f"{API}/admin/roles/operator", headers=auth["sysadmin"]).status_code == 404
    assert client.delete(f"{API}/admin/roles/control_room_operator", headers=auth["sysadmin"]).status_code == 400
    # in-use role cannot be deleted
    client.post(f"{API}/admin/users", headers=auth["sysadmin"], json={"username": "supv", "password": "Valid@1234", "roles": ["shift_supervisor"]})
    assert client.delete(f"{API}/admin/roles/shift_supervisor", headers=auth["sysadmin"]).status_code == 409
    client.delete(f"{API}/admin/users/{_uid(client, auth, 'supv')}", headers=auth["sysadmin"])
    assert client.delete(f"{API}/admin/roles/shift_supervisor", headers=auth["sysadmin"]).status_code == 200


# ------------------------------------------------------------------ audit trail
def test_audit_log_is_append_only_at_database_level(client, db):
    from app.core import audit

    audit.record(db, "test", "audit.selftest", "x", "1")
    db.commit()
    with pytest.raises(DBAPIError) as e:
        db.execute(text("UPDATE audit_log SET action='tampered' WHERE action='audit.selftest'"))
    assert "append-only" in str(e.value)
    db.rollback()
    with pytest.raises(DBAPIError):
        db.execute(text("DELETE FROM audit_log WHERE action='audit.selftest'"))
    db.rollback()


def test_audit_filters_pagination_and_failed_login(client, auth):
    client.post(f"{API}/auth/login", json={"username": "operator", "password": "wrong-password"})
    rows = client.get(f"{API}/admin/audit", headers=auth["sysadmin"], params={"action": "auth.login", "outcome": "failure", "actor": "operator"}).json()
    assert rows["total"] >= 1 and rows["items"][0]["detail"]["reason"] == "bad_password"
    page = client.get(f"{API}/admin/audit", headers=auth["sysadmin"], params={"page_size": 2}).json()
    assert len(page["items"]) == 2 and page["page_size"] == 2 and page["total"] > 2
    assert page["items"][0]["id"] > page["items"][1]["id"]  # newest first
    wild = client.get(f"{API}/admin/audit", headers=auth["sysadmin"], params={"action": "user.*"}).json()
    assert wild["total"] >= 1 and all(x["action"].startswith("user.") for x in wild["items"])
    acts = client.get(f"{API}/admin/audit/actions", headers=auth["sysadmin"]).json()
    assert "auth.login" in acts["actions"]


@pytest.mark.parametrize("fmt,ctype", [("csv", "text/csv"), ("json", "application/json"),
                                       ("xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")])
def test_audit_export_formats(client, auth, fmt, ctype):
    r = client.get(f"{API}/admin/audit/export", headers=auth["sysadmin"], params={"format": fmt, "limit": 50})
    assert r.status_code == 200 and r.headers["content-type"].startswith(ctype)
    assert "attachment" in r.headers["content-disposition"]
    if fmt == "xlsx":
        from openpyxl import load_workbook

        ws = load_workbook(io.BytesIO(r.content)).active
        assert [c.value for c in ws[1]][:4] == ["id", "ts", "actor_name", "action"] and ws.max_row > 1
    elif fmt == "csv":
        assert r.text.splitlines()[0].startswith("id,ts,actor_name,action")


def test_audit_requires_permission(client, auth):
    for role in ("operator", "engineer", "viewer", "analyst", "gisengineer", "assetmgr"):
        assert client.get(f"{API}/admin/audit", headers=auth[role]).status_code == 403
        assert client.get(f"{API}/admin/audit/export", headers=auth[role]).status_code == 403
    for role in ("sysadmin", "discomadmin"):
        assert client.get(f"{API}/admin/audit", headers=auth[role]).status_code == 200
