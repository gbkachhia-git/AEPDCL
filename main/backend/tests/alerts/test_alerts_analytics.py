"""Analytics evaluators → alerts, on crafted-but-physical data. Each result must carry the right data_class + method/evidence."""
from __future__ import annotations

import math
import random
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, text

from tests.alerts.helpers import alerts_in_db


def hour_floor() -> datetime:
    return datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)


def bump(ts: datetime) -> float:
    """Daily load shape in local (IST) time: evening peak at 19:00, smaller morning peak at 09:00."""
    h = (ts + timedelta(hours=5, minutes=30)).hour
    return math.exp(-((h - 19) ** 2) / (2 * 2.2 ** 2)) + 0.35 * math.exp(-((h - 9) ** 2) / (2 * 2.0 ** 2))


def insert(asset_id: str, asset_type: str, hours: int, fn, latest: dict | None = None) -> None:
    from app.core.db import SessionLocal
    from app.modules.telemetry import repository as repo

    end = hour_floor()
    rows = [repo.normalize_message({"asset_id": asset_id, "asset_type": asset_type, "ts": (end - timedelta(hours=k)).isoformat(), "values": fn(end - timedelta(hours=k), k)}) for k in range(hours)]
    db = SessionLocal()
    try:
        repo.bulk_insert(db, rows)
        lt = dict(rows[0])
        for k, v in (latest or {}).items():
            lt[k] = v
        repo.upsert_latest(db, [lt])
    finally:
        db.close()


def run(code: str):
    from app.core.db import SessionLocal
    from app.modules.alerts import analytics

    db = SessionLocal()
    try:
        return analytics.run_rule(db, code)
    finally:
        db.close()


def test_abnormal_losses_from_energy_balance_with_severity_from_settings(client, net):
    feeder = lambda ts, k: {"energy_kwh": 1_000_000.0 - 500.0 * k, "p_kw": 500.0}  # noqa: E731 — 500 kWh per hour
    dt = lambda rate: (lambda ts, k: {"energy_kwh": 500_000.0 - rate * k, "p_kw": rate})  # noqa: E731
    insert("FDR-SS01-01", "feeder", 26, feeder)
    insert("DT-0001", "distribution_transformer", 26, dt(220.0))
    insert("DT-0002", "distribution_transformer", 26, dt(220.0))  # Σ DT = 440 of 500 kWh/h → 12 % loss
    assert run("LOSS_ABNORMAL")["flagged"] == 1
    [a] = alerts_in_db()
    assert (a.category, a.severity, a.data_class, a.source, a.asset_id) == ("abnormal_losses", "medium", "calculated", "analytics", "FDR-SS01-01")
    assert abs(a.value - 12.0) < 0.2 and a.threshold == 10.0  # warn threshold comes from threshold.loss.feeder_warn_pct
    assert a.evidence["dts_counted"] == 2 and "billing data not available" in a.evidence["basis"] and a.evidence["loss_kwh"] > 0
    # worse balance (Σ DT = 380 → 24 %) upgrades the SAME alert
    with __import__("app.core.db", fromlist=["x"]).get_engine().begin() as c:
        c.execute(text("TRUNCATE telemetry, telemetry_latest"))
    insert("FDR-SS01-01", "feeder", 26, feeder)
    insert("DT-0001", "distribution_transformer", 26, dt(190.0))
    insert("DT-0002", "distribution_transformer", 26, dt(190.0))
    run("LOSS_ABNORMAL")
    rows = alerts_in_db()
    assert len(rows) == 1 and rows[0].severity == "high" and abs(rows[0].value - 24.0) < 0.3
    # healthy balance (2 %) clears it
    with __import__("app.core.db", fromlist=["x"]).get_engine().begin() as c:
        c.execute(text("TRUNCATE telemetry, telemetry_latest"))
    insert("FDR-SS01-01", "feeder", 26, feeder)
    insert("DT-0001", "distribution_transformer", 26, dt(245.0))
    insert("DT-0002", "distribution_transformer", 26, dt(245.0))
    assert run("LOSS_ABNORMAL")["cleared"] == 1 and alerts_in_db()[0].condition_active is False


def test_incomplete_meter_data_is_not_guessed(client, net):
    insert("FDR-SS01-01", "feeder", 26, lambda ts, k: {"energy_kwh": 1_000_000.0 - 500.0 * k})
    insert("DT-0001", "distribution_transformer", 26, lambda ts, k: {"energy_kwh": 500_000.0 - 100.0 * k})  # DT-0002 has no data → 80 % coverage rule fails
    assert run("LOSS_ABNORMAL")["flagged"] == 0 and alerts_in_db() == []


def test_health_index_flags_the_overheated_overloaded_transformer_and_updates_asset_health(client, net):
    from app.core.db import SessionLocal
    from app.models.assets import Asset

    insert("DT-0001", "distribution_transformer", 168, lambda ts, k: {"loading_pct": 118.0 + 4.0 * math.sin(k), "temp_c": 102.0, "winding_temp_c": 118.0})
    insert("DT-0002", "distribution_transformer", 168, lambda ts, k: {"loading_pct": 35.0, "temp_c": 52.0})
    res = run("HEALTH_INDEX")
    assert res["evaluated"] == 2 and res["flagged"] == 1
    [a] = alerts_in_db()
    assert (a.asset_id, a.category, a.data_class) == ("DT-0001", "equipment_health", "calculated")
    ev = a.evidence
    assert ev["risk_class"] in ("high", "critical") and ev["drivers"] and ev["recommendations"] and "IEEE C57.91" in ev["method"]
    assert any("commissioning date unknown" in w for w in ev["warnings"])  # assumptions are disclosed, not hidden
    db = SessionLocal()
    s = {x.asset_id: x.health_score for x in db.scalars(select(Asset).where(Asset.asset_id.in_(("DT-0001", "DT-0002"))))}
    db.close()
    assert s["DT-0001"] is not None and s["DT-0002"] is not None and s["DT-0001"] < s["DT-0002"]


def test_predicted_overload_uses_a_labelled_fallback_when_history_is_too_short(client, net):
    insert("FDR-SS01-01", "feeder", 5 * 24, lambda ts, k: {"loading_pct": 40.0 + 68.0 * bump(ts)}, latest={"loading_pct": 80.0})
    assert run("PRED_OVERLOAD")["methods"] == {"seasonal_profile_projection": 1}
    [a] = alerts_in_db()
    f = a.evidence["forecast"]
    assert (a.category, a.severity, a.data_class) == ("predicted_overload", "high", "forecast")
    assert f["method"] == "seasonal_profile_projection" and f["confidence"] == "low" and f["risk_level"] == "high"
    assert f["peak_forecast"] > 100 and "14 days" in f["warnings"][0] and "not a validated forecast" in f["warnings"][0]
    assert a.evidence["horizon_h"] == 24 and a.evidence["limit_pct"] == 100.0


def test_predicted_overload_uses_the_forecast_engine_with_two_weeks_or_more(client, net):
    rnd = random.Random(3)
    insert("FDR-SS01-01", "feeder", 21 * 24, lambda ts, k: {"loading_pct": (40.0 + 68.0 * bump(ts)) * (1 + 0.015 * rnd.uniform(-1, 1))}, latest={"loading_pct": 80.0})
    assert run("PRED_OVERLOAD")["flagged"] == 1
    f = alerts_in_db()[0].evidence["forecast"]
    assert f["method"] != "seasonal_profile_projection" and f["metrics"] and f["train_window"] and f["risk_level"] in ("high", "medium")
    assert f["peak_forecast"] > 95 and alerts_in_db()[0].data_class == "forecast"
    # same asset with comfortable headroom → no alert is raised, and the standing one clears
    with __import__("app.core.db", fromlist=["x"]).get_engine().begin() as c:
        c.execute(text("TRUNCATE telemetry, telemetry_latest"))
    insert("FDR-SS01-01", "feeder", 21 * 24, lambda ts, k: {"loading_pct": (30.0 + 30.0 * bump(ts)) * (1 + 0.015 * rnd.uniform(-1, 1))}, latest={"loading_pct": 60.0})
    assert run("PRED_OVERLOAD")["cleared"] == 1


def test_abnormal_consumption_is_ai_inferred_and_a_clean_feeder_is_not_flagged(client, net):
    rnd = random.Random(7)
    base = lambda ts: 800.0 + 500.0 * bump(ts)  # noqa: E731
    insert("FDR-SS01-01", "feeder", 14 * 24, lambda ts, k: {"p_kw": base(ts) * (1 + 0.015 * rnd.uniform(-1, 1)) * (2.6 if k < 3 else 1.0), "loading_pct": 60.0})
    insert("FDR-SS01-02", "feeder", 14 * 24, lambda ts, k: {"p_kw": base(ts) * (1 + 0.015 * rnd.uniform(-1, 1)), "loading_pct": 60.0})
    res = run("ANOM_CONSUMPTION")
    assert res["evaluated"] == 2 and res["flagged"] == 1
    [a] = alerts_in_db()
    assert (a.asset_id, a.category, a.data_class) == ("FDR-SS01-01", "abnormal_consumption", "ai_inferred")
    assert a.severity in ("high", "medium") and a.evidence["anomaly"]["type"] == "interval" and a.evidence["anomaly"]["detail"]["peak_z"] > 5


def test_generation_trend_compares_solar_output_with_the_irradiance_implied_expectation(client, net):
    from app.core.db import SessionLocal
    from app.models.assets import Asset, OrgUnit
    from app.modules.alerts import service as svc
    from app.modules.telemetry import repository as repo

    db = SessionLocal()
    org = db.scalar(select(OrgUnit.id).where(OrgUnit.unit_id == "Z1-C1-D1-S1"))
    db.add(Asset(asset_id="SOL-01", asset_type="solar_pv", name="Solar 01", feeder_id="FDR-SS01-01", substation_id="SS01", org_unit_id=org, rated_kw=1000.0, voltage_kv=11.0))
    db.commit()
    svc.clear_caches()

    def put(p_kw):
        repo.upsert_latest(db, [repo.normalize_message({"asset_id": "SOL-01", "asset_type": "solar_pv", "ts": datetime.now(timezone.utc).isoformat(),
                                                        "values": {"p_kw": p_kw, "irradiance_wm2": 800.0, "availability_pct": 100.0}})])

    put(50.0)  # expected ≈ 800 kW
    assert run("GEN_TREND")["flagged"] == 1
    [a] = alerts_in_db()
    assert (a.category, a.severity, a.data_class, a.asset_id) == ("generation_trend", "high", "calculated", "SOL-01")
    assert abs(a.evidence["expected_kw"] - 800.0) < 1e-6 and a.evidence["ratio"] < 0.1 and "clear-sky" in a.evidence["basis"]
    put(700.0)
    assert run("GEN_TREND")["cleared"] == 1
    db.close()


def test_communication_failure_per_asset_then_feed_level_then_recovery(client, net):
    from app.core.db import SessionLocal, get_engine
    from app.modules.alerts.rules import evaluate_comm_failure
    from app.modules.telemetry import repository as repo

    ids = [("SS01", "substation"), ("PTR-SS01-1", "power_transformer"), ("FDR-SS01-01", "feeder"), ("FDR-SS01-02", "feeder"),
           ("DT-0001", "distribution_transformer"), ("DT-0002", "distribution_transformer"), ("DT-0003", "distribution_transformer"), ("DT-0004", "distribution_transformer")]
    db = SessionLocal()
    repo.upsert_latest(db, [repo.normalize_message({"asset_id": a, "asset_type": t, "ts": datetime.now(timezone.utc).isoformat(), "values": {"v_pu": 1.0}}) for a, t in ids])

    def age(assets, minutes):
        with get_engine().begin() as c:
            c.execute(text("UPDATE telemetry_latest SET last_seen_at = now() - make_interval(mins => :m) WHERE asset_id = ANY(:a)"), {"m": minutes, "a": assets})

    assert evaluate_comm_failure(db)["raised"] == 0  # everyone fresh
    age(["FDR-SS01-02"], 10)  # one silent feeder
    r = evaluate_comm_failure(db)
    assert r["raised"] == 1 and r["systemic"] == 0
    [a] = alerts_in_db()
    assert (a.asset_id, a.category, a.severity) == ("FDR-SS01-02", "communication_failure", "high") and "stale" in a.message
    age([i for i, _ in ids], 10)  # now everything is silent → a broker/feed outage, not 8 equipment failures
    r = evaluate_comm_failure(db)
    assert r["systemic"] == 1
    live = [x for x in alerts_in_db() if x.condition_active]
    assert [x.asset_id for x in live] == ["SYSTEM:TELEMETRY"] and live[0].title == "Telemetry feed interrupted" and live[0].org_unit_id is None
    age([i for i, _ in ids], 0)  # data resumes
    r = evaluate_comm_failure(db)
    assert r["cleared"] == 1 and not [x for x in alerts_in_db() if x.condition_active]
    db.close()
