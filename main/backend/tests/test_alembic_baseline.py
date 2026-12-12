"""Alembic baseline: migrated schema == models (no drift), audit trigger present, downgrade works.

Runs `alembic` in a SUBPROCESS against a private scratch database so it never touches the session fixtures' DB
(alembic/env.py reads DATABASE_URL at import time).  Requires the devstack Postgres (127.0.0.1:55432).
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import psycopg
import pytest

pytestmark = pytest.mark.db

BACKEND = Path(__file__).resolve().parents[1]
ADMIN_DSN = os.environ.get("TEST_ADMIN_DSN", "postgresql://postgres@127.0.0.1:55432/postgres")
SCRATCH = os.environ.get("TEST_ALEMBIC_DB", "discom_main_test_alembic")


def _alembic(*args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ, DATABASE_URL=f"postgresql+psycopg://postgres@127.0.0.1:55432/{SCRATCH}", PYTHONDONTWRITEBYTECODE="1")
    return subprocess.run([sys.executable, "-m", "alembic", *args], cwd=BACKEND, env=env, capture_output=True, text=True, timeout=300)


def _scalar(sql: str):
    with psycopg.connect(f"postgresql://postgres@127.0.0.1:55432/{SCRATCH}") as c:
        return c.execute(sql).fetchone()[0]


@pytest.fixture(scope="module")
def scratch_db():
    with psycopg.connect(ADMIN_DSN, autocommit=True) as c:
        c.execute(f'DROP DATABASE IF EXISTS "{SCRATCH}" WITH (FORCE)')
        c.execute(f'CREATE DATABASE "{SCRATCH}"')
    yield SCRATCH
    with psycopg.connect(ADMIN_DSN, autocommit=True) as c:
        c.execute(f'DROP DATABASE IF EXISTS "{SCRATCH}" WITH (FORCE)')


def test_baseline_upgrade_has_no_drift_and_downgrades(scratch_db):
    r = _alembic("upgrade", "head")
    assert r.returncode == 0, r.stderr[-2000:]

    n_tables = _scalar("select count(*) from information_schema.tables where table_schema='public' "
                       "and table_type='BASE TABLE' and table_name<>'alembic_version'")
    assert n_tables >= 60, f"expected the full application schema, got {n_tables} tables"
    assert _scalar("select version_num from alembic_version") == "0001"

    # no drift between migrated schema and SQLAlchemy metadata
    chk = _alembic("check")
    assert chk.returncode == 0, (chk.stdout + chk.stderr)[-2500:]
    assert "No new upgrade operations detected" in (chk.stdout + chk.stderr)

    # append-only audit log trigger installed and effective
    assert _scalar("select count(*) from pg_trigger where tgname='trg_audit_log_immutable'") == 1
    with psycopg.connect(f"postgresql://postgres@127.0.0.1:55432/{SCRATCH}") as c:
        c.execute("insert into audit_log (ts, action, entity_type, outcome) values (now(),'t','t','success')")
        c.commit()
        with pytest.raises(psycopg.errors.RaiseException):
            c.execute("update audit_log set action='x'")
        c.rollback()
        with pytest.raises(psycopg.errors.RaiseException):
            c.execute("delete from audit_log")
        c.rollback()

    # downgrade removes every application object; re-upgrade works
    d = _alembic("downgrade", "base")
    assert d.returncode == 0, d.stderr[-2000:]
    assert _scalar("select count(*) from information_schema.tables where table_schema='public' "
                   "and table_type='BASE TABLE' and table_name<>'alembic_version'") == 0
    assert _scalar("select count(*) from pg_proc where proname in ('audit_log_immutable','assets_geom_sync')") == 0
    u = _alembic("upgrade", "head")
    assert u.returncode == 0, u.stderr[-2000:]
