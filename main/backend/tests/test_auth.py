"""Authentication, token lifecycle, lockout, and the RBAC matrix for every seeded role."""
from __future__ import annotations

import pytest

from app.core.permissions import ALL_PERMISSIONS, ROLE_PERMISSIONS
from tests.conftest import PASSWORD, ROLE_USERS

API = "/api/v1"


def login(client, username, password=PASSWORD):
    return client.post(f"{API}/auth/login", json={"username": username, "password": password})


def test_health_is_public_and_reports_db(client):
    r = client.get("/health")
    assert r.status_code == 200 and r.json()["db"] is True
    assert set(r.json()["features"]) == {"postgis", "timescaledb"}


def test_login_success_returns_tokens_and_profile(client):
    r = login(client, "operator")
    assert r.status_code == 200
    body = r.json()
    assert body["token_type"] == "bearer" and body["expires_in"] == 8 * 3600
    assert body["user"]["username"] == "operator" and body["user"]["roles"] == ["control_room_operator"]
    assert "ops:switch" in body["user"]["permissions"]


def test_login_is_case_insensitive_on_username_and_rejects_bad_password(client):
    assert login(client, "  OPERATOR ").status_code == 200
    r = login(client, "operator", "wrong")
    assert r.status_code == 401 and r.json()["error"]["code"] == "invalid_credentials"
    assert login(client, "no-such-user").status_code == 401  # same error: no user enumeration


def test_protected_endpoint_requires_token(client):
    r = client.get(f"{API}/auth/me")
    assert r.status_code == 401 and r.json()["error"]["code"] == "unauthorized"
    r = client.get(f"{API}/auth/me", headers={"Authorization": "Bearer not.a.jwt"})
    assert r.status_code == 401 and r.json()["error"]["code"] == "invalid_token"


def test_refresh_rotation_and_logout_revocation(client):
    t = login(client, "viewer").json()
    r1 = client.post(f"{API}/auth/refresh", json={"refresh_token": t["refresh_token"]})
    assert r1.status_code == 200
    # refresh tokens are single-use
    assert client.post(f"{API}/auth/refresh", json={"refresh_token": t["refresh_token"]}).status_code == 401
    new = r1.json()
    assert client.get(f"{API}/auth/me", headers={"Authorization": f"Bearer {new['access_token']}"}).status_code == 200
    h = {"Authorization": f"Bearer {new['access_token']}"}
    assert client.post(f"{API}/auth/logout", json={"refresh_token": new["refresh_token"]}, headers=h).status_code == 200
    assert client.post(f"{API}/auth/refresh", json={"refresh_token": new["refresh_token"]}).status_code == 401
    # an access token cannot be used as a refresh token (and vice versa)
    assert client.post(f"{API}/auth/refresh", json={"refresh_token": new["access_token"]}).status_code == 401


def test_change_password_invalidates_old_tokens(client, auth):
    # create a throwaway user so we do not disturb the seeded ones
    r = client.post(f"{API}/admin/users", headers=auth["sysadmin"],
                    json={"username": "pwuser", "password": "Initial@123", "roles": ["management_viewer"]})
    assert r.status_code == 201, r.text
    old = login(client, "pwuser", "Initial@123").json()
    h = {"Authorization": f"Bearer {old['access_token']}"}
    assert client.post(f"{API}/auth/change-password", headers=h, json={"old_password": "bad", "new_password": "Another@123"}).status_code == 400
    assert client.post(f"{API}/auth/change-password", headers=h, json={"old_password": "Initial@123", "new_password": "short"}).status_code == 422
    ok = client.post(f"{API}/auth/change-password", headers=h, json={"old_password": "Initial@123", "new_password": "Another@123"})
    assert ok.status_code == 200
    assert client.get(f"{API}/auth/me", headers=h).status_code == 401  # old access token revoked via token_version
    assert login(client, "pwuser", "Initial@123").status_code == 401
    assert login(client, "pwuser", "Another@123").status_code == 200


def test_account_lockout_after_repeated_failures(client, auth):
    client.post(f"{API}/admin/users", headers=auth["sysadmin"], json={"username": "lockme", "password": "Secret@123", "roles": ["management_viewer"]})
    for _ in range(5):
        assert login(client, "lockme", "bad").status_code == 401
    r = login(client, "lockme", "Secret@123")  # correct password but locked
    assert r.status_code == 429 and r.json()["error"]["code"] == "account_locked"
    # an admin can unlock by (re)activating
    uid = client.get(f"{API}/admin/users", headers=auth["sysadmin"], params={"q": "lockme"}).json()["items"][0]["id"]
    assert client.post(f"{API}/admin/users/{uid}/activate", headers=auth["sysadmin"]).status_code == 200
    assert login(client, "lockme", "Secret@123").status_code == 200


def test_deactivated_user_cannot_login_and_token_dies(client, auth):
    client.post(f"{API}/admin/users", headers=auth["sysadmin"], json={"username": "gone", "password": "Secret@123", "roles": ["management_viewer"]})
    tok = login(client, "gone", "Secret@123").json()["access_token"]
    uid = client.get(f"{API}/admin/users", headers=auth["sysadmin"], params={"q": "gone"}).json()["items"][0]["id"]
    assert client.post(f"{API}/admin/users/{uid}/deactivate", headers=auth["sysadmin"]).status_code == 200
    assert client.get(f"{API}/auth/me", headers={"Authorization": f"Bearer {tok}"}).status_code == 401
    r = login(client, "gone", "Secret@123")
    assert r.status_code == 403 and r.json()["error"]["code"] == "account_disabled"


# ------------------------------------------------------------------ RBAC matrix
@pytest.mark.parametrize("role", list(ROLE_USERS))
def test_seeded_role_permissions_match_matrix(client, auth, role):
    me = client.get(f"{API}/auth/me", headers=auth[role]).json()
    assert me["roles"] == [role]
    assert set(me["permissions"]) == set(ROLE_PERMISSIONS[role])


def test_permission_catalogue_is_complete(client, auth):
    perms = {p["name"] for p in client.get(f"{API}/admin/permissions", headers=auth["sysadmin"]).json()["items"]}
    assert perms == {n for n, _ in ALL_PERMISSIONS}
    assert len(perms) == 38


def test_discom_admin_lacks_only_admin_roles():
    assert set(ROLE_PERMISSIONS["system_admin"]) - set(ROLE_PERMISSIONS["discom_admin"]) == {"admin:roles"}


# (method, path, json, set of roles allowed). Anything not listed must be 403.
ENDPOINT_MATRIX = [
    ("GET", f"{API}/admin/users", None, {"permission": "admin:users"}),
    ("GET", f"{API}/admin/audit", None, {"permission": "audit:read"}),
    ("GET", f"{API}/admin/roles", None, {"any": ["admin:users", "admin:roles"]}),
    ("PUT", f"{API}/settings", {"values": {"dashboard.refresh_s": 5}}, {"permission": "admin:config"}),
    ("POST", f"{API}/assets", {"asset_id": "RBAC-1", "asset_type": "other_der", "name": "x"}, {"permission": "assets:write"}),
    ("GET", f"{API}/assets", None, {"permission": "assets:read"}),
    ("POST", f"{API}/assets/bulk-upsert", {"assets": []}, {"permission": "integration:manage"}),
    ("GET", f"{API}/telemetry/latest", None, {"any": ["telemetry:read", "dashboard:read"]}),
    ("GET", f"{API}/ws/stats", None, {"permission": "admin:config"}),
]


@pytest.mark.parametrize("method,path,body,rule", ENDPOINT_MATRIX, ids=[f"{m} {p.replace(API, '')}" for m, p, _, _ in ENDPOINT_MATRIX])
def test_endpoint_rbac_matrix(client, auth, clean_network, method, path, body, rule):
    for role in ROLE_USERS:
        perms = set(ROLE_PERMISSIONS[role])
        allowed = (rule["permission"] in perms) if "permission" in rule else any(p in perms for p in rule["any"])
        r = client.request(method, path, json=body, headers=auth[role])
        if allowed:
            assert r.status_code not in (401, 403), f"{role} should be allowed on {method} {path}: {r.status_code} {r.text}"
        else:
            assert r.status_code == 403, f"{role} should be denied on {method} {path}: got {r.status_code}"
            assert r.json()["error"]["code"] == "forbidden"
            assert "required" in r.json()["error"]["details"]
        if method == "POST" and path.endswith("/assets") and allowed:
            client.delete(f"{API}/assets/RBAC-1", headers=auth["sysadmin"])  # tidy for the next role


def test_denied_access_is_audited(client, auth):
    client.get(f"{API}/admin/users", headers=auth["viewer"])
    rows = client.get(f"{API}/admin/audit", headers=auth["sysadmin"], params={"action": "access.denied", "actor": "viewer"}).json()["items"]
    assert rows and rows[0]["outcome"] == "denied" and rows[0]["detail"]["required"] == ["admin:users"]
