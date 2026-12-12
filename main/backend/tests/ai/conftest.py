"""AI-CORE test fixtures. Uses its OWN database (`discom_main_test_ai`) so it never collides with other streams' test runs.

Run:  <venv-main-ai>\\Scripts\\python.exe -m pytest tests/ai -q -p no:cacheprovider
Needs the devstack Postgres on 127.0.0.1:55432 (scripts/devstack.py up).
"""
from __future__ import annotations

import os

TEST_DB = "discom_main_test_ai"
ADMIN_DSN = os.environ.get("TEST_ADMIN_DSN", "postgresql://postgres@127.0.0.1:55432/postgres")
os.environ["DATABASE_URL"] = f"postgresql+psycopg://postgres@127.0.0.1:55432/{TEST_DB}"
os.environ["JWT_SECRET"] = "test-secret-test-secret-test-secret-0123456789"
os.environ["LOG_LEVEL"] = "WARNING"
os.environ["LOG_JSON"] = "false"
os.environ["SEED_DEFAULT_PASSWORD"] = "Demo@12345"
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
# other streams' background workers must not run during AI tests (they would race the DB drop)
os.environ["INTEG_AUTOSTART"] = "false"
os.environ["ALERTS_WORKERS"] = "false"
os.environ["DASHBOARD_INSIGHTS_BG"] = "false"

import pytest  # noqa: E402

PASSWORD = "Demo@12345"
USERS = {"sysadmin": "sysadmin", "operator": "operator", "viewer": "viewer", "analyst": "analyst", "gisengineer": "gisengineer", "engineer": "engineer"}


def _recreate() -> None:
    import psycopg

    with psycopg.connect(ADMIN_DSN, autocommit=True) as c:
        c.execute(f'DROP DATABASE IF EXISTS "{TEST_DB}" WITH (FORCE)')
        c.execute(f'CREATE DATABASE "{TEST_DB}"')


def _drop() -> None:
    import psycopg

    try:
        from app.core.db import dispose_engine

        dispose_engine()
        with psycopg.connect(ADMIN_DSN, autocommit=True) as c:
            c.execute(f'DROP DATABASE IF EXISTS "{TEST_DB}" WITH (FORCE)')
    except Exception:  # noqa: BLE001
        pass


@pytest.fixture(scope="session")
def client():
    _recreate()
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as c:  # lifespan: schema, seeds, AI startup hook (KB seed + RO role)
        from app.core.db import SessionLocal
        from tests.ai import seed_data

        db = SessionLocal()
        try:
            c.dataset = seed_data.build(db)  # type: ignore[attr-defined]
        finally:
            db.close()
        yield c
    _drop()


@pytest.fixture(scope="session")
def dataset(client):
    return client.dataset


@pytest.fixture(scope="session")
def auth(client):
    out = {}
    for name in USERS:
        r = client.post("/api/v1/auth/login", json={"username": name, "password": PASSWORD})
        assert r.status_code == 200, r.text
        out[name] = {"Authorization": f"Bearer {r.json()['access_token']}"}
    return out


@pytest.fixture(scope="session")
def zone1_user(client, dataset, auth):
    """A management viewer whose data scope is Zone 1 only."""
    from sqlalchemy import select

    from app.core.db import SessionLocal
    from app.core.security import hash_password
    from app.models.security import Role, User

    db = SessionLocal()
    try:
        u = User(username="zone1viewer", email="z1@example.com", full_name="Zone 1 Viewer", password_hash=hash_password(PASSWORD), is_active=True,
                 scope_org_unit_id=dataset["units"]["Z1"])
        u.roles = [db.scalar(select(Role).where(Role.name == "management_viewer"))]
        db.add(u)
        db.commit()
    finally:
        db.close()
    r = client.post("/api/v1/auth/login", json={"username": "zone1viewer", "password": PASSWORD})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


@pytest.fixture()
def db(client):
    from app.core.db import SessionLocal

    s = SessionLocal()
    try:
        yield s
    finally:
        s.close()


def ask(client, headers, question, session_id=None, chart=None):
    body = {"question": question}
    if session_id:
        body["session_id"] = session_id
    if chart:
        body["chart"] = chart
    r = client.post("/api/v1/nlq/ask", json=body, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()
