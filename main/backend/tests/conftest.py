"""Shared fixtures. DB-backed fixtures are opt-in (engine tests stay DB-free).

Requires the devstack Postgres:  <DEV_HOME>\\venv-devstack\\Scripts\\python.exe scripts\\devstack.py up
The test database `discom_main_test` is (re)created once per session and dropped at the end.
"""
from __future__ import annotations

import os

TEST_DB = os.environ.get("TEST_DB_NAME", "discom_main_test")  # streams running tests concurrently use distinct names
ADMIN_DSN = os.environ.get("TEST_ADMIN_DSN", "postgresql://postgres@127.0.0.1:55432/postgres")
os.environ["DATABASE_URL"] = f"postgresql+psycopg://postgres@127.0.0.1:55432/{TEST_DB}"
os.environ["JWT_SECRET"] = "test-secret-test-secret-test-secret-0123456789"
os.environ["LOG_LEVEL"] = "WARNING"
os.environ["LOG_JSON"] = "false"
os.environ["SEED_DEFAULT_PASSWORD"] = "Demo@12345"
os.environ["LOGIN_MAX_FAILURES"] = "5"
# Background workers started by the app lifespan (live-simulator sync/backfill, insights, analytics, report workers) query the test DB while
# fixtures TRUNCATE it => intermittent `DeadlockDetected` / "server closed the connection". Off by default for every test directory
# (a directory conftest or a test can still override: setdefault). ALERTS_WORKERS / AGENTS_AUTOSTART are NOT touched here.
for _k in ("INTEG_AUTOSTART", "INTEG_AUTOSYNC", "INTEG_BACKFILL", "DASHBOARD_INSIGHTS_BG", "REPORTS_WORKERS", "ANALYTICS_AUTOSTART"):
    os.environ.setdefault(_k, "false")

import pytest  # noqa: E402

PASSWORD = "Demo@12345"
ROLE_USERS = {
    "system_admin": "sysadmin", "discom_admin": "discomadmin", "control_room_operator": "operator",
    "electrical_engineer": "engineer", "gis_engineer": "gisengineer", "asset_manager": "assetmgr",
    "management_viewer": "viewer", "ai_analyst": "analyst",
}


def _recreate_test_db() -> None:
    import psycopg

    with psycopg.connect(ADMIN_DSN, autocommit=True) as c:
        c.execute(f'DROP DATABASE IF EXISTS "{TEST_DB}" WITH (FORCE)')
        c.execute(f'CREATE DATABASE "{TEST_DB}"')


def _drop_test_db() -> None:
    import psycopg

    try:
        from app.core.db import dispose_engine

        dispose_engine()
        with psycopg.connect(ADMIN_DSN, autocommit=True) as c:
            c.execute(f'DROP DATABASE IF EXISTS "{TEST_DB}" WITH (FORCE)')
    except Exception:
        pass


@pytest.fixture(scope="session")
def client():
    _recreate_test_db()
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as c:  # runs lifespan: schema + seed
        yield c
    _drop_test_db()


@pytest.fixture(scope="session")
def tokens(client):
    out = {}
    for role, uname in ROLE_USERS.items():
        r = client.post("/api/v1/auth/login", json={"username": uname, "password": PASSWORD})
        assert r.status_code == 200, r.text
        out[role] = r.json()["access_token"]
    return out


@pytest.fixture(scope="session")
def auth(tokens):
    """auth['operator'] -> headers dict (by role name or username)."""
    h = {role: {"Authorization": f"Bearer {t}"} for role, t in tokens.items()}
    h.update({uname: h[role] for role, uname in ROLE_USERS.items()})
    return h


@pytest.fixture()
def db(client, clean_network):
    """ORM session. Depends on `clean_network` so that teardown order is always: close session (release locks) → wipe tables.
    (A session left open in a transaction would otherwise block the TRUNCATE forever.)"""
    from app.core.db import SessionLocal

    s = SessionLocal()
    try:
        yield s
    finally:
        s.rollback()
        s.close()


@pytest.fixture()
def clean_network(client):
    """Empty all asset/telemetry tables (not users/settings/audit) before AND after the test."""
    from sqlalchemy import text

    from app.core.db import get_engine

    def wipe():
        with get_engine().begin() as c:
            c.execute(text("UPDATE users SET scope_org_unit_id = NULL"))  # users reference org_units: never CASCADE into them
            c.execute(text("TRUNCATE asset_connections, asset_history, maintenance_records, consumers, telemetry, telemetry_latest, "
                           "telemetry_hourly, telemetry_daily, assets RESTART IDENTITY"))
            c.execute(text("DELETE FROM org_units"))
        from app.core.deps import clear_principal_cache, clear_scope_cache

        clear_scope_cache()
        clear_principal_cache()

    wipe()
    yield
    wipe()
