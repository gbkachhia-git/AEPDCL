"""Fixtures for the AI-AGENTS tests (real PostgreSQL; simulator and publisher are FAKES — tests never touch the shared simulator).

Run (own database so concurrent streams never drop each other's):
    $env:TEST_DB_NAME = "discom_main_test_agents"
    <venv>\\python.exe -m pytest tests/agents -q
"""
from __future__ import annotations

import os

os.environ.setdefault("AGENTS_WORKERS", "false")  # no scheduler thread / alert subscription: tests call tick()/handlers directly
os.environ.setdefault("INTEG_AUTOSTART", "false")  # never pull live simulator data or publish from tests

import pytest  # noqa: E402

from tests.agents.helpers import FakePublisher, FakeSim  # noqa: E402


@pytest.fixture(autouse=True)
def _agents_clean(client):
    from sqlalchemy import text

    from app.core import settings_service as ss
    from app.core.db import get_engine
    from app.modules.agents import simclient

    def wipe():
        with get_engine().begin() as c:
            c.execute(text("TRUNCATE agent_steps, agent_artifacts, agent_runs, ai_approvals, ai_proposals, agent_schedules RESTART IDENTITY CASCADE"))
            c.execute(text("DELETE FROM agent_definition_versions"))
            c.execute(text("DELETE FROM agent_definitions WHERE kind = 'custom'"))
            c.execute(text("UPDATE agent_definitions SET enabled = true"))
            c.execute(text("TRUNCATE telemetry, telemetry_latest"))
            c.execute(text("TRUNCATE alerts, alert_events, alert_comments, notifications, outages, outage_affected RESTART IDENTITY CASCADE"))
            c.execute(text("DELETE FROM external_events"))
        ss.invalidate_cache()

    wipe()
    simclient.set_client(None)
    yield
    simclient.set_client(None)
    wipe()


@pytest.fixture()
def net(client, auth, clean_network):
    """Factory network (2 feeders, 4 DTs, 4 consumers, normally-open tie SW-TIE-001) through the public bulk-upsert API."""
    from tests.factories import load_sample_network

    load_sample_network(client, auth["sysadmin"])
    return True


@pytest.fixture()
def sim():
    """Fake control system installed as the simulator client; records every request."""
    from app.modules.agents import simclient

    fake = FakeSim()
    simclient.set_client(fake.client())
    return fake


@pytest.fixture()
def publisher(monkeypatch):
    """Fake outbound publisher (acks + verifies like the real one); records messages."""
    fake = FakePublisher()
    import app.modules.integration.publisher as pub

    monkeypatch.setattr(pub, "publish_insight", fake)
    return fake


@pytest.fixture()
def P(client, auth):
    """P('operator') -> Principal loaded from the seeded user of that name."""
    from app.core.db import SessionLocal
    from app.core.deps import build_principal
    from app.models.security import User
    from sqlalchemy import select

    def _p(username: str):
        db = SessionLocal()
        try:
            return build_principal(db.scalar(select(User).where(User.username == username)))
        finally:
            db.close()

    return _p


@pytest.fixture()
def dbs(client):
    from app.core.db import SessionLocal

    s = SessionLocal()
    try:
        yield s
    finally:
        s.rollback()
        s.close()
