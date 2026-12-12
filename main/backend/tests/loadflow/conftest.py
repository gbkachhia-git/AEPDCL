"""Fixtures for the GRID-LF test-suite. Own database (`discom_main_lf_test`) so parallel streams never drop each other's test DB.
Run on its own:  python -m pytest tests/loadflow -q   (the devstack Postgres must be up; `-m "not sim"` skips tests that need the live simulator)."""
from __future__ import annotations

import os

TEST_DB = "discom_main_lf_test"
ADMIN_DSN = os.environ.get("TEST_ADMIN_DSN", "postgresql://postgres@127.0.0.1:55432/postgres")
os.environ["DATABASE_URL"] = f"postgresql+psycopg://postgres@127.0.0.1:55432/{TEST_DB}"  # overrides tests/conftest.py (loaded first)
os.environ["LF_DEV_FEED"] = "0"
os.environ["LOG_LEVEL"] = "WARNING"
os.environ["LOG_JSON"] = "false"

from datetime import datetime, timedelta, timezone  # noqa: E402

import pytest  # noqa: E402

PASSWORD = "Demo@12345"
T0 = datetime(2026, 11, 10, 12, 0, tzinfo=timezone.utc)


def pytest_configure(config):
    config.addinivalue_line("markers", "sim: needs the live simulator on :8001 (skipped when unreachable)")


@pytest.fixture(scope="session")
def lf_client():
    import psycopg

    with psycopg.connect(ADMIN_DSN, autocommit=True) as c:
        c.execute(f'DROP DATABASE IF EXISTS "{TEST_DB}" WITH (FORCE)')
        c.execute(f'CREATE DATABASE "{TEST_DB}"')
    from fastapi.testclient import TestClient

    from tests.loadflow.lf_dev_app import app

    with TestClient(app) as c:
        yield c
    try:
        from app.core.db import dispose_engine

        dispose_engine()
        with psycopg.connect(ADMIN_DSN, autocommit=True) as c:
            c.execute(f'DROP DATABASE IF EXISTS "{TEST_DB}" WITH (FORCE)')
    except Exception:  # noqa: BLE001
        pass


def _login(c, user):
    r = c.post("/api/v1/auth/login", json={"username": user, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


@pytest.fixture(scope="session")
def H(lf_client):
    """H['engineer'] -> auth headers (engineer: loadflow:run + whatif:run; operator: read only; viewer: no loadflow access)."""
    return {u: _login(lf_client, u) for u in ("sysadmin", "engineer", "operator", "viewer")}


@pytest.fixture()
def db(lf_client):
    from app.core.db import SessionLocal

    s = SessionLocal()
    try:
        yield s
    finally:
        s.rollback()
        s.close()


def wipe():
    from sqlalchemy import text

    from app.core.db import get_engine

    with get_engine().begin() as c:
        c.execute(text("TRUNCATE lf_results, lf_studies, whatif_studies RESTART IDENTITY CASCADE"))
        c.execute(text("UPDATE users SET scope_org_unit_id = NULL"))
        c.execute(text("TRUNCATE asset_connections, asset_history, maintenance_records, consumers, telemetry, telemetry_latest, telemetry_hourly, "
                       "telemetry_daily, assets RESTART IDENTITY"))
        c.execute(text("DELETE FROM org_units"))
    from app.core.deps import clear_principal_cache, clear_scope_cache

    clear_scope_cache()
    clear_principal_cache()


def put_telemetry(db, asset_id: str, asset_type: str, ts: datetime, values: dict, latest: bool = True) -> None:
    from app.modules.telemetry import repository as repo

    row = repo.normalize_message({"asset_id": asset_id, "asset_type": asset_type, "ts": ts.isoformat(), "values": values, "quality": "good"})
    repo.bulk_insert(db, [row])
    if latest:
        repo.upsert_latest(db, [row])


DT_LOAD_KW = {"DT-0001": 220.0, "DT-0002": 180.0, "DT-0003": 260.0, "DT-0004": 150.0}


def seed_telemetry(db, ts: datetime, scale: float = 1.0, latest: bool = True) -> None:
    for dt, kw in DT_LOAD_KW.items():
        p = kw * scale
        put_telemetry(db, dt, "distribution_transformer", ts, {"p_kw": p, "q_kvar": p * 0.45, "v_ll_kv": 0.41, "v_hv_kv": 10.9, "loading_pct": p / 5.0}, latest)
    put_telemetry(db, "PTR-SS01-1", "power_transformer", ts, {"v_hv_kv": 33.1, "tap_pos": 0, "v_ll_kv": 11.0, "p_kw": sum(DT_LOAD_KW.values()) * scale}, latest)


@pytest.fixture()
def net(lf_client, H, db):
    """Factory network (tests/factories.sample_network via the public bulk-upsert API) + DT/PTR telemetry at T0 (also 'latest')."""
    from tests.factories import load_sample_network

    wipe()
    load_sample_network(lf_client, H["sysadmin"])
    seed_telemetry(db, T0)
    yield {"t0": T0}
    db.rollback()  # release the session's read locks first — TRUNCATE would otherwise wait for it forever
    wipe()


def hours(n: float) -> timedelta:
    return timedelta(hours=n)
