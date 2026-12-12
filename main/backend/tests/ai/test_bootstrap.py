"""Startup behaviour: app starts without an LLM, KB seeded, read-only role, catalog allow-list."""
from __future__ import annotations

from app.core.db import get_engine
from app.modules.ai.nlq import executor
from app.modules.ai.nlq.catalog import get_catalog


def test_status_without_llm(client, auth):
    r = client.get("/api/v1/ai/status", headers=auth["operator"])
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["llm"]["provider"] == "none" and j["llm"]["available"] is False
    assert j["mode"] == "deterministic" and j["mode_label"] == "Deterministic engine"
    assert j["knowledge"]["documents"] >= 12 and j["knowledge"]["chunks"] > 40


def test_readonly_role_active_or_graceful(client):
    st = executor.ro_status()
    assert st["checked"] is True  # either the role works or we degrade to READ ONLY transactions — never silently unchecked
    assert "role" in st["detail"] or "READ ONLY" in st["detail"]


def test_catalog_allow_list_excludes_sensitive_tables_and_columns(client):
    cat = get_catalog(get_engine(), refresh=True)
    for forbidden in ("users", "roles", "permissions", "audit_log", "app_settings", "integration_connectors", "llm_calls", "chat_messages", "kb_documents"):
        assert not cat.has(forbidden), forbidden
    for must in ("assets", "telemetry", "telemetry_latest", "org_units", "alerts", "telemetry_hourly"):
        assert cat.has(must), must
    # JSON blobs / geometry are not exposed
    assert not cat.has_col("assets", "geojson") and not cat.has_col("assets", "attrs") and not cat.has_col("telemetry", "extra")
    # outages/outage_affected are optional tables — present once the ALERTS module exists
    assert cat.has("outages") == cat.has("outage_affected")
