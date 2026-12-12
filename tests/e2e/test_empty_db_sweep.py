"""Cold-start robustness: boot a FRESH main backend against a brand-new EMPTY database (no master sync, no telemetry) and call every
parameter-less GET endpoint. A user can open any page in the first minute after installation; nothing may answer 5xx."""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
import requests

from sweep_get import sweep

ROOT = Path(__file__).resolve().parents[2]
PORT = 8131
DB = "discom_main_e2e_cold"
ADMIN = "postgresql://postgres@127.0.0.1:55432/postgres"


@pytest.fixture(scope="module")
def cold_app(tmp_path_factory):
    import psycopg

    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute(f'DROP DATABASE IF EXISTS "{DB}" WITH (FORCE)')
        c.execute(f'CREATE DATABASE "{DB}"')
    env = dict(os.environ)
    env.update({"PYTHONDONTWRITEBYTECODE": "1", "ENV": "dev", "DATABASE_URL": f"postgresql+psycopg://postgres@127.0.0.1:55432/{DB}",
                "JWT_SECRET": "e2e-cold-db-jwt-secret-at-least-32-bytes-long!", "AUTO_CREATE_SCHEMA": "true", "SEED_ON_START": "true",
                "INTEG_AUTOSTART": "false", "INTEG_AUTOSYNC": "false", "INTEG_BACKFILL": "false", "ALERTS_WORKERS": "false",
                "ANALYTICS_AUTOSTART": "false", "DASHBOARD_INSIGHTS_BG": "false", "REPORTS_WORKERS": "false", "LOG_JSON": "false",
                "REPORTS_DIR": str(tmp_path_factory.mktemp("reports"))})
    log = open(tmp_path_factory.mktemp("log") / "cold.log", "wb")
    p = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(PORT)],
                         cwd=str(ROOT / "main" / "backend"), env=env, stdout=log, stderr=log)
    try:
        for _ in range(90):
            try:
                if requests.get(f"http://127.0.0.1:{PORT}/health", timeout=2).status_code == 200:
                    break
            except requests.RequestException:
                pass
            time.sleep(1)
        else:
            raise AssertionError("cold app did not start")
        yield f"http://127.0.0.1:{PORT}"
    finally:
        p.terminate()
        try:
            p.wait(timeout=20)
        except subprocess.TimeoutExpired:
            p.kill()
        with psycopg.connect(ADMIN, autocommit=True) as c:
            c.execute(f'DROP DATABASE IF EXISTS "{DB}" WITH (FORCE)')


def test_no_get_endpoint_returns_5xx_on_empty_database(cold_app):
    out = sweep(cold_app)
    assert out["total"] >= 100, out["total"]
    assert not out["server_errors"], [(e["path"], e["status"], e["body"][:120]) for e in out["server_errors"]]
    # the 4xx answers on an empty DB must be deliberate "no data / missing selector" messages
    for e in out["client_errors"]:
        assert e["status"] == 422, (e["path"], e["status"])
