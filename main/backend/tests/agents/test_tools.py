"""Tool-level tests: every figure is recomputed independently from the data inserted by the test."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest

from app.core.db import session_scope
from app.modules.agents import runner, tools
from app.modules.agents.tools import ApprovalRequired, PermissionDenied, ToolCtx, ToolError
from tests.agents.helpers import feed, feed_series
from tests.agents.test_workflows import _energy

tools.load_all()


def call(db, P, who, name, args=None, agent="system"):
    return tools.invoke(ToolCtx(db=db, user=P(who), run_id=None, agent=agent), name, args or {})


def test_overloaded_list_is_sorted_and_thresholded(net, P, dbs):
    for dt, pct in (("DT-0001", 95.0), ("DT-0002", 105.0), ("DT-0003", 140.0), ("DT-0004", 100.0)):
        feed(dbs, dt, "distribution_transformer", {"loading_pct": pct, "s_kva": pct * 5})
    dbs.commit()
    out = call(dbs, P, "operator", "telemetry.overloaded", {"threshold_pct": 100}).output
    assert [i["asset_id"] for i in out["items"]] == ["DT-0003", "DT-0002", "DT-0004"] and out["count"] == 3  # ≥100, worst first
    assert call(dbs, P, "operator", "telemetry.overloaded", {"threshold_pct": 120}).output["count"] == 1


def test_voltage_violations_use_the_configured_bands(net, P, dbs):
    for dt, v in (("DT-0001", 0.97), ("DT-0002", 0.93), ("DT-0003", 1.07), ("DT-0004", 0.0)):
        feed(dbs, dt, "distribution_transformer", {"v_pu": v, "supply_ok": v > 0})
    dbs.commit()
    out = call(dbs, P, "operator", "telemetry.voltage_violations").output
    got = {i["asset_id"]: i["direction"] for i in out["items"]}
    assert got == {"DT-0002": "under", "DT-0003": "over"}, "0.97 is normal; a de-energised asset is an outage, not a voltage violation"
    assert out["undervoltage"] == 1 and out["overvoltage"] == 1


def test_series_summary_statistics_and_hours_above_limits(net, P, dbs):
    vals = [60, 70, 85, 95, 105, 110, 90, 75]  # one sample per 15 min, oldest first
    feed_series(dbs, "DT-0001", "distribution_transformer", 1.75, lambda k: {"loading_pct": float(vals[len(vals) - 1 - k])}, step_min=15)  # 8 samples (k = 7..0)
    out = call(dbs, P, "operator", "telemetry.series_summary", {"asset_id": "DT-0001", "fields": ["loading_pct"], "hours": 3, "bucket": "15m"}).output
    s = pd.Series(vals[-8:], dtype=float)
    st = out["stats"]["loading_pct"]
    assert st["max"] == 110.0 and st["mean"] == pytest.approx(s.mean(), abs=0.01) and st["min"] == 60.0
    assert out["hours_above_100"] == pytest.approx(2 * 0.25) and out["hours_above_80"] == pytest.approx(5 * 0.25)  # 105,110 | 85,95,105,110,90


def test_energy_balance_and_dt_stage_numbers(net, P, dbs):
    _energy(dbs, "FDR-SS01-02", "feeder", 500.0, 650.0)  # 150
    _energy(dbs, "DT-0003", "distribution_transformer", 10.0, 70.0)  # 60
    _energy(dbs, "DT-0004", "distribution_transformer", 20.0, 100.0)  # 80
    _energy(dbs, "MTR-000003", "smart_meter", 0.0, 54.0)  # 54 behind DT-0003 → DT gap 6 kWh = 10 %
    _energy(dbs, "MTR-000004", "smart_meter", 0.0, 80.0)  # 80 behind DT-0004 → 0 %
    dbs.commit()
    out = call(dbs, P, "operator", "losses.feeder_balance", {"feeder_id": "FDR-SS01-02", "hours": 24}).output
    f = out["feeders"][0]
    assert (f["input_kwh"], f["dt_input_kwh"], f["loss_kwh"]) == (150.0, 140.0, 10.0) and f["loss_pct"] == pytest.approx(100 * 10 / 150, abs=0.01)
    st = {r["dt_id"]: r for r in out["dt_stage"]}
    assert st["DT-0003"]["gap_kwh"] == pytest.approx(6.0) and st["DT-0003"]["gap_pct"] == pytest.approx(10.0)
    assert st["DT-0004"]["gap_pct"] == pytest.approx(0.0)
    assert f["severity"] == "normal"  # 6.7 % < warning threshold (10 %)


def test_energy_summary_by_source(net, P, dbs):
    _energy(dbs, "SS01", "substation", 1000.0, 1500.0)  # grid 500 kWh
    _energy(dbs, "SS01", "substation", 1000.0, 1500.0)
    dbs.commit()
    out = call(dbs, P, "operator", "energy.summary", {"hours": 24}).output
    assert out["grid_import_mwh"] == pytest.approx(0.5) and out["solar_mwh"] == 0.0 and out["assets"]["substations"] == 1


def test_capacity_plan_uses_standard_sizes(net, P, dbs):
    feed_series(dbs, "DT-0001", "distribution_transformer", 48, lambda k: {"loading_pct": 80.0 if k % 96 == 8 else 60.0}, step_min=15)
    out = call(dbs, P, "operator", "capacity.plan", {"asset_id": "DT-0001", "growth_pct_per_year": 5}).output
    assert out["peak_loading_pct"] == pytest.approx(80.0, abs=0.5) and out["next_standard_kva"] == 630
    assert out["loading_after_upgrade_pct"] == pytest.approx(out["peak_loading_pct"] * 500 / 630, abs=0.1)
    assert out["years_to_100pct"] == pytest.approx(4.6, abs=0.2)  # ln(100/80)/ln(1.05)
    assert "assumption" in out["assumption_note"]


def test_tool_rbac_and_validation(net, P, dbs):
    with pytest.raises(PermissionDenied):
        call(dbs, P, "viewer", "telemetry.latest")  # management_viewer has no telemetry:read
    with pytest.raises(ToolError):
        call(dbs, P, "operator", "assets.get", {"asset_id": "NOPE-1"})
    with pytest.raises(ToolError) as e:
        call(dbs, P, "operator", "proposal.create", {"type": "switching", "title": "bad", "actions": [{"type": "switching", "args": {"asset_id": "X", "action": "toggle"}}]})
    assert "switching action needs" in str(e.value)
    with pytest.raises(ToolError):
        call(dbs, P, "operator", "telemetry.latest", {"limit": 0})
    with pytest.raises(ApprovalRequired):
        call(dbs, P, "sysadmin", "execute.publish_insight", {"kind": "alert", "title": "t", "summary": "s", "approval_ref": "APR-X"}, agent="execution")


def test_scope_restricted_user_cannot_read_assets_outside_scope(client, auth, net, P, dbs):
    from sqlalchemy import text

    from app.core.db import get_engine
    from app.core.deps import clear_principal_cache, clear_scope_cache

    with get_engine().begin() as c:  # engineer scoped to an org unit that does not contain the factory network
        ou = c.execute(text("INSERT INTO org_units (unit_id, name, level) VALUES ('ZX-ISOLATED', 'Isolated zone', 'zone') RETURNING id")).scalar()
        c.execute(text("UPDATE users SET scope_org_unit_id=:o WHERE username='engineer'"), {"o": ou})
    clear_principal_cache()
    clear_scope_cache()
    try:
        feed(dbs, "DT-0001", "distribution_transformer", {"loading_pct": 150.0})
        dbs.commit()
        with pytest.raises(ToolError) as e:
            call(dbs, P, "engineer", "assets.get", {"asset_id": "DT-0001"})
        assert "outside your data scope" in str(e.value)
        assert call(dbs, P, "engineer", "telemetry.overloaded", {"threshold_pct": 100}).output["count"] == 0
    finally:
        with get_engine().begin() as c:
            c.execute(text("UPDATE users SET scope_org_unit_id=NULL WHERE username='engineer'"))
            c.execute(text("DELETE FROM org_units WHERE unit_id='ZX-ISOLATED'"))
        clear_principal_cache()
        clear_scope_cache()
