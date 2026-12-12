"""Rule engine: each rule fires and clears correctly on synthetic telemetry (persistence, hysteresis, dedupe, thresholds from settings)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from tests.alerts.helpers import alerts_in_db, mkrow

NOW = datetime.now(timezone.utc)


def t(sec: int) -> datetime:
    return NOW + timedelta(seconds=sec)


def test_undervoltage_needs_persistence_then_upgrades_then_clears_with_hysteresis(net, engine):
    f = lambda v, s: mkrow("FDR-SS01-01", "feeder", t(s), v_pu=v)  # noqa: E731
    engine.process_rows([f(0.93, 0)], now=t(0))
    assert alerts_in_db() == []  # 1 sample < for_samples(2): nothing yet
    engine.process_rows([f(0.93, 5)], now=t(5))
    [a] = alerts_in_db()
    assert (a.category, a.severity, a.state, a.condition_active) == ("undervoltage", "medium", "open", True)
    assert a.data_class == "measured" and a.rule_code == "VOLT_UNDER" and a.threshold == 0.95 and a.org_unit_id is not None
    assert a.evidence["levels"][0]["setting"] == "threshold.voltage.warning_low"  # thresholds are resolved from app_settings, not hard-coded
    # worse -> severity upgrade on the SAME alert (no duplicate)
    engine.process_rows([f(0.88, 10)], now=t(10))
    [a] = alerts_in_db()
    assert a.severity == "high" and a.peak_severity == "high"
    # inside the hysteresis margin (0.95 + 0.005): still violating for clearing purposes -> never clears
    for i in range(4):
        engine.process_rows([f(0.952, 15 + i * 5)], now=t(15 + i * 5))
    assert alerts_in_db()[0].condition_active is True
    # clearly healthy for clear_samples(2) -> cleared (not deleted)
    engine.process_rows([f(0.98, 40)], now=t(40))
    assert alerts_in_db()[0].condition_active is True
    engine.process_rows([f(0.98, 45)], now=t(45))
    [a] = alerts_in_db()
    assert a.condition_active is False and a.cleared_at is not None and a.state == "open"  # stays visible until acknowledged/resolved


def test_dead_voltage_is_an_outage_not_an_undervoltage(net, engine):
    for s in (0, 5, 10):
        engine.process_rows([mkrow("FDR-SS01-01", "feeder", t(s), v_pu=0.0)], now=t(s))
    cats = {a.category for a in alerts_in_db()}
    assert "undervoltage" not in cats and "feeder_outage" in cats


def test_overvoltage_bands(net, engine):
    for s in (0, 5):
        engine.process_rows([mkrow("DT-0001", "distribution_transformer", t(s), v_pu=1.07)], now=t(s))
    assert alerts_in_db()[0].severity == "medium" and alerts_in_db()[0].category == "overvoltage"
    engine.process_rows([mkrow("DT-0001", "distribution_transformer", t(10), v_pu=1.12)], now=t(10))
    assert alerts_in_db()[0].severity == "high"


def test_loading_levels_and_live_threshold_changes(net, engine, set_setting):
    def run(pct, base):
        for k in range(2):
            engine.process_rows([mkrow("DT-0002", "distribution_transformer", t(base + k * 5), loading_pct=pct)], now=t(base + k * 5))
        return alerts_in_db()[-1]

    assert run(85, 0).severity == "low"  # 80-90 % warning band -> Low
    assert run(95, 20).severity == "medium"
    assert run(105, 40).severity == "high"
    a = run(130, 60)
    assert a.severity == "critical" and a.peak_severity == "critical" and a.category == "overloading"
    assert a.evidence["rated_kva"] == 500
    # raise the warning band through the SETTINGS (no code change): 92 % is now only "low" instead of "medium"
    from sqlalchemy import text

    from app.core.db import get_engine

    with get_engine().begin() as c:
        c.execute(text("TRUNCATE alerts, alert_events CASCADE"))
    engine.state.clear()
    engine.active_keys.clear()
    set_setting("threshold.loading.warning_max", 95)
    assert run(92, 200).severity == "low"


def test_dedupe_one_alert_per_asset_category_and_recurrence_counts(net, engine):
    def viol(s):
        engine.process_rows([mkrow("FDR-SS01-02", "feeder", t(s), loading_pct=95)], now=t(s))

    def ok(s):
        engine.process_rows([mkrow("FDR-SS01-02", "feeder", t(s), loading_pct=40)], now=t(s))

    for s in (0, 5, 10, 15):
        viol(s)
    assert len(alerts_in_db()) == 1
    for s in (20, 25, 30):
        ok(s)
    a = alerts_in_db()[0]
    assert a.condition_active is False
    for s in (35, 40):  # back within the dedupe window (300 s)
        viol(s)
    rows = alerts_in_db()
    assert len(rows) == 1 and rows[0].id == a.id
    assert rows[0].occurrences == 2 and rows[0].condition_active is True and rows[0].cleared_at is None


def test_suspect_and_bad_quality_and_old_samples_are_ignored(net, engine):
    for s in (0, 5, 10):
        engine.process_rows([mkrow("FDR-SS01-01", "feeder", t(s), v_pu=0.85, quality="suspect")], now=t(s))
        engine.process_rows([mkrow("FDR-SS01-01", "feeder", t(s), v_pu=0.85, quality="bad")], now=t(s))
    assert alerts_in_db() == [] and engine.stats["skipped_quality"] >= 6
    # a back-fill burst: only samples within max_row_age_s of the newest one are evaluated
    old = [mkrow("FDR-SS01-02", "feeder", t(-7200 + s), v_pu=0.85) for s in (0, 5, 10)]
    newest = mkrow("FDR-SS01-01", "feeder", t(0), v_pu=1.0)
    engine.process_rows(old + [newest], now=t(0))
    assert alerts_in_db() == []


def test_feeder_outage_suppresses_consequential_dt_alerts_and_detects_transformer_failure(net, engine):
    for s in (0, 5):
        rows = [mkrow("FDR-SS01-01", "feeder", t(s), v_pu=0.0, i_avg_a=0.0, supply_ok=False),
                mkrow("DT-0001", "distribution_transformer", t(s), v_pu=0.0, v_hv_kv=0.0),
                mkrow("DT-0002", "distribution_transformer", t(s), v_pu=0.0, v_hv_kv=0.0),
                # healthy feeder, but its transformer is dead while the HV side is live -> transformer failure
                mkrow("FDR-SS01-02", "feeder", t(s), v_pu=1.0),
                mkrow("DT-0003", "distribution_transformer", t(s), v_pu=0.0, v_hv_kv=10.9),
                # HV dead too, feeder fine -> plain supply loss
                mkrow("DT-0004", "distribution_transformer", t(s), v_pu=0.0, v_hv_kv=0.0)]
        engine.process_rows(rows, now=t(s))
    got = {(a.asset_id, a.category, a.severity) for a in alerts_in_db()}
    assert ("FDR-SS01-01", "feeder_outage", "critical") in got
    assert not any(c == "supply_loss" and a in ("DT-0001", "DT-0002") for a, c, _ in got)  # carried by the feeder outage
    assert ("DT-0003", "transformer_failure", "critical") in got
    assert ("DT-0004", "supply_loss", "high") in got
    # feeder back -> its alert clears after clear_samples
    for s in (10, 15):
        engine.process_rows([mkrow("FDR-SS01-01", "feeder", t(s), v_pu=1.0, i_avg_a=80.0, supply_ok=True)], now=t(s))
    a = [x for x in alerts_in_db() if x.category == "feeder_outage"][0]
    assert a.condition_active is False


def test_power_factor_only_evaluated_under_load(net, engine):
    for s in (0, 5, 10):
        engine.process_rows([mkrow("FDR-SS01-01", "feeder", t(s), pf=0.70, p_kw=20.0)], now=t(s))
    assert alerts_in_db() == []  # idle feeder: PF is meaningless
    for s in (20, 25, 30):
        engine.process_rows([mkrow("FDR-SS01-01", "feeder", t(s), pf=0.70, p_kw=500.0)], now=t(s))
    [a] = alerts_in_db()
    assert a.category == "power_factor" and a.severity == "medium" and a.value == 0.7


def test_phase_imbalance_is_derived_from_phase_currents(net, engine):
    for s in (0, 5, 10):  # mean 80 A, max deviation 20 A -> 25 % unbalance
        engine.process_rows([mkrow("DT-0001", "distribution_transformer", t(s), i_r=100.0, i_y=60.0, i_b=80.0)], now=t(s))
    [a] = alerts_in_db()
    assert a.category == "load_imbalance" and a.severity == "high" and abs(a.value - 25.0) < 1e-6


def test_reverse_flow_alert_carries_a_labelled_financial_estimate(net, engine):
    for s in (0, 5, 10):
        engine.process_rows([mkrow("FDR-SS01-01", "feeder", t(s), p_kw=-300.0)], now=t(s))
    [a] = alerts_in_db()
    est = a.evidence["financial_impact_estimate"]
    assert a.category == "der_upstream_flow" and a.severity == "high"
    assert est["value_per_hour"] == 900.0 and est["data_class"] == "calculated" and "estimate" in est["assumption"]


def test_frequency_and_temperature_rules(net, engine):
    for s in (0, 5, 10):  # temperature rule needs 3 consecutive samples, frequency 2
        engine.process_rows([mkrow("SS01", "substation", t(s), freq_hz=49.3)], now=t(s))
        engine.process_rows([mkrow("PTR-SS01-1", "power_transformer", t(s), temp_c=96.0)], now=t(s))
    by_cat = {a.category: a for a in alerts_in_db()}
    assert by_cat["frequency_deviation"].severity == "medium"  # 49.0 < f < 49.5
    assert by_cat["transformer_temperature"].severity == "high"  # >= critical (95 C)


def test_disabled_rule_and_engine_switch(net, engine, set_setting):
    set_setting("alerts.engine.enabled", False)
    for s in (0, 5):
        engine.process_rows([mkrow("FDR-SS01-01", "feeder", t(s), loading_pct=130)], now=t(s))
    assert alerts_in_db() == []


def test_state_is_rebuilt_from_the_database_after_restart(net, engine):
    for s in (0, 5):
        engine.process_rows([mkrow("FDR-SS01-01", "feeder", t(s), loading_pct=95)], now=t(s))
    assert len(alerts_in_db()) == 1
    from app.core.db import SessionLocal

    engine.state.clear()
    engine.active_keys.clear()
    db = SessionLocal()
    engine.reload(db)
    db.close()
    assert "FDR-SS01-01|overloading" in engine.active_keys  # a restarted engine knows the alert is active and can clear it
    for s in (10, 15, 20):
        engine.process_rows([mkrow("FDR-SS01-01", "feeder", t(s), loading_pct=30)], now=t(s))
    assert alerts_in_db()[0].condition_active is False
