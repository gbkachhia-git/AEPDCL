"""Integration-hub test fixtures.

* Own database `discom_main_integ_test` (created/dropped per session) so these tests never collide with other streams'
  `discom_main_test`.  Requires devstack Postgres + MQTT, and — for the live tests — the simulator on :8001.
* INTEG_AUTOSTART=false: the app does not start the background runtime; tests drive the pipeline/transports explicitly.
"""
from __future__ import annotations

import os

TEST_DB = "discom_main_integ_test"
ADMIN_DSN = os.environ.get("TEST_ADMIN_DSN", "postgresql://postgres@127.0.0.1:55432/postgres")
os.environ["DATABASE_URL"] = f"postgresql+psycopg://postgres@127.0.0.1:55432/{TEST_DB}"
os.environ["INTEG_AUTOSTART"] = "false"
os.environ["JWT_SECRET"] = "test-secret-test-secret-test-secret-0123456789"
os.environ["LOG_LEVEL"] = "WARNING"
os.environ["LOG_JSON"] = "false"

import httpx  # noqa: E402
import pytest  # noqa: E402

SIM_BASE = os.environ.get("SIM_BASE_URL", "http://127.0.0.1:8001/api/v1")
SIM_KEY = os.environ.get("SIM_API_KEY", "sim-demo-key-change-me")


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

    with TestClient(app) as c:
        yield c
    _drop_test_db()


@pytest.fixture(scope="session")
def sim():
    """Authenticated httpx client for the live simulator (tests are skipped if it is not reachable)."""
    c = httpx.Client(base_url=SIM_BASE, headers={"X-API-Key": SIM_KEY}, timeout=30)
    try:
        c.get("/sim/status").raise_for_status()
    except Exception as e:  # noqa: BLE001
        pytest.skip(f"simulator not reachable at {SIM_BASE}: {e}")
    yield c
    c.close()


@pytest.fixture(scope="session")
def mqtt_ok():
    import socket

    try:
        with socket.create_connection(("127.0.0.1", 1883), timeout=2):
            pass
    except OSError as e:
        pytest.skip(f"MQTT broker not reachable: {e}")


@pytest.fixture()
def db(client):
    from app.core.db import SessionLocal

    s = SessionLocal()
    try:
        yield s
    finally:
        s.rollback()
        s.close()


@pytest.fixture()
def fresh_pipeline():
    """A clean pipeline + stats for each test (decimation memory, seq tracker, id cache)."""
    from app.modules.ingestion.pipeline import IngestPipeline, pipeline
    from app.modules.ingestion.stats import stats

    stats.reset()
    pipeline.seq = type(pipeline.seq)(lag=pipeline.seq.lag, on_gap=pipeline.seq.on_gap, on_restart=pipeline.seq.on_restart)
    pipeline._ids.clear()  # noqa: SLF001
    pipeline.reset_decimation()
    return pipeline


@pytest.fixture(scope="session")
def synced(client, sim):
    """Run the real master-data sync once per session (assets, connectivity, meters, consumers, nameplate)."""
    from app.core.db import session_scope
    from app.modules.integration import service, sync
    from app.modules.integration.runtime import runtime

    with session_scope() as s:
        service.seed_defaults(s)
    c = runtime.sim_client()
    try:
        with session_scope() as s:
            out = sync.run_master_sync(s, c, by="pytest")
    finally:
        c.close()
    assert out["gis"]["status"] in ("ok", "partial"), out
    return out
