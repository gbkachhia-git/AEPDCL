"""Fixtures for the ALERTS stream tests (real PostgreSQL).

Run (own database so concurrent streams never drop each other's):
    $env:TEST_DB_NAME = "discom_main_test_alerts"
    <venv>\\python.exe -m pytest tests/alerts -q
"""
from __future__ import annotations

import os

os.environ.setdefault("ALERTS_WORKERS", "false")  # tests call engine/scheduler functions directly
os.environ.setdefault("INTEG_AUTOSTART", "false")  # never pull live simulator data / publish into the shared simulator from tests

import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _alerts_clean(client):
    from sqlalchemy import text

    from app.core import settings_service as ss
    from app.core.db import get_engine
    from app.modules.alerts import notifications as nt
    from app.modules.alerts import service as svc
    from app.modules.alerts.rules import ENGINE

    def wipe():
        with get_engine().begin() as c:
            c.execute(text("TRUNCATE alerts, alert_events, alert_comments, notifications, notification_prefs, outages, outage_affected RESTART IDENTITY CASCADE"))
            c.execute(text("TRUNCATE telemetry, telemetry_latest"))
        ENGINE.state.clear()
        ENGINE.active_keys.clear()
        ENGINE.watermark = None
        svc.clear_caches()

    def auto_publish(value: bool):
        with get_engine().begin() as c:
            c.execute(text("UPDATE app_settings SET value = CAST(:v AS jsonb) WHERE key = 'alerts.auto_publish_enabled'"), {"v": "true" if value else "false"})
        ss.invalidate_cache()

    wipe()
    auto_publish(False)  # outward publication is exercised only by the tests that install a fake publisher
    nt.SYNC = True  # run outward publication inline
    yield
    wipe()
    auto_publish(True)
    nt.SYNC = False


@pytest.fixture()
def net(client, auth, clean_network):
    """Factory network (2 feeders, 4 DTs, 4 consumers, a normally-open tie) loaded through the public bulk-upsert API."""
    from app.modules.alerts import service as svc
    from tests.factories import load_sample_network

    load_sample_network(client, auth["sysadmin"])
    svc.clear_caches()
    return True


@pytest.fixture()
def set_setting(client):
    """set_setting(key, value) — changes an app_settings value and reloads the rule engine; restored on teardown."""
    from sqlalchemy import select

    from app.core import settings_service as ss
    from app.core.db import SessionLocal
    from app.models.security import AppSetting
    from app.modules.alerts.rules import ENGINE

    saved: dict[str, object] = {}

    def _set(key: str, value):
        db = SessionLocal()
        try:
            row = db.scalar(select(AppSetting).where(AppSetting.key == key))
            assert row is not None, key
            saved.setdefault(key, row.value)
            row.value = value
            db.commit()
            ss.invalidate_cache()
            ENGINE.reload(db)
        finally:
            db.close()

    yield _set
    db = SessionLocal()
    try:
        for k, v in saved.items():
            row = db.scalar(select(AppSetting).where(AppSetting.key == k))
            row.value = v
        db.commit()
        ss.invalidate_cache()
        ENGINE.reload(db)
    finally:
        db.close()


@pytest.fixture()
def engine(client):
    """The shared rule engine, freshly reloaded from the database."""
    from app.core.db import SessionLocal
    from app.modules.alerts.rules import ENGINE

    db = SessionLocal()
    try:
        ENGINE.reload(db)
    finally:
        db.close()
    return ENGINE
