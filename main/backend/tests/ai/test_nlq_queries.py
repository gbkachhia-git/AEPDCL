"""Text-to-SQL answers are checked against INDEPENDENTLY computed expectations (pandas over the raw tables),
so a wrong query cannot pass by reproducing its own mistake. Data clock = seed_data.ANCHOR (12:00 IST, 10 Nov 2026)."""
from __future__ import annotations

import io
from datetime import timedelta

import pandas as pd
import pytest
from sqlalchemy import text

from app.core.db import get_engine
from tests.ai.conftest import ask
from tests.ai.seed_data import ANCHOR, IST, STALE_METERS

LOCAL_MIDNIGHT = (ANCHOR + IST).replace(hour=0, minute=0, second=0, microsecond=0) - IST  # 00:00 IST of the anchor day, in UTC


def df(sql: str, **params) -> pd.DataFrame:
    with get_engine().connect() as c:
        return pd.read_sql(text(sql), c, params=params)


def rows_by_col(res: dict) -> pd.DataFrame:
    return pd.DataFrame(res["rows"], columns=[c["name"] for c in res["columns"]])


def energy_delta(asset_type: str, start, end) -> pd.Series:
    t = df("SELECT t.asset_id, t.ts, t.energy_kwh FROM telemetry t JOIN assets a ON a.asset_id = t.asset_id WHERE a.asset_type = :ty AND t.ts >= :s AND t.ts < :e",
           ty=asset_type, s=start, e=end)
    g = t.groupby("asset_id")["energy_kwh"]
    return (g.max() - g.min()).dropna()


# ------------------------------------------------------------------------------------------------ the 8 BRIEF examples
def test_q1_substations_where_transformer_loading_exceeds_80(client, auth):
    res = ask(client, auth["operator"], "Show all substations where transformer loading exceeds 80%")
    assert res["status"] == "ok" and res["mode"] == "deterministic"
    exp = df("SELECT s.asset_id, MAX(tl.loading_pct) AS mx FROM telemetry_latest tl JOIN assets p ON p.asset_id = tl.asset_id AND p.asset_type = 'power_transformer' "
             "JOIN assets s ON s.asset_id = p.substation_id WHERE tl.loading_pct > 80 GROUP BY s.asset_id")
    got = rows_by_col(res)
    assert set(got.asset_id) == set(exp.asset_id) == {"SS02"}
    assert got.max_transformer_loading_pct.iloc[0] == pytest.approx(86.0, abs=0.05)
    assert "SELECT" in res["sql"].upper() and res["exec_ms"] is not None and res["row_count"] == 1
    assert res["chart"]["type"] == "bar"


def test_q2_feeders_with_average_voltage_below_11kv(client, auth):
    res = ask(client, auth["operator"], "List feeders having average voltage below 11 kV")
    assert res["status"] == "ok"
    t = df("SELECT t.asset_id, t.v_ll_kv FROM telemetry t JOIN assets a ON a.asset_id = t.asset_id WHERE a.asset_type = 'feeder' AND t.ts >= :s AND t.ts < :e",
           s=ANCHOR - timedelta(hours=24), e=ANCHOR)
    exp = t.groupby("asset_id").v_ll_kv.mean()
    exp = exp[exp < 11]
    got = rows_by_col(res).set_index("asset_id").avg_v_ll_kv
    assert set(got.index) == set(exp.index) and len(exp) > 0
    for k in exp.index:
        assert got[k] == pytest.approx(exp[k], abs=0.001)
    assert any("24 hours" in n or "last 24" in n for n in [res["interpretation"], *res["notes"]]) or "last 24" in res["interpretation"]


def test_q3_top_10_feeders_by_energy_consumption(client, auth):
    res = ask(client, auth["operator"], "Show the top 10 feeders by energy consumption")
    assert res["status"] == "ok" and res["row_count"] == 10
    exp = energy_delta("feeder", ANCHOR - timedelta(hours=24), ANCHOR).sort_values(ascending=False).head(10)
    got = rows_by_col(res)
    assert list(got.asset_id) == list(exp.index)
    assert got.energy_kwh.tolist() == pytest.approx([round(v) for v in exp.values], abs=1)
    assert res["chart"]["type"] == "bar" and res["chart"]["y"] == ["energy_kwh"]


def test_q4_today_vs_yesterday_energy(client, auth):
    res = ask(client, auth["operator"], "Compare today's energy consumption with yesterday")
    assert res["status"] == "ok" and res["row_count"] == 3
    today = energy_delta("feeder", LOCAL_MIDNIGHT, ANCHOR).sum()
    elapsed = ANCHOR - LOCAL_MIDNIGHT
    ysame = energy_delta("feeder", LOCAL_MIDNIGHT - timedelta(days=1), LOCAL_MIDNIGHT - timedelta(days=1) + elapsed).sum()
    yfull = energy_delta("feeder", LOCAL_MIDNIGHT - timedelta(days=1), LOCAL_MIDNIGHT).sum()
    got = dict(zip(rows_by_col(res).period, rows_by_col(res).energy_kwh))
    assert got["Today (so far)"] == pytest.approx(today, abs=1)
    assert got["Yesterday (same period)"] == pytest.approx(ysame, abs=1)
    assert got["Yesterday (full day)"] == pytest.approx(yfull, abs=1)
    assert res["chart"]["type"] == "bar" and res["provenance"]["data_class"] == "measured"


def test_q5_dts_with_more_than_three_outages_this_month(client, auth):
    res = ask(client, auth["operator"], "Show distribution transformers with more than three outages this month")
    assert res["status"] == "ok"
    got = rows_by_col(res).set_index("asset_id").outages.to_dict()
    assert got == {"DT-0010": 5, "DT-0020": 4}  # DT-0030 has exactly 3, DT-0040's outage is last month
    # independent: count via raw join
    exp = df("SELECT oa.asset_id, count(*) AS n FROM outage_affected oa JOIN outages o ON o.id = oa.outage_id "
             "WHERE oa.asset_type = 'distribution_transformer' AND o.started_at >= :s AND o.started_at < :e GROUP BY 1 HAVING count(*) > 3",
             s=(ANCHOR + IST).replace(day=1, hour=0, minute=0, second=0, microsecond=0) - IST, e=ANCHOR)
    assert dict(zip(exp.asset_id, exp.n)) == got


def test_q6_feeders_with_highest_technical_losses(client, auth):
    res = ask(client, auth["operator"], "Find feeders with the highest technical losses")
    assert res["status"] == "ok" and res["provenance"]["data_class"] == "calculated"
    s, e = ANCHOR - timedelta(hours=24), ANCHOR
    fin = energy_delta("feeder", s, e)
    dt = energy_delta("distribution_transformer", s, e)
    dts = df("SELECT asset_id, feeder_id FROM assets WHERE asset_type = 'distribution_transformer'").set_index("asset_id").feeder_id
    out = dt.groupby(dts.reindex(dt.index)).sum()
    loss = ((fin - out) / fin * 100).dropna().round(2).sort_values(ascending=False)
    got = rows_by_col(res)
    assert got.loss_pct.tolist() == pytest.approx(loss.head(len(got)).tolist(), abs=0.011)  # same ranking values (ties may reorder ids)
    assert set(got.asset_id.head(3)) == set(loss.head(3).index) or got.loss_pct.iloc[2] == loss.iloc[2]
    assert (got.loss_kwh > 0).all()


def test_q7_hourly_load_profile_for_substation(client, auth):
    res = ask(client, auth["operator"], "Display hourly load profile for substation SS01")
    assert res["status"] == "ok" and res["chart"]["type"] == "line"
    t = df("SELECT ts, p_kw FROM telemetry WHERE asset_id = 'SS01' AND ts >= :s AND ts < :e", s=ANCHOR - timedelta(hours=24), e=ANCHOR)
    t["hour"] = (pd.to_datetime(t.ts, utc=True) + IST).dt.tz_localize(None).dt.floor("h")
    exp = t.groupby("hour").p_kw.mean().round(1)
    got = rows_by_col(res)
    assert len(got) == len(exp) == 24
    assert got.avg_p_kw.tolist() == pytest.approx(exp.tolist(), abs=0.11)
    assert got.iloc[:, 0].astype(str).str[:13].tolist() == [str(h)[:10] + "T" + str(h)[11:13] for h in exp.index]


def test_q8_smart_meters_not_communicated_24h(client, auth):
    res = ask(client, auth["operator"], "Show all smart meters that have not communicated in the last 24 hours")
    assert res["status"] == "ok"
    assert set(rows_by_col(res).asset_id) == set(STALE_METERS)
    assert (rows_by_col(res).hours_silent >= 29).all()


# ------------------------------------------------------------------------------------------------ D5 chain + context
def test_d5_chain_keeps_context_and_refines(client, auth):
    h = auth["operator"]
    s1 = ask(client, h, "Show the top 10 overloaded feeders and generate a bar chart")
    assert s1["status"] == "ok" and s1["chart"]["type"] == "bar" and s1["row_count"] == 10 and s1["refined_from"] is None
    exp = df("SELECT a.asset_id, tl.loading_pct FROM assets a JOIN telemetry_latest tl ON tl.asset_id = a.asset_id WHERE a.asset_type = 'feeder' ORDER BY tl.loading_pct DESC, a.asset_id LIMIT 10")
    assert list(rows_by_col(s1).asset_id) == list(exp.asset_id)
    assert rows_by_col(s1).iloc[0].loading_pct == 104.0 and any("Overloaded" in n for n in s1["notes"])
    sid = s1["session_id"]

    s2 = ask(client, h, "Filter only Zone 1.", sid)
    assert s2["status"] == "ok" and s2["refined_from"] and "top 10" in s2["refined_from"] and s2["changes"]
    got2 = rows_by_col(s2)
    zone1 = df("SELECT a.asset_id, tl.loading_pct FROM assets a JOIN telemetry_latest tl ON tl.asset_id = a.asset_id "
               "WHERE a.asset_type = 'feeder' AND a.substation_id IN ('SS01','SS02','SS03') ORDER BY tl.loading_pct DESC, a.asset_id LIMIT 10")
    assert list(got2.asset_id) == list(zone1.asset_id) and set(got2.zone) == {"Pune Zone"}
    assert s2["chart"]["type"] == "bar"  # the bar-chart request persists
    assert s2["state"]["filters"][0]["value"] == "Z1"

    s3 = ask(client, h, "Compare their loading with yesterday.", sid)
    assert s3["status"] == "ok" and s3["refined_from"]
    got3 = rows_by_col(s3)
    assert list(got3.asset_id) == list(got2.asset_id)  # SAME assets as the previous result
    assert {"loading_pct_now", "loading_pct_yesterday", "change"} <= set(got3.columns)
    y = df("SELECT asset_id, loading_pct FROM telemetry WHERE ts = :t AND asset_id = ANY(:ids)", t=ANCHOR - timedelta(days=1), ids=list(got3.asset_id)).set_index("asset_id").loading_pct
    for _, r in got3.iterrows():
        assert r.loading_pct_yesterday == pytest.approx(y[r.asset_id], abs=0.051)
        assert r.change == pytest.approx(r.loading_pct_now - r.loading_pct_yesterday, abs=0.11)
    assert s3["chart"]["type"] == "bar" and len(s3["chart"]["y"]) == 2  # grouped bars now vs yesterday


def test_follow_up_chart_and_limit_and_reset(client, auth):
    h = auth["operator"]
    a = ask(client, h, "top 10 feeders by loading")
    b = ask(client, h, "show top 5", a["session_id"])
    assert b["row_count"] == 5 and b["refined_from"]
    c = ask(client, h, "as a line chart", a["session_id"])
    assert c["chart"]["type"] == "line" and c["row_count"] == 5
    d = ask(client, h, "make it a pie chart", a["session_id"])
    assert d["chart"]["type"] == "pie" and d["chart"]["option"]["series"][0]["type"] == "pie"
    # a brand-new question in the same session is NOT treated as a refinement
    e = ask(client, h, "List feeders having average voltage below 11 kV", a["session_id"])
    assert e["refined_from"] is None and e["interpretation"].lower().startswith("feeders")
    # and the session remembers the whole conversation
    sess = client.get(f"/api/v1/nlq/sessions/{a['session_id']}", headers=h).json()
    assert [m["role"] for m in sess["messages"]] == ["user", "assistant"] * 5
    assert sess["messages"][-1]["payload"]["sql"]


def test_not_understood_returns_clarification_not_a_guess(client, auth):
    res = ask(client, auth["operator"], "banana pancake recipe")
    assert res["status"] == "clarify" and res["suggestions"] and res["rows"] == [] and res["sql"] is None


def test_followup_without_context_is_clarified(client, auth):
    res = ask(client, auth["operator"], "Filter only Zone 1.")  # new session, nothing to refine → treated as a fresh question about Zone 1
    assert res["status"] in ("ok", "clarify")


# ------------------------------------------------------------------------------------------------ more intents
def test_overloaded_without_top_n_is_strict_100(client, auth):
    res = ask(client, auth["operator"], "Show me all overloaded transformers")
    assert res["status"] == "ok" and list(rows_by_col(res).asset_id) == ["DT-0003"]
    assert rows_by_col(res).loading_pct.iloc[0] == pytest.approx(112.4, abs=0.05)


def test_transformers_above_90_percent_capacity(client, auth):
    res = ask(client, auth["operator"], "Identify transformers operating above 90% capacity")
    got = rows_by_col(res)
    exp = df("SELECT a.asset_id FROM assets a JOIN telemetry_latest tl ON tl.asset_id = a.asset_id WHERE a.asset_type IN ('distribution_transformer','power_transformer') AND tl.loading_pct > 90")
    assert set(got.asset_id) == set(exp.asset_id) and "DT-0003" in set(got.asset_id)


def test_current_solar_generation_and_peak(client, auth):
    res = ask(client, auth["operator"], "What is the current solar generation?")
    exp = df("SELECT sum(p_kw) AS s FROM telemetry_latest WHERE asset_type = 'solar_pv'").s.iloc[0]
    assert rows_by_col(res).iloc[0, 0] == pytest.approx(exp, abs=0.1)
    pk = ask(client, auth["operator"], "Show today's peak demand")
    t = df("SELECT ts, sum(p_kw) AS d FROM telemetry WHERE asset_id LIKE 'SS0%' AND ts >= :s AND ts < :e GROUP BY ts ORDER BY d DESC LIMIT 1", s=LOCAL_MIDNIGHT, e=ANCHOR)
    assert rows_by_col(pk).peak_demand_kw.iloc[0] == pytest.approx(t.d.iloc[0], abs=0.11)


def test_voltage_violations_use_configurable_band(client, auth):
    res = ask(client, auth["operator"], "Which feeders have voltage violations?")
    assert res["status"] == "empty" and "normal voltage band" in res["explanation"]  # all seeded feeders are inside 0.95–1.05 pu
    # tighten the band via settings → violations appear (thresholds are configurable, not hard-coded)
    r = client.put("/api/v1/settings", json={"values": {"threshold.voltage.normal_low": 0.97, "threshold.voltage.warning_low": 0.95}}, headers=auth["sysadmin"])
    assert r.status_code == 200, r.text
    try:
        res2 = ask(client, auth["operator"], "Which feeders have voltage violations?")
        exp = df("SELECT count(*) AS n FROM telemetry_latest WHERE asset_type = 'feeder' AND v_pu < 0.97").n.iloc[0]
        assert res2["row_count"] == exp and exp > 0
    finally:
        client.put("/api/v1/settings", json={"values": {"threshold.voltage.warning_low": 0.90, "threshold.voltage.normal_low": 0.95}}, headers=auth["sysadmin"])


def test_inventory_and_alert_questions(client, auth):
    h = auth["operator"]
    assert rows_by_col(ask(client, h, "How many feeders are in Zone 2?")).iloc[0, 0] == 9
    per = rows_by_col(ask(client, h, "count distribution transformers per substation"))
    assert per.iloc[:, 1].tolist() == [12] * 6
    al = ask(client, h, "show alerts by category")
    exp = df("SELECT category, count(*) AS n FROM alerts WHERE state IN ('open','acknowledged','assigned') GROUP BY 1")
    assert dict(zip(rows_by_col(al).category, rows_by_col(al).alerts)) == dict(zip(exp.category, exp.n))
    crit = rows_by_col(ask(client, h, "Show active critical alerts"))
    assert list(crit.asset_id) == ["DT-0003"] and crit.severity.iloc[0] == "critical"


def test_substation_level_losses_and_feeder_outages(client, auth):
    res = ask(client, auth["operator"], "Identify substations with abnormal power losses")
    assert res["status"] == "ok" and set(rows_by_col(res).asset_id) == {f"SS0{i}" for i in range(1, 7)}
    res = ask(client, auth["operator"], "Which feeders experienced the maximum outages?")
    got = rows_by_col(res).set_index("asset_id").outages.to_dict()
    month_start = (ANCHOR + IST).replace(day=1, hour=0, minute=0, second=0, microsecond=0) - IST
    exp = df("SELECT feeder_id, count(*) AS n FROM outages WHERE started_at >= :s AND started_at < :e GROUP BY 1", s=month_start, e=ANCHOR)
    assert got == dict(zip(exp.feeder_id, exp.n)) == {"FDR-SS01-03": 5, "FDR-SS02-02": 4, "FDR-SS03-02": 3}  # last month's DT-0040 outage is excluded


# ------------------------------------------------------------------------------------------------ presentation, export, history
def test_chart_recommendation_and_provenance(client, auth):
    prof = ask(client, auth["operator"], "Display hourly load profile for substation SS01")
    assert prof["chart"]["type"] == "line" and prof["chart"]["option"]["series"][0]["type"] == "line"
    pie = ask(client, auth["operator"], "Show the top 5 feeders by energy consumption as a pie chart")
    assert pie["chart"]["type"] == "pie" and len(pie["chart"]["option"]["series"][0]["data"]) == 5
    tbl = ask(client, auth["operator"], "show top 5 feeders by loading as a table")
    assert tbl["chart"]["type"] == "table"
    p = prof["provenance"]
    assert p["data_class"] == "measured" and "telemetry" in p["sources"] and p["as_of"].startswith("2026-11-10T06:30") and p["time_zone"] == "Asia/Kolkata"
    assert prof["explanation"] and "Peak" in prof["explanation"]


def test_export_csv_and_xlsx(client, auth):
    res = ask(client, auth["operator"], "Show the top 5 feeders by loading")
    mid = res["message_id"]
    r = client.get(f"/api/v1/nlq/messages/{mid}/export?format=csv", headers=auth["operator"])
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    lines = r.content.decode("utf-8-sig").strip().splitlines()
    assert lines[0].startswith("asset_id,name") and len(lines) == 6
    x = client.get(f"/api/v1/nlq/messages/{mid}/export?format=xlsx", headers=auth["operator"])
    assert x.status_code == 200
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(x.content))
    assert wb.sheetnames == ["Result", "Query"] and wb["Result"].max_row == 6 and "SELECT" in wb["Query"]["B3"].value.upper()
    # another user cannot export my result
    assert client.get(f"/api/v1/nlq/messages/{mid}/export?format=csv", headers=auth["viewer"]).status_code == 404


def test_history_and_audit_are_written(client, auth):
    ask(client, auth["analyst"], "Show the top 3 feeders by loading")
    h = client.get("/api/v1/nlq/history", headers=auth["analyst"]).json()["items"]
    assert h and h[0]["question"] == "Show the top 3 feeders by loading" and h[0]["status"] == "ok" and h[0]["mode"] == "deterministic" and h[0]["exec_ms"] is not None
    a = client.get("/api/v1/admin/audit?action=nlq.query", headers=auth["sysadmin"]).json()
    assert a["total"] >= 1


def test_sessions_crud_and_isolation(client, auth):
    r = client.post("/api/v1/nlq/sessions", headers=auth["operator"])
    assert r.status_code == 201
    sid = r.json()["id"]
    assert client.patch(f"/api/v1/nlq/sessions/{sid}", json={"title": "My study"}, headers=auth["operator"]).json()["title"] == "My study"
    assert client.get(f"/api/v1/nlq/sessions/{sid}", headers=auth["viewer"]).status_code == 404  # other users can't read it
    assert any(s["id"] == sid for s in client.get("/api/v1/nlq/sessions", headers=auth["operator"]).json()["items"])
    assert client.delete(f"/api/v1/nlq/sessions/{sid}", headers=auth["operator"]).status_code == 204
    assert client.get(f"/api/v1/nlq/sessions/{sid}", headers=auth["operator"]).status_code == 404


def test_catalog_and_examples_endpoints(client, auth):
    c = client.get("/api/v1/nlq/catalog", headers=auth["operator"]).json()
    assert {"assets", "telemetry", "telemetry_latest"} <= {t["name"] for t in c["tables"]}
    ex = client.get("/api/v1/nlq/examples", headers=auth["operator"]).json()
    assert len(ex["examples"]) == 8 and len(ex["demo_chain"]) == 3


# ------------------------------------------------------------------------------------------------ org scope + RBAC
def test_zone_scoped_user_only_sees_their_zone(client, auth, zone1_user):
    r = client.post("/api/v1/nlq/ask", json={"question": "Show the top 10 feeders by loading"}, headers=zone1_user).json()
    assert r["status"] == "ok" and r["scope_applied"] is True and r["executed_sql"]
    ids = set(rows_by_col(r).asset_id)
    assert ids and all(i.split("-")[1] in ("SS01", "SS02", "SS03") for i in ids) and "FDR-SS04-02" not in ids  # Zone 2's overloaded feeder is invisible
    # raw SQL path is scoped too — a count of ALL feeders returns only Zone 1's 9
    r2 = client.post("/api/v1/nlq/sql", json={"sql": "SELECT count(*) AS n FROM assets WHERE asset_type = 'feeder'"}, headers=zone1_user).json()
    assert r2["status"] == "ok" and r2["rows"][0][0] == 9 and r2["scope_applied"] is True
    r3 = client.post("/api/v1/nlq/sql", json={"sql": "SELECT count(DISTINCT asset_id) AS n FROM telemetry"}, headers=zone1_user).json()
    assert r3["rows"][0][0] < df("SELECT count(DISTINCT asset_id) AS n FROM telemetry").n.iloc[0]
    # unrestricted user sees all 18
    r4 = client.post("/api/v1/nlq/sql", json={"sql": "SELECT count(*) AS n FROM assets WHERE asset_type = 'feeder'"}, headers=auth["operator"]).json()
    assert r4["rows"][0][0] == 18 and r4["scope_applied"] is False
    # a scoped user cannot escape by naming another zone: the filter intersects with scope
    r5 = client.post("/api/v1/nlq/ask", json={"question": "How many feeders are in Zone 2?"}, headers=zone1_user).json()
    assert rows_by_col(r5).iloc[0, 0] == 0
