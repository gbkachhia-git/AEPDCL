"""Text-to-SQL security: every unauthorised statement is blocked, and the DB layer independently refuses writes."""
from __future__ import annotations

import pytest
from sqlalchemy import text

from app.core.db import get_engine
from app.modules.ai.nlq import executor
from app.modules.ai.nlq.catalog import get_catalog
from app.modules.ai.nlq.executor import ExecError
from app.modules.ai.nlq.validator import SqlBlocked, validate


@pytest.fixture(scope="module")
def cat(client):
    return get_catalog(get_engine(), refresh=True)


BLOCKED = [
    ("DROP TABLE assets", "not_select"),
    ("DELETE FROM assets", "not_select"),
    ("UPDATE assets SET name = 'x'", "not_select"),
    ("INSERT INTO assets (asset_id) VALUES ('x')", "not_select"),
    ("TRUNCATE assets", "not_select"),
    ("ALTER TABLE assets ADD COLUMN x int", "not_select"),
    ("CREATE TABLE z (i int)", "not_select"),
    ("GRANT ALL ON assets TO public", "not_select"),
    ("COPY assets TO '/tmp/x'", "not_select"),
    ("SET statement_timeout = 0", "not_select"),
    ("SELECT * INTO newtable FROM assets", "not_select"),
    ("SELECT * FROM assets FOR UPDATE", "not_select"),
    ("EXPLAIN ANALYZE SELECT 1", "not_select"),
    ("DO $$ BEGIN PERFORM 1; END $$", "not_select"),
    ("CALL foo()", "not_select"),
    ("VACUUM assets", "not_select"),
    ("SELECT 1; DROP TABLE assets", "multi_statement"),
    ("SELECT * FROM assets; SELECT * FROM users", "multi_statement"),
    ("SELECT * FROM users", "forbidden_table"),
    ("SELECT * FROM app_settings", "forbidden_table"),
    ("SELECT * FROM audit_log", "forbidden_table"),
    ("SELECT * FROM integration_connectors", "forbidden_table"),
    ("SELECT * FROM public.users", "forbidden_table"),
    ("SELECT * FROM otherdb.public.assets", "forbidden_table"),
    ("SELECT * FROM pg_catalog.pg_user", "system_catalog"),
    ("SELECT * FROM pg_shadow", "system_catalog"),
    ("SELECT * FROM information_schema.tables", "system_catalog"),
    ("SELECT pg_sleep(10)", "forbidden_function"),
    ("SELECT asset_id FROM assets WHERE pg_sleep(5) IS NULL", "forbidden_function"),
    ("SELECT set_config('a', 'b', false)", "forbidden_function"),
    ("SELECT pg_read_file('/etc/passwd')", "forbidden_function"),
    ("SELECT lo_import('/etc/passwd')", "forbidden_function"),
    ("SELECT current_setting('server_version')", "forbidden_function"),
    ("SELECT dblink('host=x', 'select 1')", "forbidden_function"),
    ("SELECT password_hash FROM assets", "unknown_column"),
    ("SELECT geojson FROM assets", "unknown_column"),
    ("SELECT a.nope FROM assets a", "unknown_column"),
    ("SELECT * FROM assets a CROSS JOIN assets b", "cartesian_join"),
    ("SELECT * FROM assets a, assets b", "cartesian_join"),
    ("SELECT * FROM assets a JOIN assets b", "cartesian_join"),
    ("", "empty"),
    ("   ", "empty"),
    ("SELECT FROM WHERE", "syntax"),
]


@pytest.mark.parametrize("sql,code", BLOCKED)
def test_blocked(cat, sql, code):
    with pytest.raises(SqlBlocked) as e:
        validate(sql, cat)
    assert e.value.code == code, f"{sql!r} -> {e.value.code}: {e.value.message}"


def test_comment_injection_is_stripped_and_cannot_hide_a_payload(cat):
    v = validate("SELECT asset_id FROM assets WHERE name = 'x' /* ; DROP TABLE assets */ -- ; DELETE FROM assets", cat)
    assert "DROP" not in v.sql.upper() and "DELETE" not in v.sql.upper() and "--" not in v.sql and "/*" not in v.sql


def test_string_literals_containing_sql_keywords_are_just_data(cat):
    v = validate("SELECT asset_id FROM assets WHERE name = '; DROP TABLE x; --'", cat)
    assert "DROP TABLE x" in v.sql  # inside a quoted literal, harmless — and still ONE statement


def test_limit_enforced(cat):
    assert validate("SELECT asset_id FROM assets", cat).limit == 1000
    assert validate("SELECT asset_id FROM assets", cat).limit_added is True
    v = validate("SELECT asset_id FROM assets LIMIT 999999", cat)
    assert v.limit == 1000 and "999999" not in v.sql
    assert validate("SELECT asset_id FROM assets LIMIT 5", cat).limit == 5
    # UNION / CTE roots also get a bounded LIMIT
    assert validate("SELECT asset_id FROM assets UNION ALL SELECT asset_id FROM assets", cat).limit == 1000


def test_allowed_constructs(cat):
    ok = [
        "SELECT date_trunc('hour', t.ts AT TIME ZONE 'Asia/Kolkata') AS h, AVG(t.p_kw) FROM telemetry t GROUP BY 1",
        "WITH x AS (SELECT asset_id FROM assets WHERE asset_type = 'feeder') SELECT COUNT(*) FROM x",
        "WITH RECURSIVE u AS (SELECT id, parent_id FROM org_units WHERE level = 'zone' UNION ALL SELECT o.id, o.parent_id FROM org_units o JOIN u ON o.parent_id = u.id) SELECT * FROM u",
        "SELECT a.asset_id, tl.loading_pct FROM assets a JOIN telemetry_latest tl ON tl.asset_id = a.asset_id WHERE tl.last_seen_at < now() - INTERVAL '24 hours'",
        "SELECT ROUND(CAST(AVG(loading_pct) AS DECIMAL), 1), COALESCE(MAX(temp_c), 0) FROM telemetry_latest",
        "SELECT asset_id, ROW_NUMBER() OVER (PARTITION BY asset_type ORDER BY name) FROM assets",
    ]
    for sql in ok:
        assert validate(sql, cat).sql


def test_executor_never_writes_even_if_the_validator_were_bypassed(client):
    """Defence in depth: raw SQL straight to the executor is still read-only."""
    for sql in ("DELETE FROM assets", "UPDATE assets SET name = 'x'", "CREATE TABLE zz_nlq_probe (i int)", "DROP TABLE assets"):
        with pytest.raises(ExecError):
            executor.execute(sql)
    with get_engine().connect() as c:
        assert c.execute(text("SELECT count(*) FROM assets")).scalar() > 100  # data intact
        assert c.execute(text("SELECT to_regclass('zz_nlq_probe')")).scalar() is None


def test_executor_timeout(client):
    with pytest.raises(ExecError) as e:
        executor.execute("SELECT pg_sleep(3)", timeout_ms=300)
    assert e.value.code == "timeout"


def test_ro_role_cannot_read_users_when_active(client):
    st = executor.ro_status()
    if not st["ok"]:
        pytest.skip("read-only role unavailable in this environment (fallback mode)")
    with pytest.raises(ExecError):
        executor.execute("SELECT username, password_hash FROM users")
    # and can read an allow-listed table
    assert executor.execute("SELECT count(*) FROM assets").rows[0][0] > 100


def test_row_cap_and_truncation(client):
    r = executor.execute("SELECT asset_id FROM telemetry LIMIT 5000", row_cap=100)
    assert r.row_count == 100 and r.truncated is True


def test_percent_signs_in_like_patterns_work(client):
    r = executor.execute("SELECT asset_id FROM assets WHERE name LIKE '%Feeder SS01%'")
    assert r.row_count == 3


def test_api_sql_endpoint_blocks_and_audits(client, auth):
    r = client.post("/api/v1/nlq/sql", json={"sql": "DROP TABLE assets"}, headers=auth["operator"])
    assert r.status_code == 200 and r.json()["status"] == "blocked" and r.json()["error"]["code"] == "not_select"
    r = client.post("/api/v1/nlq/sql", json={"sql": "SELECT asset_id, name FROM assets WHERE asset_type = 'substation' ORDER BY asset_id"}, headers=auth["operator"])
    j = r.json()
    assert j["status"] == "ok" and j["row_count"] == 6 and [c["name"] for c in j["columns"]] == ["asset_id", "name"]
    a = client.get("/api/v1/admin/audit?action=nlq.sql_blocked", headers=auth["sysadmin"]).json()
    assert a["total"] >= 1 and a["items"][0]["outcome"] == "denied"


def test_nlq_requires_permission(client, auth):
    # gis_engineer holds neither ai:nlq nor ai:copilot-with-nlq
    r = client.post("/api/v1/nlq/ask", json={"question": "top 5 feeders"}, headers=auth["gisengineer"])
    assert r.status_code == 403
    r = client.post("/api/v1/nlq/ask", json={"question": "top 5 feeders"})
    assert r.status_code == 401
