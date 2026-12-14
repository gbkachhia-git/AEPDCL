"""Master-data synchronisation against the REAL simulator (:8001) into the real test database."""
from __future__ import annotations

from collections import Counter

import pytest
from sqlalchemy import func, select

from app.core.db import session_scope
from app.models.assets import Asset, AssetConnection, Consumer, MaintenanceRecord, OrgUnit
from app.modules.assets import connectivity as conn
from app.modules.integration import sync
from app.modules.integration.models import BillingRecord, ExternalOutage, ExternalWorkOrder, IntegrationRun
from app.modules.integration.runtime import runtime


def test_asset_counts_equal_simulator_per_type(synced, sim, db):
    topo = sim.get("/network/topology").json()
    expected = Counter(n["asset_type"] for n in topo["nodes"])
    expected["smart_meter"] = sim.get("/ami/meters", params={"limit": 1}).json()["total"]
    got = Counter(dict(db.execute(select(Asset.asset_type, func.count()).where(Asset.deleted_at.is_(None), Asset.source_system.in_(["GIS", "AMI"])).group_by(Asset.asset_type)).all()))
    for t, n in expected.items():
        assert got[t] == n, f"{t}: simulator={n} db={got[t]}"
    assert sum(expected.values()) == sum(got.values()), got  # no stray asset types (consumers live in the consumers table)


def test_org_hierarchy_levels(synced, db):
    lv = Counter(dict(db.execute(select(OrgUnit.level, func.count()).group_by(OrgUnit.level)).all()))
    assert lv["discom"] == 1 and lv["region"] == 1 and lv["zone"] == 2 and lv["circle"] == 4 and lv["division"] == 8 and lv["subdivision"] == 16
    assert db.scalar(select(func.count()).select_from(Asset).where(Asset.asset_type == "substation", Asset.org_unit_id.is_not(None))) == 10


def test_org_units_mirror_simulator_hierarchy_with_region_parents(synced, sim, db):
    def flat(n, parent, out):
        out[n["unit_id"]] = (n["level"], n["name"], parent)
        for c in n.get("children") or []:
            flat(c, n["unit_id"], out)
        return out

    hier = sim.get("/network/hierarchy").json()
    want = flat(hier, None, {})
    units = {u.id: u for u in db.scalars(select(OrgUnit))}
    got = {u.unit_id: (u.level, u.name, units[u.parent_id].unit_id if u.parent_id in units else None) for u in units.values()}
    assert got == want and len(want) == 32
    assert got["R1"] == ("region", "Pune Region", "DISCOM-01") and got["Z1"][2] == "R1" and got["Z2"][2] == "R1"
    root = next(u for u in units.values() if u.parent_id is None)
    assert root.attrs["level_labels"]["region"] == hier["level_labels"]["region"]


def test_resync_reparents_zones_under_new_region_and_reconcile_removes_nothing(synced, db):
    """A main DB synced BEFORE the Region level existed has zones directly under the DISCOM and no R1: the next sync must create R1,
    move the zones (updates, no duplicates) and must not mark any asset removed."""
    root = db.scalar(select(OrgUnit).where(OrgUnit.parent_id.is_(None)))
    r1 = db.scalar(select(OrgUnit).where(OrgUnit.unit_id == "R1"))
    zones = list(db.scalars(select(OrgUnit).where(OrgUnit.level == "zone")))
    for z in zones:  # emulate the old layout
        z.parent_id = root.id
    db.flush()
    db.delete(r1)
    db.commit()
    assert db.scalar(select(func.count()).select_from(OrgUnit).where(OrgUnit.level == "region")) == 0
    c = runtime.sim_client()
    try:
        with session_scope() as s:
            out = sync.run_master_sync(s, c, ["gis"], by="pytest-region")
    finally:
        c.close()
    assert out["gis"]["status"] in ("ok", "partial"), out
    db.expire_all()
    run = db.scalar(select(IntegrationRun).where(IntegrationRun.triggered_by == "pytest-region", IntegrationRun.connector_key == "sim-gis"))
    ou = run.detail["org_units"]
    assert ou["inserted"] == 1 and ou["updated"] == 2 and ou["errors"] == 0, ou
    assert run.detail["reconciled"]["assets_removed"] == 0 and run.detail["reconciled"]["connections_removed"] == 0, run.detail["reconciled"]
    units = {u.id: u for u in db.scalars(select(OrgUnit))}
    assert len(units) == 32
    assert {u.unit_id: units[u.parent_id].unit_id for u in units.values() if u.level == "zone"} == {"Z1": "R1", "Z2": "R1"}
    assert db.scalar(select(func.count()).select_from(Asset).where(Asset.attrs["removed_at_source"].as_boolean().is_(True))) == 0
    assert db.scalar(select(func.count()).select_from(Asset).where(Asset.asset_type == "substation", Asset.org_unit_id.is_not(None))) == 10


def test_feeder_chain_connectivity_with_conductor_impedance(synced, db):
    c = db.scalar(select(AssetConnection).where(AssetConnection.from_asset_id == "FDR-SS01-01", AssetConnection.to_asset_id == "DT-0001"))
    assert c and c.connection_type == "feeds" and c.length_km and c.length_km > 0
    assert c.r_ohm_per_km and c.x_ohm_per_km and c.conductor_type and c.rated_a  # taken from the feeder's conductor
    # DT -> sectionalising switch -> next DT (line section on the downstream edge)
    a = db.scalar(select(AssetConnection).where(AssetConnection.from_asset_id == "DT-0001", AssetConnection.to_asset_id == "SW-FDR-SS01-01-01"))
    b = db.scalar(select(AssetConnection).where(AssetConnection.from_asset_id == "SW-FDR-SS01-01-01", AssetConnection.to_asset_id == "DT-0002"))
    assert a and b and b.length_km and b.r_ohm_per_km
    down = conn.traverse(db, "FDR-SS01-01", "down")
    ids = {n["asset_id"] for n in down["nodes"]}
    assert {"DT-0001", "DT-0002", "DT-0003", "DT-0004"} <= ids  # whole feeder reachable through closed switches


def test_tie_switches_are_normally_open_and_block_traversal(synced, db):
    ties = db.scalars(select(AssetConnection).where(AssetConnection.connection_type == "tie", (AssetConnection.from_asset_id.like("DT-%") & AssetConnection.to_asset_id.like("SW-TIE-%")) | (AssetConnection.from_asset_id.like("SW-TIE-%") & AssetConnection.to_asset_id.like("DT-%")))).all()
    assert len(ties) == 50  # 25 tie switches x 2 edges
    assert all(t.normally_open and t.state == "open" for t in ties)
    sw = db.scalar(select(Asset).where(Asset.asset_id == "SW-TIE-001"))
    assert sw.switch_state == "open" and sw.attrs.get("normally_open") is True
    down = {n["asset_id"] for n in conn.traverse(db, "FDR-SS01-01", "down")["nodes"]}
    assert "DT-0012" not in down  # the tie (DT-0008 -> DT-0012) is open, so the neighbouring feeder is NOT reachable


def test_der_and_capacitor_edges_follow_rule_matrix(synced, db):
    solar = db.scalar(select(AssetConnection).where(AssetConnection.from_asset_id == "SOL-01"))
    assert solar and solar.connection_type == "der"
    cap = db.scalars(select(AssetConnection).where(AssetConnection.to_asset_id.like("CAP-%"))).first()
    assert cap and cap.connection_type == "feeds"  # busbar -> capacitor_bank


def test_meters_consumers_and_nameplate(synced, sim, db):
    assert db.scalar(select(func.count()).select_from(Consumer).where(Consumer.consumer_id.like("CON-%"))) == sim.get("/billing/consumers", params={"limit": 1}).json()["total"]
    m = db.scalar(select(Asset).where(Asset.asset_id == "MTR-000001"))
    assert m.asset_type == "smart_meter" and m.parent_asset_id == "DT-0001" and m.org_unit_id is not None and m.lat
    assert db.scalar(select(AssetConnection.id).where(AssetConnection.from_asset_id == "DT-0001", AssetConnection.to_asset_id == "MTR-000001", AssetConnection.connection_type == "lt"))
    c = db.scalar(select(Consumer).where(Consumer.consumer_id == "CON-000001"))
    assert c.meter_id == "MTR-000001" and c.dt_id == "DT-0001" and c.connected_load_kw > 0
    ptr = db.scalar(select(Asset).where(Asset.asset_id == "PTR-SS01-1"))
    assert ptr.attrs.get("nameplate", {}).get("manufacturer") and ptr.commissioned_on is not None
    assert db.scalar(select(func.count()).select_from(MaintenanceRecord)) > 50


def test_oms_erp_and_billing_pulled(synced, sim, db):
    assert db.scalar(select(func.count()).select_from(ExternalOutage)) == sim.get("/oms/outages", params={"state": "all", "limit": 1}).json()["total"]
    assert db.scalar(select(func.count()).select_from(ExternalWorkOrder)) == sim.get("/erp/work-orders", params={"limit": 1}).json()["total"]
    c = runtime.sim_client()
    try:
        month = sync._months_to_pull(c)[-1]  # noqa: SLF001
        total = c.get_json("/billing/bills", {"month": month, "limit": 1}).get("total", 0)
        if total == 0:
            pytest.skip("simulator currently reports no billing coverage (history being regenerated) — not an integration defect")
        with session_scope() as s:
            res = sync.pull_bills(s, c)
    finally:
        c.close()
    assert res.status == "ok" and res.ok >= total, res
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(BillingRecord).where(BillingRecord.month == month)) == total
    r = db.scalar(select(BillingRecord).where(BillingRecord.billed_kwh.is_not(None)))
    assert r.metered_kwh is not None  # billed-vs-metered gap is available for commercial-loss analytics


def test_second_sync_is_idempotent(synced, sim, db):
    c = runtime.sim_client()
    try:
        with session_scope() as s:
            out = sync.run_master_sync(s, c, ["gis", "ami", "billing", "assetmgmt"], by="pytest-2nd")
    finally:
        c.close()
    assert all(v["status"] in ("ok", "partial") for k, v in out.items() if isinstance(v, dict)), out
    db.expire_all()
    runs = {r.connector_key: r for r in db.scalars(select(IntegrationRun).where(IntegrationRun.triggered_by == "pytest-2nd", IntegrationRun.kind == "sync_master"))}
    for key in ("sim-gis", "sim-ami"):
        d = runs[key].detail
        for ent in ("assets", "connections"):
            assert d[ent]["inserted"] == 0 and d[ent]["updated"] == 0, f"{key}.{ent}: {d[ent]}"
            assert d[ent]["skipped"] > 0
    assert runs["sim-billing"].detail["consumers"]["inserted"] == 0 and runs["sim-billing"].detail["consumers"]["updated"] == 0
    assert runs["sim-assetmgmt"].detail["assets"]["updated"] == 0 and runs["sim-assetmgmt"].detail["maintenance_added"] == 0
    assert runs["sim-gis"].detail["org_units"]["inserted"] == 0


def test_connector_status_reflects_successful_sync(synced, client, auth):
    r = client.get("/api/v1/integration/connectors", headers=auth["discomadmin"])
    assert r.status_code == 200
    by = {c["key"]: c for c in r.json()["items"]}
    assert by["sim-gis"]["status"] == "connected" and by["sim-gis"]["last_success_at"] and by["sim-gis"]["records_in"] > 0
    assert by["sim-assetmgmt"]["status"] == "connected"
