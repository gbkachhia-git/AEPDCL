"""Endpoints/fields added for the Administration UI (ADMIN-UI stream) + the fixes found while building it:

* users list `sort`, `POST /admin/users/{id}/unlock`, `POST /admin/users/{id}/revoke-sessions`
* only a system administrator may deactivate a system administrator
* role create/update/delete audit notes and correct before/after snapshots
* `/admin/audit/actions` actors + outcomes
* `GET /admin/config` (defaults, ordering rules, secrets never returned)
* `PUT /settings` with many keys at once (audit entity_id used to overflow varchar(128) -> HTTP 500)
"""
from __future__ import annotations

API = "/api/v1"
PW = "Valid@1234"


def _mk(client, auth, username, role="management_viewer", by="sysadmin"):
    r = client.post(f"{API}/admin/users", headers=auth[by], json={"username": username, "password": PW, "roles": [role]})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _login(client, username, password=PW):
    return client.post(f"{API}/auth/login", json={"username": username, "password": password})


def _drop(client, auth, *ids):
    for i in ids:
        client.delete(f"{API}/admin/users/{i}", headers=auth["sysadmin"])


def _audit(client, auth, **params):
    return client.get(f"{API}/admin/audit", headers=auth["sysadmin"], params=params).json()["items"]


# ------------------------------------------------------------------ users
def test_user_list_sorting(client, auth):
    ids = [_mk(client, auth, n) for n in ("ui_sortaaa", "ui_sortzzz")]
    asc = [u["username"] for u in client.get(f"{API}/admin/users", headers=auth["sysadmin"], params={"sort": "username", "q": "ui_sort"}).json()["items"]]
    desc = [u["username"] for u in client.get(f"{API}/admin/users", headers=auth["sysadmin"], params={"sort": "-username", "q": "ui_sort"}).json()["items"]]
    assert asc == sorted(asc) and desc == sorted(desc, reverse=True) and asc[0] == "ui_sortaaa" and desc[0] == "ui_sortzzz"
    # an unknown sort column is ignored (default ordering), not an error
    r = client.get(f"{API}/admin/users", headers=auth["sysadmin"], params={"sort": "password_hash"})
    assert r.status_code == 200
    # nulls last when sorting by last sign-in
    r = client.get(f"{API}/admin/users", headers=auth["sysadmin"], params={"sort": "-last_login_at", "page_size": 100})
    assert r.status_code == 200 and r.json()["total"] >= 2
    _drop(client, auth, *ids)


def test_unlock_clears_lockout_and_is_audited(client, auth):
    uid = _mk(client, auth, "ui_lockme")
    for _ in range(5):
        assert _login(client, "ui_lockme", "wrong-Password1").status_code == 401
    locked = _login(client, "ui_lockme")
    assert locked.status_code == 429 and locked.json()["error"]["code"] == "account_locked"
    listed = client.get(f"{API}/admin/users/{uid}", headers=auth["sysadmin"]).json()
    assert listed["locked_until"] is not None

    assert client.post(f"{API}/admin/users/{uid}/unlock", headers=auth["operator"]).status_code == 403
    r = client.post(f"{API}/admin/users/{uid}/unlock", headers=auth["discomadmin"])
    assert r.status_code == 200 and r.json()["locked_until"] is None and r.json()["is_active"] is True
    assert _login(client, "ui_lockme").status_code == 200
    row = _audit(client, auth, action="user.unlock", entity_id=uid)[0]
    assert row["actor_name"] == "discomadmin" and row["detail"]["was_locked"] is True
    assert client.post(f"{API}/admin/users/999999/unlock", headers=auth["sysadmin"]).status_code == 404
    _drop(client, auth, uid)


def test_revoke_sessions_kills_access_and_refresh_tokens(client, auth):
    uid = _mk(client, auth, "ui_revokeme")
    tokens = _login(client, "ui_revokeme").json()
    h = {"Authorization": f"Bearer {tokens['access_token']}"}
    assert client.get(f"{API}/auth/me", headers=h).status_code == 200
    r = client.post(f"{API}/admin/users/{uid}/revoke-sessions", headers=auth["discomadmin"])
    assert r.status_code == 200 and r.json()["refresh_tokens_revoked"] >= 1
    assert client.get(f"{API}/auth/me", headers=h).status_code == 401
    assert client.post(f"{API}/auth/refresh", json={"refresh_token": tokens["refresh_token"]}).status_code == 401
    assert _login(client, "ui_revokeme").status_code == 200  # the account itself is untouched
    assert _audit(client, auth, action="user.revoke_sessions", entity_id=uid)
    # permission + protected-target rules
    assert client.post(f"{API}/admin/users/{uid}/revoke-sessions", headers=auth["viewer"]).status_code == 403
    sid = client.get(f"{API}/admin/users", headers=auth["sysadmin"], params={"q": "sysadmin"}).json()["items"][0]["id"]
    assert client.post(f"{API}/admin/users/{sid}/revoke-sessions", headers=auth["discomadmin"]).status_code == 403
    _drop(client, auth, uid)


def test_only_sysadmin_can_deactivate_a_sysadmin(client, auth):
    other = _mk(client, auth, "second_sysadmin", role="system_admin")
    r = client.post(f"{API}/admin/users/{other}/deactivate", headers=auth["discomadmin"])
    assert r.status_code == 403 and r.json()["error"]["code"] == "privilege_escalation"
    r = client.put(f"{API}/admin/users/{other}", headers=auth["discomadmin"], json={"is_active": False})
    assert r.status_code == 403 and r.json()["error"]["code"] == "privilege_escalation"
    assert client.get(f"{API}/admin/users/{other}", headers=auth["sysadmin"]).json()["is_active"] is True
    # a system administrator still can
    assert client.post(f"{API}/admin/users/{other}/deactivate", headers=auth["sysadmin"]).status_code == 200
    client.delete(f"{API}/admin/users/{other}", headers=auth["sysadmin"])


# ------------------------------------------------------------------ roles
def test_role_changes_carry_audit_notes_and_true_snapshots(client, auth):
    r = client.post(f"{API}/admin/roles", headers=auth["sysadmin"], json={
        "name": "audit_notes_role", "description": "v1", "permissions": ["dashboard:read"], "note": "CHG-1001 new shift role"})
    assert r.status_code == 201, r.text
    created = _audit(client, auth, action="role.create", entity_id="audit_notes_role")[0]
    assert created["detail"] == {"note": "CHG-1001 new shift role"} and created["after"]["permissions"] == ["dashboard:read"]

    # description-only edit must not report "permissions: []" (previous behaviour)
    assert client.put(f"{API}/admin/roles/audit_notes_role", headers=auth["sysadmin"], json={"description": "v2"}).status_code == 200
    upd = _audit(client, auth, action="role.update", entity_id="audit_notes_role")[0]
    assert upd["before"] == {"description": "v1", "permissions": ["dashboard:read"]}
    assert upd["after"] == {"description": "v2", "permissions": ["dashboard:read"]} and upd["detail"] is None

    r = client.put(f"{API}/admin/roles/audit_notes_role", headers=auth["sysadmin"], json={"permissions": ["dashboard:read", "gis:read", "alerts:read"], "note": "needs map"})
    assert r.status_code == 200 and r.json()["permissions"] == ["alerts:read", "dashboard:read", "gis:read"]
    upd = _audit(client, auth, action="role.update", entity_id="audit_notes_role")[0]
    assert upd["before"]["permissions"] == ["dashboard:read"] and upd["after"]["permissions"] == ["alerts:read", "dashboard:read", "gis:read"]
    assert upd["detail"] == {"note": "needs map"}

    assert client.delete(f"{API}/admin/roles/audit_notes_role", headers=auth["sysadmin"], params={"note": "retired"}).status_code == 200
    gone = _audit(client, auth, action="role.delete", entity_id="audit_notes_role")[0]
    assert gone["detail"] == {"note": "retired"} and gone["before"]["permissions"] == ["alerts:read", "dashboard:read", "gis:read"]
    # an over-long note is rejected, not truncated
    r = client.post(f"{API}/admin/roles", headers=auth["sysadmin"], json={"name": "toolong_note", "permissions": [], "note": "x" * 501})
    assert r.status_code == 422


# ------------------------------------------------------------------ audit facets
def test_audit_actions_lists_actors_and_outcomes(client, auth):
    client.post(f"{API}/auth/login", json={"username": "viewer", "password": "definitely-wrong-1"})
    facets = client.get(f"{API}/admin/audit/actions", headers=auth["sysadmin"]).json()
    assert "sysadmin" in facets["actors"] and "viewer" in facets["actors"]
    assert {"success", "failure"} <= set(facets["outcomes"])
    assert "auth.login" in facets["actions"] and "user" in facets["entity_types"]
    assert client.get(f"{API}/admin/audit/actions", headers=auth["viewer"]).status_code == 403


# ------------------------------------------------------------------ config editor endpoint
def test_config_endpoint_defaults_rules_and_secret_masking(client, auth):
    assert client.get(f"{API}/admin/config", headers=auth["operator"]).status_code == 403
    assert client.get(f"{API}/admin/config", headers=auth["viewer"]).status_code == 403
    body = client.get(f"{API}/admin/config", headers=auth["sysadmin"]).json()
    items = {i["key"]: i for i in body["items"]}
    assert items["threshold.loading.normal_max"]["default"] == 80 and items["threshold.loading.normal_max"]["is_default"] is True
    assert items["loadflow.default_algorithm"]["constraints"]["options"][0] == "nr"
    assert {"label": "loading bands", "keys": ["threshold.loading.normal_max", "threshold.loading.warning_max", "threshold.loading.high_max"]} in body["order_rules"]
    assert body["mask"] == "********"
    assert all(i["has_default"] for i in body["items"] if i["key"].startswith("threshold."))
    assert all(i["is_default"] for i in body["items"] if not i["has_default"])  # module-registered settings are never "customised"

    # change one value and one secret
    secret = "sk-ADMIN-UI-secret-9876"
    assert client.put(f"{API}/settings", headers=auth["sysadmin"], json={"values": {"threshold.loading.normal_max": 70, "ai.api_key": secret}}).status_code == 200
    raw = client.get(f"{API}/admin/config", headers=auth["sysadmin"])
    assert secret not in raw.text  # the browser never receives a stored secret
    items = {i["key"]: i for i in raw.json()["items"]}
    assert items["threshold.loading.normal_max"]["value"] == 70 and items["threshold.loading.normal_max"]["is_default"] is False
    assert items["ai.api_key"]["value"] == "********" and items["ai.api_key"]["has_value"] is True and items["ai.api_key"]["is_default"] is False
    assert items["ai.api_key"]["default"] == ""
    assert items["ai.provider"]["has_value"] is True  # non-secret values count as set when non-empty

    # restore
    assert client.put(f"{API}/settings", headers=auth["sysadmin"], json={"values": {"threshold.loading.normal_max": 80, "ai.api_key": ""}}).status_code == 200
    items = {i["key"]: i for i in client.get(f"{API}/admin/config", headers=auth["sysadmin"]).json()["items"]}
    assert items["ai.api_key"]["has_value"] is False and items["ai.api_key"]["is_default"] is True
    assert items["threshold.loading.normal_max"]["is_default"] is True


def test_saving_many_settings_at_once_is_audited_without_overflow(client, auth):
    values = {
        "threshold.voltage.warning_low": 0.91, "threshold.voltage.normal_low": 0.96, "threshold.voltage.normal_high": 1.04,
        "threshold.voltage.warning_high": 1.09, "threshold.loading.normal_max": 75, "threshold.loading.warning_max": 88,
        "threshold.frequency.low": 49.6, "threshold.pf.min": 0.92,
    }
    r = client.put(f"{API}/settings", headers=auth["sysadmin"], json={"values": values})
    assert r.status_code == 200, r.text  # was HTTP 500 (value too long for audit_log.entity_id varchar(128))
    row = _audit(client, auth, action="settings.update")[0]
    assert len(row["entity_id"]) <= 128 and "(+7 more)" in row["entity_id"]
    assert sorted(row["detail"]["keys"]) == sorted(values)
    assert row["before"]["threshold.loading.normal_max"] == 80 and row["after"]["threshold.loading.normal_max"] == 75
    # reflected immediately in the structured thresholds the whole UI consumes
    t = client.get(f"{API}/settings/thresholds", headers=auth["viewer"]).json()
    assert t["voltage"]["normal_low"] == 0.96 and t["loading"]["warning_max"] == 88 and t["power_factor"]["min"] == 0.92
    # a single-key change keeps the readable key as entity_id
    assert client.put(f"{API}/settings/threshold.pf.min", headers=auth["sysadmin"], json={"value": 0.9}).status_code == 200
    assert _audit(client, auth, action="settings.update")[0]["entity_id"] == "threshold.pf.min"
    # restore defaults
    defaults = {
        "threshold.voltage.warning_low": 0.90, "threshold.voltage.normal_low": 0.95, "threshold.voltage.normal_high": 1.05,
        "threshold.voltage.warning_high": 1.10, "threshold.loading.normal_max": 80, "threshold.loading.warning_max": 90,
        "threshold.frequency.low": 49.5,
    }
    assert client.put(f"{API}/settings", headers=auth["sysadmin"], json={"values": defaults}).status_code == 200
    # ordering is still enforced as a unit
    bad = client.put(f"{API}/settings", headers=auth["sysadmin"], json={"values": {"threshold.loading.normal_max": 95}})
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "invalid_setting_order"
    assert "threshold.loading.normal_max" in bad.json()["error"]["details"]["keys"]
