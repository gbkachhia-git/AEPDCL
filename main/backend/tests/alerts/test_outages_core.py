"""Outage detection, affected assets/consumers (through the connectivity graph), partial restoration, reliability indices."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text

from app.core.bus import bus
from tests.alerts.helpers import alerts_in_db, mkrow, outages_in_db

API = "/api/v1"
NOW = datetime.now(timezone.utc).replace(microsecond=0)


def drive_feeder_outage(engine, t0=NOW, feeder="FDR-SS01-01", dts=("DT-0001", "DT-0002")):
    for s in (0, 5):
        rows = [mkrow(feeder, "feeder", t0 + timedelta(seconds=s), v_pu=0.0, i_avg_a=0.0, supply_ok=False)]
        rows += [mkrow(d, "distribution_transformer", t0 + timedelta(seconds=s), v_pu=0.0, v_hv_kv=0.0) for d in dts]
        engine.process_rows(rows, now=t0 + timedelta(seconds=s))


def latest(asset_id, atype, ts, **v):
    from app.core.db import SessionLocal
    from app.modules.telemetry import repository as repo

    db = SessionLocal()
    try:
        repo.upsert_latest(db, [repo.normalize_message({"asset_id": asset_id, "asset_type": atype, "ts": ts.isoformat(), "values": v})])
    finally:
        db.close()


def evaluate(now=None):
    from app.core.db import SessionLocal
    from app.modules.outages import service as osvc

    db = SessionLocal()
    try:
        return osvc.evaluate_active(db, now=now)
    finally:
        db.close()


def test_feeder_outage_alert_creates_an_outage_with_downstream_assets_and_consumers(client, auth, net, engine):
    drive_feeder_outage(engine)
    assert len(alerts_in_db()) == 1  # DT alerts are consequences → carried by the feeder alert, not duplicated
    [o] = outages_in_db()
    assert (o.root_asset_id, o.state, o.kind, o.source, o.fault_type) == ("FDR-SS01-01", "active", "fault", "telemetry", "feeder_interruption")
    assert o.customers_affected == 2 and o.dt_count == 2 and o.meter_count == 2
    assert abs((o.started_at - NOW).total_seconds()) < 1  # start = first dead sample's telemetry time, not detection time
    assert o.alert_id == alerts_in_db()[0].id
    h = auth["operator"]
    act = client.get(f"{API}/outages/active", headers=h).json()
    assert act["totals"]["outages"] == 1 and act["totals"]["customers_affected"] == 2
    # the tie (normally open) and the neighbouring feeder are NOT affected
    assert set(act["items"][0]["affected_asset_ids"]) == {"FDR-SS01-01", "DT-0001", "DT-0002"}
    d = client.get(f"{API}/outages/{o.id}", headers=h).json()
    assert d["affected"]["total"] == 3 and d["alert"]["id"] == o.alert_id
    assert [x["switch_id"] for x in d["restoration_options"]] == ["SW-TIE-001"]  # candidate alternate supply (decision support only)
    rows = client.get(f"{API}/outages/{o.id}/affected?asset_type=distribution_transformer", headers=h).json()
    assert rows["total"] == 2 and {r["consumers"] for r in rows["items"]} == {1}
    s = client.get(f"{API}/outages/summary", headers=h).json()
    assert s["active_outages"] == 1 and s["customers_without_supply"] == 2


def test_partial_restoration_through_alternate_supply_then_full(client, auth, net, engine):
    drive_feeder_outage(engine)
    [o] = outages_in_db()
    t1, t2 = NOW + timedelta(seconds=120), NOW + timedelta(seconds=300)
    latest("FDR-SS01-01", "feeder", t1, v_pu=0.0, supply_ok=False)  # feeder head stays dead (CB open)
    latest("DT-0001", "distribution_transformer", t1, v_pu=1.0, supply_ok=True)
    assert evaluate() == {"restored": 0, "partially_restored": 1}
    assert outages_in_db()[0].state == "partially_restored"
    d = client.get(f"{API}/outages/{o.id}", headers=auth["operator"]).json()
    assert d["affected"]["restored"] == 1 and d["affected"]["customers_restored"] == 1
    latest("DT-0002", "distribution_transformer", t2, v_pu=0.99, supply_ok=True)
    assert evaluate() == {"restored": 1, "partially_restored": 0}
    o = outages_in_db()[0]
    assert o.state == "restored" and o.restoration_method == "alternate_supply"
    assert abs((o.restored_at - t2).total_seconds()) < 1 and abs(o.duration_min - 5.0) < 0.05  # 300 s of telemetry time
    assert client.get(f"{API}/outages/active", headers=auth["operator"]).json()["items"] == []


def test_source_restoration_and_alert_clear_finalise_the_outage(client, auth, net, engine):
    drive_feeder_outage(engine)
    t_up = NOW + timedelta(seconds=600)
    latest("FDR-SS01-01", "feeder", t_up, v_pu=1.0, supply_ok=True)  # head-end supply is back
    for s in (610, 615):  # the alert engine sees healthy samples → alert clears → outage restored at the root's telemetry time
        engine.process_rows([mkrow("FDR-SS01-01", "feeder", NOW + timedelta(seconds=s), v_pu=1.0, supply_ok=True)], now=NOW + timedelta(seconds=s))
    [o] = outages_in_db()
    assert o.state == "restored" and o.restoration_method == "source_restored" and abs(o.duration_min - 10.0) < 0.05
    assert alerts_in_db()[0].condition_active is False


def test_outage_rooted_at_a_transformer_and_overlap_merging(client, auth, net):
    from app.core.db import SessionLocal
    from app.modules.outages import service as osvc

    db = SessionLocal()
    try:
        small, created = osvc.create_outage(db, root_asset_id="DT-0001", started_at=NOW, cause="HT fuse blown", fault_type="supply_loss")
        assert created and small.customers_affected == 1 and small.dt_count == 1
        again, created = osvc.create_outage(db, root_asset_id="DT-0001")
        assert not created and again.id == small.id  # idempotent per root asset
        big, _ = osvc.create_outage(db, root_asset_id="FDR-SS01-01", started_at=NOW + timedelta(minutes=1))
        db.refresh(small)
        assert small.state == "restored" and small.restoration_method == "merged" and small.customers_affected == 0  # no double counting
        assert big.customers_affected == 2
    finally:
        db.close()


def test_reliability_indices_match_hand_calculation(client, auth, net):
    from app.core.db import SessionLocal
    from app.modules.outages import service as osvc

    t0 = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(hours=3)
    db = SessionLocal()
    try:
        a, _ = osvc.create_outage(db, root_asset_id="DT-0001", started_at=t0, fault_type="supply_loss")
        osvc.finalize(db, a, t0 + timedelta(minutes=30), "manual")
        b, _ = osvc.create_outage(db, root_asset_id="FDR-SS01-02", started_at=t0 + timedelta(minutes=60), fault_type="feeder_interruption")
        osvc.finalize(db, b, t0 + timedelta(minutes=120), "manual")
    finally:
        db.close()
    frm, to = t0 - timedelta(hours=1), datetime.now(timezone.utc)
    q = f"from={frm.isoformat().replace('+', '%2B')}&to={to.isoformat().replace('+', '%2B')}"
    r = client.get(f"{API}/outages/reliability?{q}", headers=auth["operator"]).json()
    ix, tot = r["indices"], r["totals"]
    # N = 4 consumers.  Outage A: 1 consumer × 30 min.  Outage B: 2 consumers (DT-0003, DT-0004) × 60 min.
    assert r["consumers_served"] == 4 and tot["customers_interrupted"] == 3 and tot["customer_minutes_lost"] == 150.0 and tot["outages"] == 2
    assert ix["saifi"] == 0.75 and ix["saidi_min"] == 37.5 and ix["caidi_min"] == 50.0 and ix["mttr_min"] == 45.0
    period = r["period"]["minutes"]
    assert abs(ix["asai_pct"] - (1 - 150 / (4 * period)) * 100) < 1e-2
    assert [f["feeder_id"] for f in r["worst_feeders"]] == ["FDR-SS01-02", "FDR-SS01-01"] and r["worst_feeders"][0]["customer_minutes"] == 120.0
    assert sum(d["outages"] for d in r["by_day"]) >= 2
    # IEEE-1366 style exclusion of short interruptions
    r2 = client.get(f"{API}/outages/reliability?{q}&min_duration_min=45", headers=auth["operator"]).json()
    assert r2["indices"]["saifi"] == 0.5 and r2["indices"]["saidi_min"] == 30.0
    # feeder filter
    r3 = client.get(f"{API}/outages/reliability?{q}&feeder_id=FDR-SS01-01", headers=auth["operator"]).json()
    assert r3["consumers_served"] == 2 and r3["totals"]["customer_minutes_lost"] == 30.0 and r3["indices"]["saidi_min"] == 15.0
    # an outage still running counts up to "now"
    db = SessionLocal()
    try:
        osvc.create_outage(db, root_asset_id="DT-0004", started_at=datetime.now(timezone.utc) - timedelta(minutes=60), fault_type="supply_loss")
    finally:
        db.close()
    r4 = client.get(f"{API}/outages/reliability?{q}", headers=auth["operator"]).json()
    assert abs(r4["totals"]["customer_minutes_lost"] - 210.0) < 0.5 and abs(r4["indices"]["saidi_min"] - 52.5) < 0.2


def test_fault_analytics_ranks_feeders_and_flags_repeat_offenders(client, auth, net):
    from app.core.db import SessionLocal
    from app.modules.outages import service as osvc

    t0 = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(hours=10)
    db = SessionLocal()
    try:
        for i, (root, ftype, mins) in enumerate([("DT-0001", "supply_loss", 20), ("DT-0002", "supply_loss", 40), ("DT-0001", "transformer_failure", 60), ("DT-0003", "supply_loss", 10)]):
            o, _ = osvc.create_outage(db, root_asset_id=root, started_at=t0 + timedelta(hours=i * 2), fault_type=ftype)
            osvc.finalize(db, o, t0 + timedelta(hours=i * 2, minutes=mins), "manual")
    finally:
        db.close()
    r = client.get(f"{API}/outages/faults?range=24h", headers=auth["operator"]).json()
    assert r["total_faults"] == 4 and {x["fault_type"]: x["count"] for x in r["by_fault_type"]} == {"supply_loss": 3, "transformer_failure": 1}
    top = r["faulted_feeders"][0]
    assert top["feeder_id"] == "FDR-SS01-01" and top["faults"] == 3 and top["total_duration_min"] == 120.0 and top["avg_duration_min"] == 40.0
    assert [x["feeder_id"] for x in r["repeat_offenders"]] == ["FDR-SS01-01"]
    rep = client.get(f"{API}/outages/report?range=24h", headers=auth["operator"]).json()
    assert rep["total"] == 4 and rep["reliability"]["indices"]["saidi_min"] is not None and rep["data_class"] == "calculated"


def test_manual_outage_workflow_rbac_and_validation(client, auth, net):
    body = {"asset_id": "DT-0002", "kind": "planned", "cause": "Scheduled maintenance"}
    assert client.post(f"{API}/outages", json=body, headers=auth["management_viewer"]).status_code == 403
    assert client.get(f"{API}/outages", headers=auth["management_viewer"]).status_code == 200
    r = client.post(f"{API}/outages", json=body, headers=auth["operator"])
    assert r.status_code == 201 and r.json()["created"] is True and r.json()["fault_type"] == "planned" and r.json()["source"] == "manual"
    oid = r.json()["id"]
    assert client.post(f"{API}/outages", json=body, headers=auth["operator"]).json()["created"] is False
    assert client.post(f"{API}/outages", json={"asset_id": "NOPE-1"}, headers=auth["operator"]).status_code == 404
    assert client.post(f"{API}/outages", json={"asset_id": "DT-0002", "kind": "weird"}, headers=auth["operator"]).status_code == 422
    r = client.patch(f"{API}/outages/{oid}", json={"crew_status": "dispatched", "crew_note": "Crew 7 en route"}, headers=auth["operator"])
    assert r.status_code == 200 and r.json()["crew_status"] == "dispatched"
    assert client.patch(f"{API}/outages/{oid}", json={"crew_status": "flying"}, headers=auth["operator"]).status_code == 422
    assert client.patch(f"{API}/outages/{oid}", json={}, headers=auth["operator"]).status_code == 422
    r = client.post(f"{API}/outages/{oid}/restore", json={"note": "Work completed"}, headers=auth["operator"])
    assert r.status_code == 200 and r.json()["state"] == "restored" and r.json()["restoration_method"] == "manual"
    assert client.post(f"{API}/outages/{oid}/restore", json={}, headers=auth["operator"]).status_code == 409
    assert client.get(f"{API}/outages?state=restored&kind=planned", headers=auth["operator"]).json()["total"] == 1
    assert client.get(f"{API}/outages?state=active", headers=auth["operator"]).json()["total"] == 0
    assert client.get(f"{API}/outages/999999", headers=auth["operator"]).status_code == 404
    with __import__("app.core.db", fromlist=["get_engine"]).get_engine().connect() as c:
        acts = {r[0] for r in c.execute(text("SELECT action FROM audit_log WHERE entity_type='outage'"))}
    assert {"outage.start", "outage.update", "outage.restore"} <= acts


def test_outage_events_from_external_systems_via_the_bus(client, auth, net):
    bus.publish("source.event", {"source": "SIM-OMS", "event_id": 7, "type": "outage_started", "asset_id": "DT-0003", "ts": NOW.isoformat(), "details": {"cause": "Pole fire"}})
    [o] = outages_in_db()
    assert o.source == "OMS" and o.cause == "Pole fire" and o.root_asset_id == "DT-0003" and o.customers_affected == 1 and o.external_ref == "SIM-OMS:event:7"
    bus.publish("source.event", {"source": "SIM-OMS", "event_id": 8, "type": "outage_restored", "asset_id": "DT-0003", "ts": (NOW + timedelta(minutes=12)).isoformat()})
    o = outages_in_db()[0]
    assert o.state == "restored" and abs(o.duration_min - 12.0) < 0.05
    bus.publish("source.event", {"type": "outage_started", "asset_id": "UNKNOWN-1", "ts": NOW.isoformat()})  # unknown asset: logged, never raised
    assert len(outages_in_db()) == 1


def test_outage_visibility_follows_org_scope(client, auth, net):
    from app.core.db import get_engine
    from app.core.deps import clear_principal_cache, clear_scope_cache
    from app.modules.outages import service as osvc
    from app.core.db import SessionLocal

    db = SessionLocal()
    o, _ = osvc.create_outage(db, root_asset_id="DT-0001")
    db.close()
    with get_engine().begin() as c:
        c.execute(text("UPDATE users SET scope_org_unit_id=(SELECT id FROM org_units WHERE unit_id='Z2-C1-D1-S1') WHERE username='operator'"))
    clear_principal_cache()
    clear_scope_cache()
    try:
        assert client.get(f"{API}/outages", headers=auth["operator"]).json()["total"] == 0
        assert client.get(f"{API}/outages/{o.id}", headers=auth["operator"]).status_code == 404
        assert client.get(f"{API}/outages/active", headers=auth["operator"]).json()["items"] == []
    finally:
        with get_engine().begin() as c:
            c.execute(text("UPDATE users SET scope_org_unit_id=NULL WHERE username='operator'"))
        clear_principal_cache()
        clear_scope_cache()
