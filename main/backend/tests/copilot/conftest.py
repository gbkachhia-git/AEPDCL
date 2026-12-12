"""Fixtures for the COPILOT tests (real PostgreSQL, no simulator, no LLM).

Run with its own database (the shared conftest reads TEST_DB_NAME at import time):

    $env:TEST_DB_NAME = "discom_main_test_copilot"
    <venv-main-copilot>\\python.exe -m pytest tests/copilot -q -p no:cacheprovider

The `net` fixture is the dashboard stream's now-relative network (3 feeders, 6 DTs, 3 PTRs, 12 meters, 2 solar plants, BESS) with engineered
operating states (DT-0001 112 %, PTR-SS01-1 101.5 %, DT-0002 95 % / 0.93 pu, DT-0003 1.07 pu, DT-0004 0.89 pu, FDR-SS02-01 + DT-0005/6 de-energised, MTR-005
stale, MTR-006 comm_ok=false, MTR-012 never reported). All expectations below are derived from the fixture ARRAYS, never from the service under test.
"""
from __future__ import annotations

import os

os.environ.setdefault("ALERTS_WORKERS", "false")
os.environ.setdefault("INTEG_AUTOSTART", "false")  # never pull live simulator data into a test database
os.environ.setdefault("AGENTS_WORKERS", "false")
os.environ.setdefault("DASHBOARD_INSIGHTS_BG", "false")
os.environ.setdefault("ANALYTICS_AUTOSTART", "false")

import pytest  # noqa: E402

from tests.dashboard.conftest import net  # noqa: E402,F401  (re-exported fixture)

@pytest.fixture(autouse=True)
def _reset(client):
    """Fresh conversations/artifacts per test (KB seed documents are kept) and a fresh rate-limit window."""
    from sqlalchemy import text

    from app.core.db import get_engine
    from app.modules.copilot import service as svc

    def wipe():
        with get_engine().begin() as c:
            c.execute(text("DELETE FROM kb_documents WHERE scope = 'chat'"))
            c.execute(text("TRUNCATE chat_messages, chat_sessions, copilot_feedback, copilot_tool_calls, copilot_artifacts RESTART IDENTITY CASCADE"))

    wipe()
    svc.reset_rate()
    yield
    svc.reset_rate()
    wipe()


@pytest.fixture()
def fake_agents(monkeypatch):
    from app.modules.agents import service as AG
    from tests.copilot.stubs import FakeAgents

    f = FakeAgents()
    monkeypatch.setattr(AG, "start_run", f.start_run)
    monkeypatch.setattr(AG, "get_run", f.get_run)
    import time as _t
    import types

    # do not wait between polls — patch only the Copilot module's reference to `time`, not the global time.sleep
    monkeypatch.setattr("app.modules.copilot.t_ops.time", types.SimpleNamespace(monotonic=_t.monotonic, sleep=lambda s: None, perf_counter=_t.perf_counter))
    return f


@pytest.fixture()
def stub_llm():
    """Install a scripted LLM provider: stub_llm([...script...]) -> StubLLM; automatically removed afterwards."""
    from app.modules.ai.llm import set_provider_override
    from tests.copilot.stubs import StubLLM

    def install(script):
        p = StubLLM(script)
        set_provider_override(p)
        return p

    yield install
    set_provider_override(None)


@pytest.fixture()
def ask(client, auth):
    """ask('text', user='operator', session_id=None) -> JSON message payload (non-streaming)."""

    def _ask(message: str, user: str = "operator", session_id: str | None = None, expect: int = 200, **extra):
        r = client.post("/api/v1/copilot/chat", json={"message": message, "session_id": session_id, **extra}, headers=auth[user])
        assert r.status_code == expect, r.text
        return r.json()

    return _ask
