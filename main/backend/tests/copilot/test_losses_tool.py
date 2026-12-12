"""The Copilot's loss answers checked against the ANALYTICS stream's hand-calculable mini network (constant powers → exact linear register integrals).

Loss factors in that fixture: DT input = meters × 1.01, feeder input = Σ DT × 1.02, substation input = Σ feeders × 1.005. Meters: DT-A1 150 kW, DT-A2 80 kW, DT-B1 60 kW.
"""
from __future__ import annotations

import pytest

from tests.analytics.conftest import DT_FEEDER, LOSS, METER_DT, METER_KW, expected_powers, mini, _ana_clean  # noqa: F401  (fixtures re-exported)
from tests.copilot.helpers import card


def hand_numbers():
    p_dt, p_f, p_sub = expected_powers()
    meters = sum(METER_KW.values())
    feeder_pct = {f: (p_f[f] - sum(METER_KW[m] for m in METER_DT if DT_FEEDER[METER_DT[m]] == f)) / p_f[f] * 100 for f in p_f}
    sub_pct = (p_sub - meters) / p_sub * 100
    return feeder_pct, sub_pct


def test_feeder_loss_ranking_matches_hand_calculation(ask, mini):
    mini()
    fp, _ = hand_numbers()
    m = ask("Which feeders have the highest power losses?")
    assert m["intent"] == "losses" and m["status"] == "ok" and m["provenance"]["data_class"] == "calculated"
    rows = {r["asset_id"]: r for r in card(m, "table")["rows"]}
    assert set(rows) == {"FDR-A", "FDR-B"}
    for f, exp in fp.items():
        assert rows[f]["loss_pct"] == pytest.approx(exp, abs=0.15), (f, rows[f], exp)


def test_substation_loss_and_the_abnormal_flag(ask, mini):
    mini()
    _, sub = hand_numbers()
    m = ask("Identify substations with abnormal power losses")
    assert m["intent"] == "losses" and m["status"] == "ok"
    row = card(m, "table")["rows"][0]
    assert row["asset_id"] == "SS-T" and row["loss_pct"] == pytest.approx(sub, abs=0.15)
    # ~3.4 % is within normal limits, so the Copilot must say none is abnormal rather than list it as a problem
    assert "no substation is flagged" in m["answer"].lower() and row["severity"] == "normal"


def test_a_real_hotspot_is_flagged_abnormal(ask, mini, db):
    mini(ratios={"MTR-4": 0.70})  # 30 % billing gap on feeder B only (same injection ANALYTICS verifies: FDR-B > 25 %, FDR-A < 6 %)
    m = ask("Which feeders have the highest power losses?")
    rows = {r["asset_id"]: r for r in card(m, "table")["rows"]}
    assert m["status"] == "ok" and list(rows)[0] == "FDR-B"
    assert rows["FDR-B"]["severity"] == "critical" and rows["FDR-B"]["loss_pct"] > 25
    assert "FDR-A" not in rows  # only the abnormal feeder is listed when there is one
    assert "abnormal" in m["answer"].lower() and "FDR-B" in m["answer"]
