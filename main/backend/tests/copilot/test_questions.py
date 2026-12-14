"""The 12 BRIEF example questions (+ named-asset status) — each answer checked against the fixture's independently known truth."""
from __future__ import annotations

from datetime import timedelta

import pandas as pd
import pytest

from tests.copilot.helpers import card, expected_above, table_ids, truth, zone_of


def test_q1_status_overloads_and_voltage(ask, net):
    m = ask("What is the current status of the grid?")
    assert m["intent"] == "grid_status" and m["status"] == "ok" and m["mode"] == "deterministic"
    k = card(m, "kpis")
    vals = {i["key"]: i["value"] for i in k["items"]}
    # demand = Σ of the two substations' latest P (kW → MW)
    demand = (net.S["SS01"].iloc[-1].p + net.S["SS02"].iloc[-1].p) / 1000.0
    assert vals["active_power_mw"] == pytest.approx(demand, abs=0.02)
    assert vals["overloaded_transformers"] == len(expected_above(net, 100.0))
    pv = m["provenance"]
    assert pv["sources"] and pv["as_of"] and pv["data_class"] == "measured" and pv["tools"][0]["tool"] == "grid.status"


def test_q2_q9_transformer_loading(ask, net):
    # Q2 — all overloaded (>100 %): DT-0001 (112) and PTR-SS01-1 (101.5)
    m = ask("Show me all overloaded transformers")
    assert m["intent"] == "transformer_loading"
    exp = expected_above(net, 100.0)
    assert exp[:2] == ["DT-0001", "PTR-SS01-1"]
    assert table_ids(m, "asset_id") == exp
    top = card(m, "table")["rows"][0]
    assert top["loading_pct"] == pytest.approx(112.0, abs=0.05) and top["rated_kva"] == 500
    assert card(m, "chart") is not None
    # Q9 — above 90 % additionally includes DT-0002 (95 %) and anything else the arrays put above 90 (computed independently)
    m9 = ask("Identify transformers operating above 90% capacity")
    exp90 = expected_above(net, 90.0)
    assert "DT-0002" in exp90 and "DT-0003" not in exp90
    assert table_ids(m9, "asset_id") == exp90
    assert "90" in m9["answer"]
    # de-energised transformers are never listed as loaded
    assert not {"DT-0005", "DT-0006"} & set(table_ids(m9, "asset_id"))


def test_q3_voltage_violations_grouped_by_feeder(ask, net):
    m = ask("Which feeders have voltage violations?")
    assert m["intent"] == "voltage_violations"
    rows = {r["feeder"]: r for r in card(m, "table")["rows"]}
    # engineered: DT-0002 0.93 + MTR-001 0.94 on FDR-SS01-01; DT-0003 1.07 + DT-0004 0.89 on FDR-SS01-02 (MTR-005 is stale → ignored; FDR-SS02-01 is de-energised → ignored)
    assert set(rows) == {"FDR-SS01-01", "FDR-SS01-02"}
    assert rows["FDR-SS01-01"]["worst_v_pu"] == pytest.approx(0.93, abs=1e-3) and rows["FDR-SS01-01"]["worst_asset"] == "DT-0002"
    assert rows["FDR-SS01-02"]["worst_v_pu"] == pytest.approx(0.89, abs=1e-3) and rows["FDR-SS01-02"]["level"] == "critical"
    assert rows["FDR-SS01-01"]["violations"] == 2 and rows["FDR-SS01-02"]["violations"] == 2


def test_q12_communication_failures_by_substation(ask, net):
    m = ask("Which substations are experiencing communication failures?")
    assert m["intent"] == "communication"
    rows = {r["substation"]: r for r in card(m, "table")["rows"]}
    # MTR-005 (stale) + MTR-006 (comm_ok=false) → DT-0003 → SS01 ; MTR-012 never reported → DT-0006 → SS02
    assert rows["SS01"]["assets"] == 2 and rows["SS02"]["assets"] == 1 and rows["SS02"]["never"] == 1
    assert set(rows) == {"SS01", "SS02"}


def test_q11_solar_generation(ask, net):
    m = ask("What is the current solar generation?")
    assert m["intent"] == "solar"
    exp = float(net.S["SOL-01"].iloc[-1].p + net.S["SOL-02"].iloc[-1].p)
    assert m["tool_calls"][0]["tool"] == "grid.solar"
    tbl = {r["asset_id"]: r for r in card(m, "table")["rows"]}
    assert set(tbl) == {"SOL-01", "SOL-02"}
    total = sum(r["output_kw"] or 0 for r in tbl.values())
    assert total == pytest.approx(exp, abs=0.2)


def test_q6_peak_demand_matches_array_maximum(ask, net):
    m = ask("What was the peak demand in the last 24 hours?")
    assert m["intent"] == "peak_demand"
    end = net.ts[-1]
    win = [i for i, t in enumerate(net.ts) if t >= end - timedelta(hours=24) and t <= end]
    exp = max(float(net.S["SS01"].p.iloc[i] + net.S["SS02"].p.iloc[i]) for i in win) / 1000.0
    kp = [i for i in card(m, "kpis")["items"] if i["label"] == "Peak demand"][0]
    assert kp["value"] == pytest.approx(exp, rel=0.04)
    assert card(m, "chart") is not None
    # "today" form also answers (window since 00:00 IST); may be partial/empty right after midnight — it must never invent a value
    t = ask("Show today's peak demand")
    assert t["intent"] == "peak_demand" and t["status"] in ("ok", "empty")


def test_q8_compare_today_vs_yesterday(ask, net):
    m = ask("Compare power consumption between yesterday and today")
    assert m["intent"] == "compare_energy"
    assert m["status"] in ("ok", "empty")  # the fixture has ~32 h of history: "empty" is the honest answer if the windows are not both covered
    if m["status"] == "ok":
        d = m["tool_calls"][0]
        assert "MWh" in m["answer"] and len([c for c in m["cards"] if c["type"] == "chart"]) == 2
    else:
        assert "could not compare" in m["answer"].lower() or "missing" in m["answer"].lower()


def test_q4_losses_without_register_coverage_is_reported_honestly(ask, net):
    """The dashboard fixture lacks the register coverage loss analytics needs: the Copilot must say so, not invent a ranking.
    (The numbers themselves are verified by hand calculation in test_losses_tool.py on the ANALYTICS mini network.)"""
    for q in ("Which feeders have the highest power losses?", "Identify substations with abnormal power losses"):
        m = ask(q)
        assert m["intent"] == "losses" and m["status"] == "empty"
        assert "cannot rank losses yet" in m["answer"].lower() or "could be computed" in m["answer"].lower() or "no feeder-level" in m["answer"].lower() or "no substation-level" in m["answer"].lower()
        assert card(m, "table") is None


def test_q5_feeder_loading(ask, net):
    m = ask("What is the loading of the 11 kV feeders?")
    assert m["intent"] == "feeder_loading"
    rows = {r["asset_id"]: r for r in card(m, "table")["rows"]}
    # FDR-SS02-01 is de-energised (loading 0) → reported with 0 %; the other two come from the arrays
    for fid in ("FDR-SS01-01", "FDR-SS01-02"):
        exp = float(net.S[fid].iloc[-1].loading)
        assert rows[fid]["loading_pct"] == pytest.approx(exp, abs=0.1)


def test_q7_outage_ranking_from_the_register(ask, net, db):
    from datetime import datetime, timezone

    from app.modules.outages import service as osvc

    now = datetime.now(timezone.utc)
    # three outages with distinct roots: two on FDR-SS01-01 (DT-0001 120 min, DT-0002 60 min), one on FDR-SS01-02 (DT-0003 30 min)
    for i, (root, minutes) in enumerate((("DT-0001", 120), ("DT-0002", 60), ("DT-0003", 30))):
        o, _ = osvc.create_outage(db, root_asset_id=root, started_at=now - timedelta(days=2 + i), fault_type="supply_loss", publish=False)
        osvc.finalize(db, o, o.started_at + timedelta(minutes=minutes), "manual", publish=False)
    db.commit()
    m = ask("Which feeders experienced the maximum outages?")
    assert m["intent"] == "outage_ranking" and m["status"] == "ok"
    rows = card(m, "table")["rows"]
    assert rows[0]["feeder"] == "FDR-SS01-01" and rows[0]["faults"] == 2 and rows[0]["total_min"] == pytest.approx(180.0, abs=1.0)
    assert rows[1]["feeder"] == "FDR-SS01-02" and rows[1]["faults"] == 1


def test_q7_empty_register_is_reported_honestly(ask, net):
    m = ask("Which feeders experienced the maximum outages?")
    assert m["status"] == "empty" and "no outage" in m["answer"].lower() and m["provenance"]["tools"][0]["status"] == "empty"


def test_q10_critical_events_report_files_parse(client, auth, ask, net):
    import io

    import openpyxl
    from pypdf import PdfReader

    m = ask("Generate a report for all critical grid events")
    assert m["intent"] == "report_critical_events" and m["status"] == "ok"
    rc = card(m, "report")
    assert {f["format"] for f in rc["files"]} == {"pdf", "xlsx", "csv"}
    got = {}
    for f in rc["files"]:
        r = client.get("/api/v1" + f["url"], headers=auth["operator"])
        assert r.status_code == 200 and len(r.content) == f["size"], f["format"]
        import hashlib

        assert hashlib.sha256(r.content).hexdigest() == f["sha256"] == r.headers["x-checksum-sha256"]
        got[f["format"]] = r.content
    text = " ".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(got["pdf"])).pages)
    assert "Critical Grid Events Report" in text and "Method and provenance" in text
    wb = openpyxl.load_workbook(io.BytesIO(got["xlsx"]))
    assert any("Summary" in ws.title or "Critical" in ws.title for ws in wb.worksheets) and len(wb.worksheets) >= 2
    assert b"DT-0001" in got["csv"] or b"Overloaded" in got["csv"] or len(got["csv"]) > 50
    # another user cannot download it
    other = client.get("/api/v1" + rc["files"][0]["url"], headers=auth["viewer"])
    assert other.status_code == 404


def test_named_asset_status(ask, net):
    m = ask("What is the loading of DT-0001?")
    assert m["intent"] == "asset_status" and m["status"] == "ok"
    assert "112.0" in m["answer"] and "DT-0001" in m["answer"]
    k = {i["label"]: i for i in card(m, "kpis")["items"]}
    assert k["Loading"]["value"] == pytest.approx(112.0, abs=0.05) and k["Loading"]["status"] == "critical"
    d = ask("Show the status of DT-0005")
    assert "de-energised" in d["answer"].lower()
    u = ask("What is the loading of DT-9999?")
    assert u["status"] == "empty" and "could not find" in u["answer"].lower()  # never invents an unknown asset


def test_daily_operations_report_request_generates_the_grid_performance_report(client, auth, ask, net):
    """UI audit B: "Generate the daily operations report" used to be answered with 'Which report?'."""
    m = ask("Generate the daily operations report")
    assert m["intent"] == "report_generate" and m["status"] == "ok", m["answer"]
    rc = card(m, "report")
    assert "Grid Performance" in rc["title"] and [f["format"] for f in rc["files"]] == ["pdf"] and set(rc["other_formats"]) == {"xlsx", "csv"}
    assert "24h" in m["answer"] or "24 h" in m["answer"]
    for f in rc["files"]:
        r = client.get("/api/v1" + f["url"], headers=auth["operator"])
        assert r.status_code == 200 and r.content[:4] == b"%PDF"
    # the same request in another format
    x = ask("Generate the daily operations report as Excel")
    xc = card(x, "report")
    assert [f["format"] for f in xc["files"]] == ["xlsx"]
    r = client.get("/api/v1" + xc["files"][0]["url"], headers=auth["operator"])
    assert r.status_code == 200 and r.content[:2] == b"PK"


def test_misspelt_question_is_routed_like_the_correct_one(ask, net):
    a = ask("Identify transformrs operating above 90% capcity")
    b = ask("Identify transformers operating above 90% capacity")
    assert a["intent"] == b["intent"] == "transformer_loading"
    assert table_ids(a, "asset_id") == table_ids(b, "asset_id")


def test_off_topic_question_is_not_answered_from_a_loosely_related_kb_passage(ask, net):
    m = ask("What is the weather today?")
    assert m["status"] in ("empty", "clarify") and not [c for c in m["cards"] if c["type"] == "citations"]
