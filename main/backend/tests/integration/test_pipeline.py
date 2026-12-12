"""Ingestion pipeline against the real PostgreSQL test database (no simulator needed)."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select

from app.core.bus import bus
from app.core.db import session_scope
from app.models.assets import Asset, AssetConnection
from app.models.telemetry import Telemetry, TelemetryLatest
from app.modules.ingestion.stats import stats
from app.modules.integration.models import ExternalAlarm, ExternalEvent, IntegrationDeadLetter

T0 = datetime(2026, 11, 1, 12, 0, 0, tzinfo=timezone.utc)


def env(asset_id: str, asset_type: str = "feeder", t: datetime = T0, seq: int | None = None, mid: str | None = None, **values):
    m = {"msg_id": mid or str(uuid.uuid4()), "ts": t.strftime("%Y-%m-%dT%H:%M:%SZ"), "source": "SIM-SCADA", "asset_id": asset_id, "asset_type": asset_type,
         "quality": "good", "values": values or {"p_kw": 1000.0, "v_pu": 1.0}}
    if seq is not None:
        m["seq"] = seq
    return m


def items(msgs, kind="telemetry"):
    return [(kind, m, "sim-scada-mqtt", "test") for m in msgs]


def count(db, model, **flt):
    q = select(func.count()).select_from(model)
    for k, v in flt.items():
        q = q.where(getattr(model, k) == v)
    return db.scalar(q)


def test_duplicate_msg_id_and_seq_are_dropped_and_counted(client, fresh_pipeline):
    p = fresh_pipeline
    assert p.submit(env("T-DUP", seq=1001, mid="same-id")) is True
    assert p.submit(env("T-DUP", seq=1002, mid="same-id")) is False  # same msg_id
    assert p.submit(env("T-DUP", seq=1001, mid="other-id")) is False  # same global seq
    assert p.submit(env("T-DUP", seq=1003, mid="third")) is True
    snap = stats.snapshot()
    assert snap["received"] == 4 and snap["duplicates"] == 2 and p.q.qsize() == 2


def test_gap_detection_by_seq_counts_missing_messages(client, fresh_pipeline):
    p = fresh_pipeline
    p.seq.lag = 5
    for s in [2000, 2001, 2002, 2004, 2005, 2006, 2007, 2008, 2009, 2010]:  # 2003 never arrives
        p.submit(env("T-GAP", seq=s))
    assert stats.snapshot()["gaps"] == 1 and p.seq.gaps == 1


def test_decimation_policy_stores_history_at_interval_but_always_updates_latest(client, db, fresh_pipeline):
    p = fresh_pipeline
    p.store_ht_s, p.store_meter_s, p._cfg_at = 60.0, 900.0, 10**12  # noqa: SLF001 — pin policy (no settings refresh)
    msgs = [env("T-HT", "feeder", T0 + timedelta(seconds=5 * i), p_kw=100.0 + i) for i in range(25)]  # 2 minutes of 5 s ticks
    msgs += [env("T-MTR", "smart_meter", T0 + timedelta(seconds=60 * i), p_kw=1.0 + i) for i in range(20)]  # 20 minutes of 1-min meter msgs
    res = p.process(items(msgs))
    assert res["rows"] == 3 + 2  # feeder: t=0,60,120 s ; meter: t=0,900 s
    assert count(db, Telemetry, asset_id="T-HT") == 3 and count(db, Telemetry, asset_id="T-MTR") == 2
    latest = db.get(TelemetryLatest, "T-HT")
    assert latest.p_kw == pytest.approx(124.0) and latest.ts == T0 + timedelta(seconds=120)  # newest value, not decimated
    assert stats.snapshot()["stored_rows"] == 5


def test_store_all_for_historical_rows_and_no_latest_overwrite(client, db, fresh_pipeline):
    p = fresh_pipeline
    p.process(items([env("T-HIST", "feeder", T0, p_kw=500.0)]))
    old = [{**env("T-HIST", "feeder", T0 - timedelta(minutes=15 * i), p_kw=1.0), "historical": True} for i in range(1, 9)]
    res = p.process(items(old), store_all=True)
    assert res["rows"] == 8 and count(db, Telemetry, asset_id="T-HIST") == 9
    assert db.get(TelemetryLatest, "T-HIST").p_kw == pytest.approx(500.0)  # backfill never rewrites 'latest'


def test_validation_flags_and_malformed_goes_to_dead_letter(client, db, fresh_pipeline):
    p = fresh_pipeline
    res = p.process(items([env("T-BAD", pf=5.0, v_pu=1.0, p_kw="abc", freq_hz=float("nan"))]), store_all=True)
    assert res["invalid"] == 1 and res["rows"] == 1
    row = db.scalar(select(Telemetry).where(Telemetry.asset_id == "T-BAD"))
    assert row.quality == "suspect" and row.p_kw is None and row.freq_hz is None and row.pf == 5.0
    flags = set(row.extra["validation"])
    assert {"pf:out_of_range", "p_kw:non_numeric", "freq_hz:nan"} <= flags
    before = count(db, IntegrationDeadLetter)
    assert p.submit({"values": {"p_kw": 1}, "ts": "2026-11-01T00:00:00Z"}) is False  # no asset_id
    db.expire_all()
    assert stats.snapshot()["failed"] >= 1 and count(db, IntegrationDeadLetter) == before + 1
    dl = db.scalars(select(IntegrationDeadLetter).order_by(IntegrationDeadLetter.id.desc())).first()
    assert "malformed" in dl.reason and dl.status == "open"


def test_switch_status_is_mirrored_into_network_model(client, db, fresh_pipeline):
    with session_scope() as s:
        for aid, typ in (("T-DTA", "distribution_transformer"), ("T-SWT", "switch"), ("T-DTB", "distribution_transformer")):
            s.add(Asset(asset_id=aid, asset_type=typ, name=aid, switch_state="open" if typ == "switch" else None, attrs={"normally_open": True} if typ == "switch" else None))
        s.flush()
        s.add_all([AssetConnection(from_asset_id="T-DTA", to_asset_id="T-SWT", connection_type="tie", normally_open=True, state="open"),
                   AssetConnection(from_asset_id="T-SWT", to_asset_id="T-DTB", connection_type="tie", normally_open=True, state="open")])
    seen = []
    unsub = bus.subscribe("topology.changed", lambda t, p: seen.append(p))
    try:
        fresh_pipeline.process(items([{**env("T-SWT", "switch"), "values": {"state": "closed", "trip": False, "normally_open": True}}]))
    finally:
        unsub()
    db.expire_all()
    assert db.scalar(select(Asset.switch_state).where(Asset.asset_id == "T-SWT")) == "closed"
    assert set(db.scalars(select(AssetConnection.state).where(AssetConnection.from_asset_id.in_(["T-DTA", "T-SWT"])))) == {"closed"}
    assert seen and seen[0]["asset_ids"] == ["T-SWT"] and seen[0]["state"] == "closed"
    assert stats.snapshot()["switch_updates"] == 1


def test_events_and_alarms_are_stored_deduplicated_and_published(client, db, fresh_pipeline):
    ev_seen, al_seen = [], []
    u1 = bus.subscribe("source.event", lambda t, p: ev_seen.append(p))
    u2 = bus.subscribe("source.alarm", lambda t, p: al_seen.append(p))
    try:
        ev = {"event_id": 910001, "ts": "2026-11-01T12:00:00Z", "type": "switching", "severity": "info", "asset_id": "CB-X", "title": "t", "details": {"a": 1}}
        al = {"alarm_id": 920001, "raised_at": "2026-11-01T12:00:00Z", "state": "active", "asset_id": "DT-X", "type": "overload", "severity": "major",
              "value": 118.2, "threshold": 100.0, "unit": "%", "message": "DT overloaded"}
        fresh_pipeline.process([("event", ev, "k", "t"), ("event", ev, "k", "t"), ("alarm", al, "k", "t")])
        fresh_pipeline.process([("alarm", {**al, "state": "cleared", "cleared_at": "2026-11-01T12:10:00Z"}, "k", "t")])
    finally:
        u1(), u2()
    db.expire_all()
    assert count(db, ExternalEvent, event_id=910001) == 1  # second identical event ignored
    row = db.scalar(select(ExternalAlarm).where(ExternalAlarm.alarm_id == 920001))
    assert row.state == "cleared" and row.cleared_at is not None and row.value == pytest.approx(118.2)
    assert len(ev_seen) == 1 and [a["state"] for a in al_seen] == ["active", "cleared"]


def test_batch_is_published_on_bus_with_aware_datetimes(client, fresh_pipeline):
    got = []
    unsub = bus.subscribe("telemetry.batch", lambda t, rows: got.extend(rows))
    try:
        fresh_pipeline.process(items([env("T-BUS", t=T0, p_kw=42.0), env("T-BUS2", "power_transformer", t=T0, loading_pct=77.0)]))
    finally:
        unsub()
    assert {r["asset_id"] for r in got} == {"T-BUS", "T-BUS2"}
    assert all(isinstance(r["ts"], datetime) and r["ts"].tzinfo for r in got)
    assert next(r for r in got if r["asset_id"] == "T-BUS")["p_kw"] == 42.0


def test_streaming_mqtt_messages_are_counted_per_connector_and_drained(client, fresh_pipeline):
    """Regression (E2E acceptance A7): the MQTT connector showed `connected` with records_in = 0 while the live feed ran, because the hub
    never touched the connector row. The pipeline now counts MQTT messages per connector; the scheduler drains the counts.
    (Unique connector keys: other tests / live MQTT traffic feed `sim-scada-mqtt` into the same pipeline.)"""
    p = fresh_pipeline
    key, rest_key = f"test-mqtt-{uuid.uuid4().hex[:8]}", f"test-rest-{uuid.uuid4().hex[:8]}"
    p.drain_connector_counts()  # start from a clean slate
    for i in range(5):
        p.submit(env("T-CNT", seq=9100 + i), "mqtt", key)
    p.submit(env("T-CNT", seq=9200), "rest", rest_key)  # REST pollers count their own batches — must NOT be counted here
    drained = p.drain_connector_counts()
    assert drained.get(key) == 5 and rest_key not in drained, drained
    assert key not in p.drain_connector_counts(), "draining resets the counters"
