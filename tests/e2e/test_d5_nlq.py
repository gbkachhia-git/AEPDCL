"""DEMO 5 — natural-language database query: 3-step conversation with context, SQL, charts — verified against independent results."""
from __future__ import annotations

import json

import pytest

from conftest import Api

pytestmark = pytest.mark.demo


@pytest.fixture(scope="module")
def truth(operator: Api):
    """Independent ground truth from the telemetry API (not from the NLQ engine)."""
    feeders = {a["asset_id"]: a for a in operator.j("/assets?type=feeder&page_size=200")["items"]}
    tel = {i["asset_id"]: i["values"]["loading_pct"] for i in operator.j("/telemetry/latest?asset_type=feeder&limit=100")["items"]}
    return {"feeders": feeders, "loading": tel}


def _rows(d: dict) -> list[dict]:
    cols = [c["name"] for c in d["columns"]]
    return [dict(zip(cols, r)) for r in d["rows"]]


def test_d5_three_step_chain_keeps_context(analyst: Api, truth):
    q1 = analyst.pj("/nlq/ask", {"question": "Show the top 10 overloaded feeders and generate a bar chart"})
    assert q1["status"] == "ok" and q1["row_count"] == 10
    assert q1["chart"]["type"] == "bar" and q1["chart"]["option"], "a bar chart spec must be returned"
    assert q1["sql"].lstrip().upper().startswith(("SELECT", "WITH")) and q1["exec_ms"] >= 0
    r1 = _rows(q1)
    top_true = sorted(truth["loading"], key=truth["loading"].get, reverse=True)[:10]
    got = [r["asset_id"] for r in r1]
    assert len(set(got) & set(top_true)) >= 8, (got, top_true)   # live data may reorder neighbours within seconds
    assert [r["loading_pct"] for r in r1] == sorted((r["loading_pct"] for r in r1), reverse=True)
    for r in r1:
        assert abs(r["loading_pct"] - truth["loading"][r["asset_id"]]) < 5.0

    sid = q1["session_id"]
    q2 = analyst.pj("/nlq/ask", {"question": "Filter only Zone 1.", "session_id": sid})
    assert q2["status"] == "ok" and q2["row_count"] >= 1
    assert q2.get("refined_from") or q2.get("changes"), "follow-up must refine the previous query, not start a new one"
    r2 = _rows(q2)
    zone1 = {k for k, a in truth["feeders"].items() if str(a.get("org_unit", "")).startswith("Z1-")}
    assert {r["asset_id"] for r in r2} <= zone1, "every row must be a Zone 1 feeder"
    assert all(r["zone"] == "Pune Zone" for r in r2), "Zone 1 is Pune Zone in the MSEDCL-style hierarchy"
    assert any("Zone 1 = Pune Zone" in str(c) for c in q2["changes"]), q2["changes"]

    q3 = analyst.pj("/nlq/ask", {"question": "Compare their loading with yesterday.", "session_id": sid})
    assert q3["status"] == "ok" and q3["row_count"] >= 1
    names = {c["name"] for c in q3["columns"]}
    assert {"loading_pct_now", "loading_pct_yesterday", "change"} <= names, names
    r3 = _rows(q3)
    assert {r["asset_id"] for r in r3} <= {r["asset_id"] for r in r2} | zone1
    assert any(r["loading_pct_yesterday"] is not None for r in r3), "yesterday values must come from the 14-day history"
    for r in r3:
        if r["loading_pct_yesterday"] is not None:
            assert abs(r["change"] - (r["loading_pct_now"] - r["loading_pct_yesterday"])) < 0.2


def test_d5_chain_by_unit_name_and_region(analyst: Api, truth):
    """Same chain with real unit names instead of the ordinal aliases, then a region filter and an honest not-found."""
    q1 = analyst.pj("/nlq/ask", {"question": "Show the top 10 overloaded feeders and generate a bar chart"})
    sid = q1["session_id"]
    zone2 = {k for k, a in truth["feeders"].items() if str(a.get("org_unit", "")).startswith("Z2-")}
    q2 = analyst.pj("/nlq/ask", {"question": "Filter only Baramati Zone", "session_id": sid})
    assert q2["status"] == "ok" and q2["row_count"] >= 1 and {r["asset_id"] for r in _rows(q2)} <= zone2
    assert all(r["zone"] == "Baramati Zone" for r in _rows(q2))
    q3 = analyst.pj("/nlq/ask", {"question": "Compare their loading with yesterday.", "session_id": sid})
    assert q3["status"] == "ok" and {"loading_pct_now", "loading_pct_yesterday"} <= {c["name"] for c in q3["columns"]}
    reg = analyst.pj("/nlq/ask", {"question": "How many feeders are in Region 1?"})
    assert reg["status"] == "ok" and reg["rows"][0][0] == 50
    nf = analyst.pj("/nlq/ask", {"question": "How many feeders are in Zone 9?"})
    assert nf["status"] == "clarify" and "zone 9" in nf["explanation"].lower() and "Pune Zone" in nf["explanation"] and not nf.get("rows")


def test_d5_brief_examples_return_results(analyst: Api):
    qs = ["Show all substations where transformer loading exceeds 80%",
          "List feeders having average voltage below 11 kV",
          "Show the top 10 feeders by energy consumption",
          "Compare today's energy consumption with yesterday",
          "Show distribution transformers with more than three outages this month",
          "Find feeders with the highest technical losses",
          "Show all smart meters that have not communicated in the last 24 hours"]
    for q in qs:
        d = analyst.pj("/nlq/ask", {"question": q})
        assert d["status"] in ("ok", "empty"), (q, d["status"], d.get("message"))
        assert d["sql"], q


def test_d5_dangerous_sql_is_blocked_and_audited(analyst: Api, sysadmin: Api):
    for bad in ("DROP TABLE assets", "DELETE FROM assets", "SELECT 1; DROP TABLE assets", "UPDATE users SET is_active=false",
                "SELECT pg_sleep(30)", "SELECT * FROM users"):
        r = analyst.post("/nlq/sql", {"sql": bad})
        body = r.json()
        assert r.status_code in (200, 400, 403, 422) and (body.get("status") in ("blocked", "error") or r.status_code >= 400), (bad, r.status_code, str(body)[:200])
    assert analyst.j("/assets/summary")["total"] > 2000, "the data must be untouched"
    audit = sysadmin.j("/admin/audit?action=nlq.sql_blocked&page_size=5")
    assert audit["total"] >= 1


def test_d5_explicit_date_outside_the_data_range_is_not_silently_replaced(analyst: Api):
    """Regression: '3 March 1999' used to be answered as 'today so far'. It must say the data does not cover that date."""
    d = analyst.pj("/nlq/ask", {"question": "Show the average feeder loading on 3 March 1999"})
    assert d["status"] == "empty", (d["status"], d.get("explanation"))
    txt = (d.get("explanation") or "") + " ".join(d.get("notes") or [])
    assert "1999-03-03" in txt and "covers" in txt, txt
    assert "today so far" not in json.dumps(d).lower()
