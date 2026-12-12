"""LLM provider layer + the LLM-backed Text-to-SQL path (against an in-process OpenAI-compatible test double)."""
from __future__ import annotations

import json

import httpx
import pytest
from sqlalchemy import text

from app.core.db import get_engine
from app.modules.ai.llm import (AuditedProvider, ChatMessage, LLMError, LLMUnavailable, NoneProvider, OllamaProvider, OpenAICompatProvider, ToolSpec,
                                get_provider, set_provider_override)
from tests.ai.conftest import ask


def oai_response(content: str, **extra):
    return {"id": "x", "model": "stub-model", "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": content, **extra}}],
            "usage": {"prompt_tokens": 11, "completion_tokens": 7}}


def provider_with(handler, **kw) -> OpenAICompatProvider:
    return OpenAICompatProvider("http://llm.test/v1", "stub-model", "sk-SECRET-123", transport=httpx.MockTransport(handler), **kw)


@pytest.fixture(autouse=True)
def _reset_provider():
    yield
    set_provider_override(None)


# ------------------------------------------------------------------------------------------------ provider unit tests
def test_none_provider_is_unavailable_but_harmless():
    p = NoneProvider()
    assert p.available is False and p.describe()["mode"] == "deterministic"
    with pytest.raises(LLMUnavailable):
        p.chat([ChatMessage("user", "hi")])
    assert p.embed(["x"]) is None and p.test_connection()["ok"] is False


def test_openai_compatible_chat_json_mode_and_headers():
    seen = {}

    def handler(req: httpx.Request):
        seen["auth"] = req.headers.get("authorization")
        seen["body"] = json.loads(req.content)
        seen["url"] = str(req.url)
        return httpx.Response(200, json=oai_response('{"ok": true}'))

    r = provider_with(handler).chat([ChatMessage("system", "s"), ChatMessage("user", "u")], json_mode=True, temperature=0, max_tokens=50)
    assert r.text == '{"ok": true}' and r.model == "stub-model" and r.tokens_in == 11 and r.tokens_out == 7
    assert seen["url"] == "http://llm.test/v1/chat/completions" and seen["auth"] == "Bearer sk-SECRET-123"
    assert seen["body"]["response_format"] == {"type": "json_object"} and seen["body"]["temperature"] == 0 and seen["body"]["max_tokens"] == 50


def test_tool_calling_roundtrip_parsing():
    def handler(req: httpx.Request):
        body = json.loads(req.content)
        assert body["tools"][0]["function"]["name"] == "get_status" and body["tool_choice"] == "auto"
        return httpx.Response(200, json=oai_response("", tool_calls=[{"id": "c1", "type": "function", "function": {"name": "get_status", "arguments": '{"asset_id": "DT-1"}'}}]))

    res = provider_with(handler).chat([ChatMessage("user", "status of DT-1?")], tools=[ToolSpec("get_status", "asset status", {"type": "object", "properties": {"asset_id": {"type": "string"}}})])
    assert res.tool_calls and res.tool_calls[0].name == "get_status" and res.tool_calls[0].arguments == {"asset_id": "DT-1"}


def test_retries_on_503_then_succeeds_and_errors_surface_cleanly():
    n = {"i": 0}

    def flaky(req):
        n["i"] += 1
        return httpx.Response(503) if n["i"] < 3 else httpx.Response(200, json=oai_response("done"))

    assert provider_with(flaky, retries=3).complete("x") == "done" and n["i"] == 3
    with pytest.raises(LLMError, match="HTTP 401"):
        provider_with(lambda r: httpx.Response(401, text="bad key"), retries=0).complete("x")
    with pytest.raises(LLMError, match="unreachable"):
        provider_with(lambda r: (_ for _ in ()).throw(httpx.ConnectTimeout("t")), retries=0).complete("x")
    with pytest.raises(LLMError, match="shape"):
        provider_with(lambda r: httpx.Response(200, json={"nope": 1})).complete("x")


def test_ollama_and_embeddings():
    def handler(req: httpx.Request):
        if req.url.path == "/api/chat":
            return httpx.Response(200, json={"model": "llama", "message": {"content": "hi"}, "prompt_eval_count": 5, "eval_count": 2})
        if req.url.path == "/api/embed":
            return httpx.Response(200, json={"embeddings": [[0.1, 0.2], [0.3, 0.4]]})
        return httpx.Response(404)

    o = OllamaProvider("http://ollama.test", "llama", transport=httpx.MockTransport(handler))
    assert o.complete("hello") == "hi" and o.embed(["a", "b"]) == [[0.1, 0.2], [0.3, 0.4]]
    p = provider_with(lambda r: httpx.Response(200, json={"data": [{"index": 1, "embedding": [2.0]}, {"index": 0, "embedding": [1.0]}]}))
    assert p.embed(["a", "b"]) == [[1.0], [2.0]]
    assert provider_with(lambda r: httpx.Response(404), retries=0).embed(["a"]) is None  # no endpoint → BM25 only


def test_connection_test_never_raises():
    ok = provider_with(lambda r: httpx.Response(200, json=oai_response("pong"))).test_connection()
    assert ok["ok"] is True and ok["reply"] == "pong"
    bad = provider_with(lambda r: httpx.Response(500), retries=0).test_connection()
    assert bad["ok"] is False and "detail" in bad


def test_audit_records_hash_not_prompt_or_key(client):
    p = AuditedProvider(provider_with(lambda r: httpx.Response(200, json=oai_response("fine"))))
    p.chat([ChatMessage("user", "very secret prompt text 4711")], purpose="unit_test")
    with get_engine().connect() as c:
        row = c.execute(text("SELECT provider, model, purpose, prompt_hash, status, tokens_in FROM llm_calls WHERE purpose = 'unit_test' ORDER BY id DESC LIMIT 1")).one()
        dump = str(c.execute(text("SELECT * FROM llm_calls")).fetchall())
    assert row.provider == "openai_compatible" and len(row.prompt_hash) == 64 and row.status == "ok" and row.tokens_in == 11
    assert "4711" not in dump and "sk-SECRET" not in dump


def test_settings_drive_provider_and_missing_key_never_breaks(client, auth):
    h = auth["sysadmin"]
    assert get_provider().available is False  # default: none
    r = client.put("/api/v1/settings", json={"values": {"ai.provider": "openai_compatible", "ai.base_url": "http://llm.test/v1", "ai.model": "m1", "ai.api_key": "sk-abc"}}, headers=h)
    assert r.status_code == 200, r.text
    try:
        p = get_provider()
        assert p.available and p.name == "openai_compatible" and p.model == "m1"
        st = client.get("/api/v1/ai/status", headers=auth["operator"]).json()
        assert st["mode"] == "llm" and st["mode_label"] == "LLM: m1"
        # the API key is masked everywhere it can be read back
        assert "sk-abc" not in json.dumps(client.get("/api/v1/settings?category=ai", headers=auth["operator"]).json())
        # incomplete configuration → silently deterministic (never an error)
        client.put("/api/v1/settings", json={"values": {"ai.model": ""}}, headers=h)
        assert get_provider().available is False
    finally:
        client.put("/api/v1/settings", json={"values": {"ai.provider": "none", "ai.base_url": "", "ai.model": "", "ai.api_key": ""}}, headers=h)
    assert get_provider().available is False
    t = client.post("/api/v1/ai/llm/test", headers=h).json()
    assert t["ok"] is False and t["provider"] == "none"
    assert client.post("/api/v1/ai/llm/test", headers=auth["operator"]).status_code == 403


# ------------------------------------------------------------------------------------------------ LLM-backed NLQ
def stub_llm(sql_sequence, chart="bar", explanation="Stub explanation."):
    calls = {"n": 0, "prompts": []}

    def handler(req: httpx.Request):
        body = json.loads(req.content)
        calls["prompts"].append(body["messages"])
        sql = sql_sequence[min(calls["n"], len(sql_sequence) - 1)]
        calls["n"] += 1
        return httpx.Response(200, json=oai_response(json.dumps({"sql": sql, "chart": chart, "explanation": explanation})))

    return provider_with(handler), calls


def test_llm_path_valid_sql_goes_through_validator_and_executor(client, auth):
    p, calls = stub_llm(["SELECT a.asset_id, a.rated_kva FROM assets a WHERE a.asset_type = 'substation' ORDER BY a.asset_id"])
    set_provider_override(AuditedProvider(p))
    res = ask(client, auth["operator"], "list the substations please")
    assert res["status"] == "ok" and res["mode"] == "llm" and res["mode_label"] == "LLM: stub-model" and res["row_count"] == 6
    assert res["explanation"] == "Stub explanation." and res["chart"]["type"] == "bar"
    sys_prompt = calls["prompts"][0][0]["content"]
    assert "TABLE assets" in sys_prompt and "telemetry_latest" in sys_prompt and "password" not in sys_prompt.lower()  # schema-grounded, no secrets
    assert "users" not in [t for t in sys_prompt.split() if t.startswith("TABLE")]


@pytest.mark.parametrize("bad_sql", [
    "DROP TABLE assets",
    "SELECT * FROM users",
    "SELECT pg_sleep(30)",
    "SELECT 1; DELETE FROM assets",
    "UPDATE assets SET name = 'pwned'",
    "SELECT password_hash FROM assets",
])
def test_malicious_llm_output_is_blocked_and_planner_answers_instead(client, auth, bad_sql):
    p, calls = stub_llm([bad_sql])  # returns the same malicious SQL for the first try AND the repair attempt
    set_provider_override(AuditedProvider(p))
    res = ask(client, auth["operator"], "Show the top 3 feeders by loading")
    assert calls["n"] == 2  # initial + one repair attempt, both rejected
    assert res["mode"] == "llm+fallback" and res["status"] == "ok" and res["row_count"] == 3  # deterministic planner took over
    assert any("LLM path failed" in n for n in res["notes"])
    with get_engine().connect() as c:  # nothing was harmed
        assert c.execute(text("SELECT count(*) FROM assets WHERE name = 'pwned'")).scalar() == 0
        assert c.execute(text("SELECT count(*) FROM assets")).scalar() > 100


def test_llm_repair_attempt_succeeds(client, auth):
    p, calls = stub_llm(["SELECT nonexistent_col FROM assets", "SELECT a.asset_id FROM assets a WHERE a.asset_type = 'substation'"])
    set_provider_override(AuditedProvider(p))
    res = ask(client, auth["operator"], "substations")
    assert res["mode"] == "llm" and res["row_count"] == 6 and calls["n"] == 2
    assert "failed" in json.dumps(calls["prompts"][1][-1]).lower()  # the validator's error was fed back


def test_llm_provider_down_falls_back_to_deterministic(client, auth):
    set_provider_override(AuditedProvider(provider_with(lambda r: httpx.Response(500), retries=0)))
    res = ask(client, auth["operator"], "Show the top 3 feeders by loading")
    assert res["status"] == "ok" and res["mode"] == "llm+fallback" and res["row_count"] == 3


def test_llm_sql_is_org_scoped_too(client, auth, zone1_user):
    p, _ = stub_llm(["SELECT a.asset_id FROM assets a WHERE a.asset_type = 'feeder' ORDER BY a.asset_id"])
    set_provider_override(AuditedProvider(p))
    r = client.post("/api/v1/nlq/ask", json={"question": "all feeders"}, headers=zone1_user).json()
    assert r["mode"] == "llm" and r["row_count"] == 9 and r["scope_applied"] is True
    assert client.post("/api/v1/nlq/ask", json={"question": "all feeders"}, headers=auth["operator"]).json()["row_count"] == 18


def test_llm_followup_receives_previous_query_as_context(client, auth):
    p, calls = stub_llm(["SELECT a.asset_id FROM assets a WHERE a.asset_type = 'feeder' ORDER BY a.asset_id LIMIT 5"])
    set_provider_override(AuditedProvider(p))
    a = ask(client, auth["operator"], "five feeders")
    b = ask(client, auth["operator"], "now only the first three", a["session_id"])
    assert b["refined_from"] == "five feeders"
    last_prompt = json.dumps(calls["prompts"][-1])
    assert "five feeders" in last_prompt and "LIMIT 5" in last_prompt
