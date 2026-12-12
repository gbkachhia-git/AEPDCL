"""Test harness: real FastAPI app + real PostgreSQL (discom_sim_test) + real MQTT broker (devstack, isolated topic prefix)."""
from __future__ import annotations

import os

# --- environment must be fixed BEFORE the app is imported -------------------------------------------------------
TEST_DB = "postgresql+psycopg://postgres@127.0.0.1:55432/discom_sim_test"
os.environ["SIM_DATABASE_URL"] = TEST_DB
os.environ["SIM_MQTT_PREFIX"] = "discomtest"          # never collide with a dev server publishing on 'discom/#'
os.environ["SIM_AUTOSTART"] = "false"
os.environ["SIM_SEED_HISTORY_DAYS"] = "3"
os.environ["SIM_API_KEY"] = "test-api-key-123"
os.environ["SIM_JWT_SECRET"] = "test-secret-0123456789abcdef0123456789"
assert "discom_sim_test" in os.environ["SIM_DATABASE_URL"], "refusing to run tests against a non-test database"

import time  # noqa: E402

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

KEY = {"X-API-Key": "test-api-key-123"}
API = "/api/v1"


@pytest.fixture(scope="session")
def client():
    from app import db
    db.drop_database(TEST_DB)
    from app.main import app
    with TestClient(app) as c:
        yield c


@pytest.fixture(scope="session")
def rt(client):
    from app.runtime import runtime
    assert runtime.loaded, "network failed to seed"
    return runtime


@pytest.fixture(scope="session")
def H():
    return KEY


@pytest.fixture(scope="session")
def tokens(client):
    out = {}
    for u in ("simadmin", "simoperator", "simviewer"):
        r = client.post(f"{API}/auth/login", json={"username": u, "password": "Sim@12345"})
        assert r.status_code == 200, r.text
        out[u] = {"Authorization": "Bearer " + r.json()["access_token"]}
    return out


@pytest.fixture(autouse=True)
def _restore_state(request):
    """After every test: stop scenarios, restore baseline switch states, normal receiver mode, stopped sim."""
    yield
    if "rt" not in request.fixturenames and "client" not in request.fixturenames:
        return
    from app.runtime import runtime as r
    if not r.loaded:
        return
    with r.lock:
        try:
            r.scenario_stop(None, True)
        except Exception:
            pass
        for sid in r.grid.switch_ids:
            base_closed = not r.sw.get(sid, {}).get("normally_open", False)
            if r.closed.get(sid, True) != base_closed or r.sw.get(sid, {}).get("trip"):
                r.apply_switch(sid, base_closed, by="test-reset", reason="reset", trip=False)
        r.receivers.configure("normal")
        r.state = "stopped"
        for _ in range(2):
            r.tick(0.0, kick=True)


def tick(rt, n: int = 1, dt: float = 5.0, meters: bool = False):
    """Run n simulation ticks synchronously (deterministic; independent of the background loop)."""
    out = []
    with rt.lock:
        prev = rt.state
        rt.state = "running"
        try:
            for _ in range(n):
                if meters:
                    rt.last_meter_pub = 0.0
                out += rt.tick(dt)
        finally:
            rt.state = prev
    return out


def val(rt, asset_id: str, key: str, default=None):
    e = rt.latest.get(asset_id)
    return e["values"].get(key, default) if e else default


def wait_until(fn, timeout=20.0, every=0.2):
    t0 = time.time()
    while time.time() - t0 < timeout:
        r = fn()
        if r:
            return r
        time.sleep(every)
    return None
