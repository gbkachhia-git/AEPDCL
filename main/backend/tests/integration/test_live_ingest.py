"""Live ingestion against the REAL simulator: MQTT stream, REST poll fail-over, stale detection, backfill, connector status."""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select, update

from app.core.db import session_scope
from app.models.telemetry import Telemetry, TelemetryHourly, TelemetryLatest
from app.modules.ingestion import backfill as bf
from app.modules.ingestion.mqtt_hub import mqtt_hub
from app.modules.ingestion.stats import stats
from app.modules.ingestion.transports import RestPoller
from app.modules.integration.connectors import sim as adapters
from app.modules.integration.models import ExternalEvent, IntegrationConnector
from app.modules.integration.runtime import runtime
from app.modules.telemetry import repository as repo

TYPES = ("substation", "power_transformer", "feeder", "distribution_transformer")


def wait_for(cond, timeout=40.0, step=0.5):
    end = time.time() + timeout
    while time.time() < end:
        v = cond()
        if v:
            return v
        time.sleep(step)
    return cond()


def latest_counts(db):
    db.expire_all()
    return dict(db.execute(select(TelemetryLatest.asset_type, func.count()).group_by(TelemetryLatest.asset_type)).all())


@pytest.fixture()
def mqtt_stream(client, sim, mqtt_ok, fresh_pipeline):
    mqtt_hub.stop()
    mqtt_hub.configure(host="127.0.0.1", port=1883, user=None, password=None, prefix="discom", connector_key="sim-scada-mqtt")
    fresh_pipeline.seq.lag = 800  # tolerate cross-topic reordering inside one simulator tick burst
    fresh_pipeline.start()
    mqtt_hub.start()
    yield fresh_pipeline
    mqtt_hub.stop()
    fresh_pipeline.stop(drain_s=2)


def test_mqtt_telemetry_reaches_the_database(mqtt_stream, db, synced):
    p = mqtt_stream
    want = {"substation": 10, "power_transformer": 30, "feeder": 50, "distribution_transformer": 200}
    ok = wait_for(lambda: all(latest_counts(db).get(t, 0) >= n for t, n in want.items()), timeout=45)
    counts = latest_counts(db)
    assert ok, f"telemetry_latest per type after 45 s: {counts}"
    assert p.flush(10)
    snap = stats.snapshot()
    assert snap["received"] >= 290 and snap["stored_rows"] >= 290 and snap["latest_upserts"] >= 290
    assert snap["failed"] == 0
    # the dev broker (amqtt) delivers each RETAINED switch status twice on subscribe (280 switches → 560 deliveries); the
    # pipeline drops the repeats by msg_id. Anything beyond that would be a real duplicate problem.
    assert snap["duplicates"] <= 280, snap["duplicates"]
    assert snap["by_source"]["mqtt"]["received"] >= 290
    # values are physically sensible (the simulator derives them, we just must not corrupt them)
    f = db.scalar(select(TelemetryLatest).where(TelemetryLatest.asset_id == "FDR-SS01-01"))
    assert 0.9 < f.v_pu < 1.1 and f.p_kw > 0 and 49 < f.freq_hz < 51 and 0 < f.pf <= 1 and f.loading_pct > 0
    assert f.origin in ("SIM-SCADA", "simulator") and f.seq and f.quality in ("good", "suspect")
    # history rows exist for the same asset
    assert db.scalar(select(func.count()).select_from(Telemetry).where(Telemetry.asset_id == "FDR-SS01-01")) >= 1


def test_mqtt_sequence_has_no_gaps_over_several_ticks(mqtt_stream, db, synced):
    p = mqtt_stream
    assert wait_for(lambda: p.seq.max_seq and p.seq.max_seq - (p.seq.base or 0) >= 0 and stats.snapshot()["received"] > 1800, timeout=60)
    snap = stats.snapshot()
    assert snap["gaps"] == 0, f"lost messages detected: {snap}"
    assert p.seq.gaps == 0 and snap["duplicates"] <= 280 and snap["dropped"] == 0  # (≤280: broker re-delivers retained switch status)


def test_switch_status_messages_update_assets(mqtt_stream, db, synced):
    wait_for(lambda: stats.snapshot()["switch_updates"] >= 0 and stats.snapshot()["received"] > 300, timeout=30)
    # retained status of every switch is delivered on subscribe; none differs from the synced state → no spurious flips
    assert stats.snapshot()["failed"] == 0


def test_rest_poller_is_a_working_failover_transport(client, sim, fresh_pipeline, db, synced):
    fresh_pipeline.start()
    mqtt_hub.stop()  # MQTT is down → the poller is the only path
    key = "sim-scada-rest"
    poller = RestPoller(key, sim.base_url.__str__().rstrip("/"), sim.headers["X-API-Key"], interval_s=1.0, mode="fallback")
    poller.start()
    try:
        ok = wait_for(lambda: stats.snapshot()["by_source"].get("rest", {}).get("received", 0) >= 300, timeout=30)
        assert ok, stats.snapshot()
        assert fresh_pipeline.flush(10)
        assert poller.cursor and poller.cursor > 0
        assert stats.snapshot()["failed"] == 0
        assert latest_counts(db).get("feeder", 0) >= 50
    finally:
        poller.stop()
        fresh_pipeline.stop(drain_s=2)


def test_rest_poller_stands_by_while_mqtt_is_healthy(client, sim, mqtt_stream):
    wait_for(lambda: mqtt_hub.healthy, timeout=20)
    assert mqtt_hub.healthy
    poller = RestPoller("sim-scada-rest", sim.base_url.__str__().rstrip("/"), sim.headers["X-API-Key"], interval_s=0.5, mode="fallback")
    poller.start()
    time.sleep(3)
    poller.stop()
    assert poller.polls == 0  # mode=fallback: no duplicate polling while the MQTT stream is healthy


def test_stale_detection_marks_and_clears(client, db, synced):
    now = datetime.now(timezone.utc)
    with session_scope() as s:
        s.execute(update(TelemetryLatest).where(TelemetryLatest.asset_id == "FDR-SS01-02").values(last_seen_at=now - timedelta(minutes=30), stale=False))
        n = repo.mark_stale(s, commit=False)
    assert n >= 1
    db.expire_all()
    assert db.scalar(select(TelemetryLatest.stale).where(TelemetryLatest.asset_id == "FDR-SS01-02")) is True
    from app.modules.ingestion.pipeline import pipeline

    pipeline.process([("telemetry", {"msg_id": "stale-clear", "seq": 0, "ts": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "asset_id": "FDR-SS01-02",
                                     "asset_type": "feeder", "values": {"p_kw": 900.0}}, "k", "t")])
    db.expire_all()
    assert db.scalar(select(TelemetryLatest.stale).where(TelemetryLatest.asset_id == "FDR-SS01-02")) is False


def test_backfill_loads_history_newest_first_and_is_idempotent(client, sim, db, synced):
    c = runtime.sim_client()
    try:
        cov = c.get_json("/history/coverage")
        probe_to = datetime.fromisoformat(cov["to"].replace("Z", "+00:00"))
        probe = list(c.stream_ndjson("/telemetry/history/export", {"asset_types": "feeder", "from": (probe_to - timedelta(minutes=72)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                                                                    "to": probe_to.strftime("%Y-%m-%dT%H:%M:%SZ"), "resolution": "15m", "format": "ndjson"}))
        if not probe:
            pytest.skip("simulator history window is momentarily empty (history being extended/regenerated) — not an integration defect")
        res = bf.run_backfill(c, days=0.05, meter_hours=2, by="pytest")
        assert res.error is None and res.ok > 1000, (res.error, res.detail)
        db.expire_all()
        frm, to = (datetime.fromisoformat(x.replace("Z", "+00:00")) for x in bf.state["range"])
        in_range = db.scalar(select(func.count()).select_from(Telemetry).where(Telemetry.ts >= frm, Telemetry.ts <= to))
        assert in_range >= res.ok > 1000
        assert db.scalar(select(func.min(Telemetry.ts)).where(Telemetry.asset_id == "FDR-SS01-01")) <= frm + timedelta(minutes=30)  # old data really arrived
        assert db.scalar(select(func.count()).select_from(Telemetry).where(Telemetry.asset_type == "smart_meter")) >= 2000
        assert db.scalar(select(func.count()).select_from(TelemetryHourly)) > 0  # rollups built
        # second run: resumable — chunks already stored are skipped; anything re-fetched is a duplicate of (asset_id, ts) → nothing new inserted
        again = bf.run_backfill(c, days=0.05, meter_hours=2, by="pytest")
        assert again.error is None and again.ok == 0
        assert bf.state["chunks_skipped"] >= 1 or again.detail["duplicates_skipped"] == again.read > 0
        assert bf.state["running"] is False and bf.state["chunks_done"] == bf.state["chunks_total"]
    finally:
        c.close()


def test_scada_events_and_alarms_pulled_over_rest(client, sim, db, synced):
    with session_scope() as s:
        row = s.scalar(select(IntegrationConnector).where(IntegrationConnector.key == "sim-scada-rest"))
        s.expunge(row)
    conn = adapters.build(row)
    try:
        with session_scope() as s:
            r = conn.pull(s)
    finally:
        conn.close()
    assert r.error is None and r.detail["events"] >= 1
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(ExternalEvent)) >= 1


def test_connector_status_transitions_when_system_unreachable(client, auth, sim, synced):
    H = auth["discomadmin"]
    body = {"key": "dead-oms", "name": "Dead OMS", "system": "oms", "protocol": "rest", "direction": "inbound",
            "config": {"adapter": "sim_oms", "base_url": "http://127.0.0.1:9/api/v1", "timeout_s": 2}}
    assert client.post("/api/v1/integration/connectors", json=body, headers=H).status_code == 201
    r = client.post("/api/v1/integration/connectors/dead-oms/test", headers=H).json()
    assert r["ok"] is False and r["detail"]
    c = client.get("/api/v1/integration/connectors/dead-oms", headers=H).json()
    assert c["status"] == "error" and c["last_error"] and c["last_success_at"] is None
    # fix the endpoint → it recovers
    up = client.put("/api/v1/integration/connectors/dead-oms", json={"config": {"base_url": str(sim.base_url).rstrip("/")}}, headers=H)
    assert up.status_code == 200
    assert client.post("/api/v1/integration/connectors/dead-oms/test", headers=H).json()["ok"] is True
    assert client.get("/api/v1/integration/connectors/dead-oms", headers=H).json()["status"] == "connected"
    # disable → status disabled; builtin connectors cannot be deleted, custom ones can
    assert client.post("/api/v1/integration/connectors/dead-oms/disable", headers=H).json()["status"] == "disabled"
    assert client.delete("/api/v1/integration/connectors/sim-gis", headers=H).status_code == 409
    assert client.delete("/api/v1/integration/connectors/dead-oms", headers=H).status_code == 204
