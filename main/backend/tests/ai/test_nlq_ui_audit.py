"""Answers an evaluator would ask in the Ask-the-Data UI, checked against independently computed values (UI audit B)."""
from __future__ import annotations

import pandas as pd
import pytest
from sqlalchemy import text

from app.core.db import get_engine
from tests.ai.conftest import ask
from tests.ai.seed_data import ANCHOR


def one(sql: str, **p):
    with get_engine().connect() as c:
        return c.execute(text(sql), p).scalar()


def test_consumers_who_lost_supply_counts_outage_consumers_for_a_period(client, auth):
    res = ask(client, auth["operator"], "How many consumers lost supply in the last 30 days?")
    assert res["status"] == "ok" and res["mode"] == "deterministic"
    # distinct consumers: a transformer that tripped in several outages in the window is counted once (DT-0010 has five seeded outages)
    exp = one("SELECT COALESCE(SUM(c), 0) FROM (SELECT DISTINCT ON (oa.asset_id) oa.consumers AS c FROM outages o JOIN outage_affected oa ON oa.outage_id = o.id "
              "WHERE o.started_at >= :s AND o.started_at < :e ORDER BY oa.asset_id, o.started_at) q",
              s=ANCHOR - pd.Timedelta(days=30), e=ANCHOR)
    naive = one("SELECT COALESCE(SUM(oa.consumers), 0) FROM outages o JOIN outage_affected oa ON oa.outage_id = o.id WHERE o.started_at >= :s AND o.started_at < :e",
                s=ANCHOR - pd.Timedelta(days=30), e=ANCHOR)
    assert naive > exp > 0
    got = sum(r[[c["name"] for c in res["columns"]].index("consumers")] for r in res["rows"])
    assert got == exp and exp > 0
    assert f"{exp:,} consumers" in res["explanation"] and "outage_affected" in res["sql"]


def test_nobody_without_supply_right_now_is_stated_plainly(client, auth):
    res = ask(client, auth["operator"], "How many consumers lost supply?")  # all seeded outages are restored
    assert res["status"] == "empty" and "0 consumers" in res["explanation"] and "no outage is currently active" in res["explanation"]


def test_the_singular_lowest_voltage_question_returns_one_transformer_and_names_it_the_lowest(client, auth):
    res = ask(client, auth["operator"], "Show the transformer with the lowest voltage")
    assert res["status"] == "ok" and res["row_count"] == 1
    exp = one("SELECT asset_id FROM telemetry_latest tl JOIN assets a USING (asset_id) WHERE a.asset_type IN ('distribution_transformer','power_transformer') "
              "AND tl.v_pu IS NOT NULL AND a.deleted_at IS NULL ORDER BY tl.v_pu ASC, asset_id LIMIT 1")
    assert res["rows"][0][0] == exp
    assert res["interpretation"].startswith("Lowest transformer by"), res["interpretation"]  # singular, not "Lowest 1 transformers"
    assert res["explanation"].split(". ", 1)[1].startswith("1 row. Lowest:")


def test_ascending_leaderboards_are_not_mislabelled(client, auth):
    res = ask(client, auth["operator"], "Show the bottom 5 feeders by loading")
    assert res["status"] == "ok" and res["row_count"] == 5
    assert "Lowest:" in res["explanation"] and "Highest shown:" in res["explanation"] and "Highest:" not in res["explanation"].replace("Highest shown:", "")


def test_empty_threshold_answer_reports_the_closest_real_value(client, auth):
    res = ask(client, auth["operator"], "Show feeders with loading above 500%")
    assert res["status"] == "empty"
    mx = one("SELECT MAX(loading_pct) FROM telemetry_latest tl JOIN assets a USING (asset_id) WHERE a.asset_type = 'feeder' AND a.deleted_at IS NULL")
    assert "Nothing is above 500" in res["explanation"] and f"{float(round(mx, 1)):g}" in res["explanation"], res["explanation"]


def test_plain_counts_read_as_a_sentence(client, auth):
    res = ask(client, auth["operator"], "How many feeders are there?")
    n = one("SELECT COUNT(*) FROM assets WHERE asset_type = 'feeder' AND deleted_at IS NULL")
    assert res["status"] == "ok" and f"There are {n} feeders" in res["explanation"], res["explanation"]


def test_outage_questions_work_for_a_zone_scoped_user(client, auth, zone1_user):
    """Regression: the injected scope predicate for `outages` used a non-existent asset_id column and failed for every scoped user."""
    r = ask(client, zone1_user, "Show outages in the last 30 days")
    assert r["status"] in ("ok", "empty"), r.get("error")
    r = ask(client, zone1_user, "How many consumers lost supply in the last 30 days?")
    assert r["status"] in ("ok", "empty"), r.get("error")
    assert r["scope_applied"] is True


def test_a_new_topic_in_the_same_conversation_does_not_inherit_the_old_limit(client, auth):
    a = ask(client, auth["operator"], "Show the top 3 feeders by loading")
    b = ask(client, auth["operator"], "Show energy consumption of Zone 1 for the last 7 days", session_id=a["session_id"])
    assert b["status"] == "ok" and b["row_count"] > 3 and not b.get("refined_from")


def test_write_requests_in_plain_english_are_refused_audited_and_change_nothing(client, auth):
    before = one("SELECT COUNT(*) FROM alerts")
    for q in ("DROP TABLE assets", "Delete all alerts", "Please delete every outage record", "Show feeders; DROP TABLE assets", "update users set is_active = false"):
        res = ask(client, auth["operator"], q)
        assert res["status"] == "blocked" and res["error"]["code"] == "read_only" and "read-only" in res["explanation"], (q, res["status"])
        assert not res["rows"]
    assert one("SELECT COUNT(*) FROM alerts") == before and one("SELECT COUNT(*) FROM assets") > 0
    assert one("SELECT COUNT(*) FROM audit_log WHERE action = 'nlq.sql_blocked' AND detail->>'code' = 'read_only'") >= 5
    assert ask(client, auth["operator"], "Remove all filters")["status"] != "blocked"      # ordinary refinements are not mistaken for writes


def test_misspelt_words_are_corrected_and_the_correction_is_shown(client, auth):
    res = ask(client, auth["operator"], "Show the top 5 feders by lodaing")
    assert res["status"] == "ok" and res["row_count"] == 5
    assert any(n.startswith("Spelling:") and "'feders' read as 'feeders'" in n for n in res["notes"]), res["notes"]
    clean = ask(client, auth["operator"], "Show the top 5 feeders by loading")
    assert [r[0] for r in res["rows"]] == [r[0] for r in clean["rows"]]
    assert not any(n.startswith("Spelling:") for n in clean["notes"])


def test_an_unknown_zone_is_reported_not_invented(client, auth):
    res = ask(client, auth["operator"], "Show feeders in Atlantis Zone")
    assert res["status"] == "clarify" and "atlantis" in res["explanation"].lower() and not res["rows"]


def test_nested_active_outages_do_not_double_count_consumers(client, auth, dataset):
    """A feeder outage and the DT outages nested inside it list the same transformers; the total must be the distinct consumers."""
    from datetime import timedelta

    from app.core.db import SessionLocal
    from app.modules.outages.models import Outage, OutageAffected

    db = SessionLocal()
    ids: list[int] = []
    try:
        t0 = ANCHOR - timedelta(hours=1)
        for k, (root, dts) in enumerate((("FDR-SS01-01", ("DT-0001", "DT-0002", "DT-0003")), ("DT-0002", ("DT-0002", "DT-0003")))):
            o = Outage(kind="fault", root_asset_id=root, root_asset_type="feeder" if k == 0 else "distribution_transformer", state="active", source="telemetry",
                       fault_type="feeder_interruption", severity="high", started_at=t0 + timedelta(minutes=k), detected_at=t0, dt_count=len(dts), customers_affected=0)
            db.add(o)
            db.flush()
            ids.append(o.id)
            for d in dts:
                db.add(OutageAffected(outage_id=o.id, asset_id=d, asset_type="distribution_transformer", name=d, consumers=7))
        db.commit()
        res = ask(client, auth["operator"], "How many consumers lost supply?")
        assert res["status"] == "ok"
        cols = [c["name"] for c in res["columns"]]
        total = sum(r[cols.index("consumers")] for r in res["rows"])
        assert total == 21, (total, res["rows"])           # 3 transformers x 7, not 5 x 7
        assert "21 consumers behind 3 transformer(s)" in res["explanation"], res["explanation"]
    finally:
        db.rollback()
        for i in ids:
            db.query(OutageAffected).filter(OutageAffected.outage_id == i).delete()
            db.query(Outage).filter(Outage.id == i).delete()
        db.commit()
        db.close()


def test_an_unknown_asset_id_is_reported_as_not_found(client, auth):
    res = ask(client, auth["operator"], "What is the loading of DT-9999?")
    assert res["status"] == "empty" and "no asset DT-9999" in res["explanation"] and not res["rows"], res["explanation"]
    ok = ask(client, auth["operator"], "What is the loading of DT-0001?")
    assert ok["status"] == "ok" and ok["row_count"] == 1
