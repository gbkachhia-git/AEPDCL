"""Reconciliation of assets deleted at the source + resumable/configurable backfill."""
from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.core.bus import bus
from app.core.db import session_scope
from app.models.assets import Asset, AssetConnection
from app.models.security import AuditLog
from app.models.telemetry import Telemetry
from app.modules.ingestion import backfill as bf
from app.modules.integration import sync
from app.modules.telemetry import repository as repo
from app.modules.integration.runtime import runtime


@pytest.fixture()
def source(synced, monkeypatch):
    """A mocked GIS source whose content the test controls (starts as the real simulator payload)."""
    c = runtime.sim_client()
    full = sync.build_gis_payload(c)
    box = {"payload": full}
    monkeypatch.setattr(sync, "build_gis_payload", lambda client: copy.deepcopy(box["payload"]))
    yield c, full, box
    box["payload"] = full  # always leave the registry reinstated for later tests
    with session_scope() as s:
        sync.sync_gis(s, c, by="pytest-restore")
    c.close()


def run(c):
    with session_scope() as s:
        return sync.sync_gis(s, c, by="pytest-reconcile")


def drop(full, asset_id):
    p = copy.deepcopy(full)
    p["assets"] = [a for a in p["assets"] if a["asset_id"] != asset_id]
    p["connections"] = [x for x in p["connections"] if asset_id not in (x["from_asset_id"], x["to_asset_id"])]
    return p


def test_asset_dropped_at_source_is_soft_removed_then_reinstated(client, auth, source, db):
    c, full, box = source
    gone = next(a["asset_id"] for a in full["assets"] if a["asset_id"].startswith("SW-TIE-"))
    with session_scope() as s:  # assets that must never be touched: locally created and from another source system
        s.add_all([Asset(asset_id="LOCAL-KEEP-1", asset_type="distribution_transformer", name="local", status="in_service"),
                   Asset(asset_id="CSV-KEEP-1", asset_type="distribution_transformer", name="csv", status="in_service", source_system="CSV")])
    seen = []
    unsub = bus.subscribe("topology.changed", lambda t, p: seen.append(p))
    box["payload"] = drop(full, gone)
    try:
        res = run(c)
    finally:
        unsub()
    assert res.status in ("ok", "partial") and res.detail["reconciled"]["assets_removed"] == 1 and res.detail["reconciled"]["connections_removed"] >= 2
    assert res.detail["reconciled"]["ids"] == [gone]
    db.expire_all()
    a = db.scalar(select(Asset).where(Asset.asset_id == gone))
    assert a is not None and a.deleted_at is None  # never hard-deleted
    assert a.status == "out_of_service" and a.attrs["removed_at_source"] is True and a.attrs["prev_status"] == "in_service"
    edges = db.scalars(select(AssetConnection).where((AssetConnection.from_asset_id == gone) | (AssetConnection.to_asset_id == gone))).all()
    assert edges and all(e.attrs.get("removed_at_source") and e.state == "open" for e in edges)
    for keep in ("LOCAL-KEEP-1", "CSV-KEEP-1"):
        k = db.scalar(select(Asset).where(Asset.asset_id == keep))
        assert k.status == "in_service" and "removed_at_source" not in (k.attrs or {})
    assert db.scalar(select(AuditLog.id).where(AuditLog.action == "integration.reconcile")) is not None
    assert any(str(x.get("reason", "")).startswith("reconcile:GIS") and gone in x["asset_ids"] for x in seen)
    ov = client.get("/api/v1/integration/overview", headers=auth["operator"]).json()
    assert ov["registry"]["removed_at_source"] >= 1 and ov["registry"]["connections_removed_at_source"] >= 2
    # idempotent: syncing again does not re-report it
    again = run(c)
    assert again.detail["reconciled"]["assets_removed"] == 0
    # source reports it again → reinstated automatically
    box["payload"] = full
    back = run(c)
    assert back.detail["reconciled"]["reinstated"] == 1
    db.expire_all()
    a = db.scalar(select(Asset).where(Asset.asset_id == gone))
    assert a.status == "in_service" and "removed_at_source" not in (a.attrs or {})
    edges = db.scalars(select(AssetConnection).where((AssetConnection.from_asset_id == gone) | (AssetConnection.to_asset_id == gone))).all()
    assert all(not e.attrs.get("removed_at_source") for e in edges)


def test_partial_source_answer_never_triggers_mass_removal(client, source, db):
    c, full, box = source
    p = copy.deepcopy(full)
    p["assets"] = p["assets"][: max(5, len(p["assets"]) // 10)]  # only ~10 % of the network
    p["connections"] = []
    box["payload"] = p
    res = run(c)
    rec = res.detail["reconciled"]
    assert rec["skipped"] and "partial" in rec["skipped"] and rec["assets_removed"] == 0
    db.expire_all()
    assert not db.scalars(select(Asset.asset_id).where(Asset.attrs["removed_at_source"].as_boolean().is_(True))).all()


def test_chunk_complete_supports_resume(client, db):
    a = datetime(2025, 1, 1, tzinfo=timezone.utc)
    b = a + timedelta(hours=1)  # 4 slots of 15 min
    rows = [{"asset_id": f"RS-{i}", "ts": a + timedelta(minutes=15 * k), "asset_type": "feeder", "p_kw": 1.0} for i in range(3) for k in range(4)]
    with session_scope() as s:
        assert not bf.chunk_complete(s, ("feeder",), a, b, 3, 15)  # nothing stored yet
        repo.bulk_insert(s, [repo.normalize_message({"asset_id": r["asset_id"], "ts": r["ts"], "asset_type": "feeder", "values": {"p_kw": 1.0}}) for r in rows], commit=False)
        assert bf.chunk_complete(s, ("feeder",), a, b, 3, 15)
        assert not bf.chunk_complete(s, ("feeder",), a, b, 4, 15)  # a 4th asset is missing → chunk incomplete → re-fetched
        assert not bf.chunk_complete(s, ("feeder",), a, b, 0, 15)  # unknown asset count never skips


def test_backfill_defaults_and_bulk_insert_chunk(client, auth):
    assert repo._INSERT_CHUNK <= 1000  # psycopg3 65 535-parameter limit on wide telemetry rows (DASH fix must stay)
    items = client.get("/api/v1/settings", params={"category": "integration"}, headers=auth["sysadmin"]).json()
    by = {(i.get("key")): i for i in (items["items"] if isinstance(items, dict) and "items" in items else items)}
    assert by["integration.backfill_days"]["value"] == 14 and by["integration.backfill_meter_hours"]["value"] == 72
    assert "integration.backfill.days" not in by
