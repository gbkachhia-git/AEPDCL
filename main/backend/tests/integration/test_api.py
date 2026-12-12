"""Integration Hub HTTP API: RBAC, overview, messages, mappings (+ vendor-payload ingest), routes, CSV import, dead letters."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from app.core.db import session_scope
from app.models.assets import Asset, Consumer
from app.models.telemetry import Telemetry, TelemetryLatest

API = "/api/v1/integration"


# ------------------------------------------------------------------ RBAC
@pytest.mark.parametrize("role,method,path,expected", [
    ("viewer", "GET", "/overview", 403), ("viewer", "GET", "/connectors", 403), ("viewer", "POST", "/outbound/publish", 403),
    ("operator", "GET", "/overview", 200), ("operator", "GET", "/messages", 200), ("operator", "POST", "/outbound/publish", 403),
    ("operator", "POST", "/sync/master", 403), ("operator", "POST", "/connectors/sim-gis/test", 403), ("operator", "PUT", "/routes/1", 403),
    ("engineer", "GET", "/connectors", 200), ("engineer", "POST", "/ingest/ami", 403), ("analyst", "GET", "/overview", 403),
    ("sysadmin", "GET", "/overview", 200), ("discomadmin", "GET", "/routes", 200),
])
def test_rbac_matrix(client, auth, role, method, path, expected):
    kw = {"json": {}} if method in ("POST", "PUT") else {}
    r = client.request(method, API + path, headers=auth[role], **kw)
    assert r.status_code == expected, (role, method, path, r.status_code, r.text[:200])


def test_unauthenticated_is_401(client):
    assert client.get(API + "/overview").status_code == 401


# ------------------------------------------------------------------ overview & messages
def test_overview_shape_is_driven_by_real_state(client, auth, synced):
    o = client.get(API + "/overview", headers=auth["operator"]).json()
    assert o["connectors"]["total"] >= 10 and "by_status" in o["connectors"]
    keys = {c["key"] for c in o["connectors"]["items"]}
    assert {"sim-gis", "sim-scada-mqtt", "sim-scada-rest", "sim-ami", "sim-oms", "sim-billing", "sim-erp", "sim-assetmgmt", "csv-import"} <= keys
    assert set(o["ingestion"]) >= {"received", "stored_rows", "failed", "duplicates", "gaps", "queue_depth", "rate_per_s", "samples"}
    assert o["external_data"]["outages"] >= 0 and o["records"]["pending"] >= 0 and "api_latency_ms" in o
    assert o["outbound"]["total"] >= 0 and "backfill" in o and "mqtt" in o
    assert all("config" not in c for c in o["connectors"]["items"])  # secrets/config never in the dashboard summary


def test_connector_detail_masks_secrets(client, auth, synced):
    H = auth["discomadmin"]
    d = client.get(API + "/connectors/sim-gis", headers=H).json()
    assert d["system"] == "gis" and "sync_master" in d["supports"] and "api_key" not in d["config"]  # seeded connectors use the global (secret) setting
    mk = client.post(API + "/connectors", headers=H, json={"key": "secret-test", "name": "Secret test", "system": "erp", "protocol": "rest",
                                                          "config": {"adapter": "sim_erp", "api_key": "super-secret-value", "base_url": "http://127.0.0.1:1/x"}})
    assert mk.status_code == 201 and mk.json()["config"]["api_key"] == "********"
    got = client.get(API + "/connectors/secret-test", headers=H).json()
    assert got["config"]["api_key"] == "********" and "super-secret" not in str(got)
    # echoing the masked value back must not overwrite the stored secret
    client.put(API + "/connectors/secret-test", headers=H, json={"config": {"api_key": "********", "poll_interval_s": 99}})
    with session_scope() as s:
        from app.modules.integration.models import IntegrationConnector as IC

        assert s.scalar(select(IC.config).where(IC.key == "secret-test"))["api_key"] == "super-secret-value"
    assert client.delete(API + "/connectors/secret-test", headers=H).status_code == 204
    assert client.get(API + "/connectors/nope", headers=H).status_code == 404


def test_outbound_publish_endpoint_and_message_log(client, auth, sim, synced):
    H = auth["discomadmin"]
    bad = client.post(API + "/outbound/publish", json={"kind": "nonsense", "title": "xxx"}, headers=H)
    assert bad.status_code == 422
    assert client.post(API + "/outbound/publish", json={"kind": "alert", "severity": "high", "title": "t", "targets": ["MARS"]}, headers=H).status_code == 422
    r = client.post(API + "/outbound/publish", headers=H, json={"kind": "alert", "severity": "high", "asset_id": "DT-0002", "asset_type": "distribution_transformer",
                                                                "title": "API publish test (pytest)", "summary": "from the UI test publisher", "targets": ["SCADA", "GIS"]})
    assert r.status_code == 200
    j = r.json()
    assert j["all_acked"] is True and {x["target_system"] for x in j["results"]} == {"SCADA", "GIS"}
    log = client.get(API + "/messages", params={"direction": "outbound", "q": "API publish test"}, headers=H).json()
    assert log["total"] >= 2
    detail = client.get(f"{API}/messages/{log['items'][0]['id']}", headers=H).json()
    assert detail["checksum_match"] is True and detail["verified"] is True and detail["response_body"]["ack"] is True
    assert detail["request_body"]["approved_by"] == "discomadmin" and detail["attempt_log"][0]["status"] == "acked"
    for x in j["results"]:
        assert sim.get(f"/integration/received/{x['receipt_id']}").status_code == 200
    # filters
    assert client.get(API + "/messages", params={"direction": "outbound", "system": "gis", "status": "acked", "verified": "true"}, headers=H).json()["total"] >= 1
    assert client.get(API + "/messages", params={"direction": "inbound", "status": "acked"}, headers=H).json()["total"] == 0
    # audit trail
    aud = client.get("/api/v1/admin/audit", params={"action": "integration.outbound.publish"}, headers=auth["sysadmin"]).json()
    assert aud["total"] >= 1


def test_retry_acked_message_is_rejected(client, auth, synced):
    H = auth["discomadmin"]
    acked = client.get(API + "/messages", params={"status": "acked", "direction": "outbound"}, headers=H).json()["items"]
    if not acked:
        pytest.skip("no acked message yet")
    assert client.post(f"{API}/messages/{acked[0]['id']}/retry", headers=H).status_code == 409


# ------------------------------------------------------------------ mappings + generic JSON ingest
def test_mapping_crud_validation_and_test_endpoint(client, auth):
    H = auth["discomadmin"]
    meta = client.get(API + "/mappings/meta", headers=H).json()
    assert "unit" in meta["transforms"] and "w_to_kw" in meta["unit_conversions"]
    bad = client.post(API + "/mappings", headers=H, json={"name": "x", "source_field": "a", "target_field": "b", "transform": "unit", "params": {"conversion": "zzz"}})
    assert bad.status_code == 422
    mk = client.post(API + "/mappings", headers=H, json={"name": "temp F→C (pytest)", "connector_key": "pytest-conn", "entity": "telemetry", "source_field": "temp_f",
                                                         "target_field": "values.temp_c", "transform": "unit", "params": {"conversion": "f_to_c"}})
    assert mk.status_code == 201
    mid = mk.json()["id"]
    t = client.post(API + "/mappings/test", headers=H, json={"entity": "telemetry", "connector_key": "pytest-conn",
                                                              "sample": {"asset_id": "T1", "ts": "2026-11-01T00:00:00Z", "temp_f": 212}}).json()
    assert t["rules_applied"] == 1 and t["output"]["values"]["temp_c"] == pytest.approx(100.0) and t["valid"] is True
    adhoc = client.post(API + "/mappings/test", headers=H, json={"entity": "telemetry", "sample": {"w": 2500},
                                                                 "rules": [{"name": "r", "source_field": "w", "target_field": "values.p_kw", "transform": "unit", "params": {"conversion": "w_to_kw"}}]}).json()
    assert adhoc["output"]["values"]["p_kw"] == pytest.approx(2.5)
    upd = client.put(f"{API}/mappings/{mid}", headers=H, json={"name": "renamed", "connector_key": "pytest-conn", "entity": "telemetry", "source_field": "temp_f",
                                                               "target_field": "values.temp_c", "transform": "scale", "params": {"factor": 1}, "enabled": False})
    assert upd.status_code == 200 and upd.json()["enabled"] is False
    assert client.delete(f"{API}/mappings/{mid}", headers=H).status_code == 204
    assert client.delete(f"{API}/mappings/{mid}", headers=H).status_code == 404


def test_generic_json_ingest_applies_vendor_mapping_and_stores_telemetry(client, auth, db, synced):
    H = auth["discomadmin"]
    recs = [{"meter_id": "MTR-000001", "read_time": "2026-11-01T10:00:00+05:30", "demand_w": 4200, "volts_ll": 415, "register_wh": 1_250_000, "pf": 0.97},
            {"meter_id": "MTR-000002", "read_time": 1_793_000_000, "demand_w": 1100, "volts_ll": 412, "register_wh": 830_000, "pf": 1.4},  # pf clamped
            {"read_time": "2026-11-01T10:00:00Z", "demand_w": 5}]  # no meter id → rejected
    r = client.post(API + "/ingest/ami", headers=H, json={"entity": "telemetry", "connector": "generic-ami", "records": recs})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["accepted"] == 2 and j["rejected"] == 1 and j["errors"][0]["index"] == 2 and j["stored_rows"] == 2
    row = db.scalar(select(Telemetry).where(Telemetry.asset_id == "MTR-000001", Telemetry.ts == datetime(2026, 11, 1, 4, 30, tzinfo=timezone.utc)))
    assert row is not None and row.p_kw == pytest.approx(4.2) and row.v_ll_kv == pytest.approx(0.415) and row.energy_kwh == pytest.approx(1250.0)
    assert row.asset_type == "smart_meter" and row.pf == pytest.approx(0.97)
    r2 = db.scalar(select(Telemetry).where(Telemetry.asset_id == "MTR-000002"))
    assert r2.pf == 1.0  # clamp transform
    log = client.get(API + "/messages", params={"direction": "inbound", "system": "ami"}, headers=H).json()
    assert log["total"] >= 1 and log["items"][0]["status"] == "received"
    dl = client.get(API + "/dead-letters", params={"entity": "telemetry"}, headers=H).json()
    assert any("required source field" in d["reason"] or "meter_id" in d["reason"] for d in dl["items"])


def test_generic_ingest_validation(client, auth):
    H = auth["discomadmin"]
    assert client.post(API + "/ingest/mars", headers=H, json={"entity": "telemetry", "records": [{"a": 1}]}).status_code == 422
    assert client.post(API + "/ingest/scada", headers=H, json={"entity": "weird", "records": [{"a": 1}]}).status_code == 422
    assert client.post(API + "/ingest/scada", headers=H, json={"entity": "telemetry", "records": []}).status_code == 422


# ------------------------------------------------------------------ routes
def test_routes_crud_and_validation(client, auth):
    H = auth["discomadmin"]
    assert client.post(API + "/routes", headers=H, json={"name": "x", "kind": "bogus", "target_system": "SCADA"}).status_code == 422
    assert client.post(API + "/routes", headers=H, json={"name": "x", "kind": "alert", "target_system": "MARS"}).status_code == 422
    mk = client.post(API + "/routes", headers=H, json={"name": "pytest route", "kind": "asset_health", "min_severity": "high", "target_system": "scada", "protocol": "both"})
    assert mk.status_code == 201 and mk.json()["target_system"] == "SCADA"
    rid = mk.json()["id"]
    assert client.put(f"{API}/routes/{rid}", headers=H, json={"name": "pytest route", "kind": "asset_health", "min_severity": "low", "target_system": "OMS", "enabled": False}).json()["enabled"] is False
    assert client.delete(f"{API}/routes/{rid}", headers=H).status_code == 204
    lst = client.get(API + "/routes", headers=H).json()
    assert lst["total"] >= 19 and "SCADA" in lst["target_systems"]


# ------------------------------------------------------------------ CSV import
ASSET_CSV = """ID,Type,Name,kV,kVA,Latitude,Longitude,Feeder
CSV-DT-1,distribution_transformer,CSV DT One,11,200,23.01,72.55,FDR-X
CSV-DT-2,distribution_transformer,CSV DT Two,11,315,23.02,72.56,FDR-X
CSV-BAD-1,not_a_type,Bad Type,11,100,23.0,72.5,FDR-X
CSV-BAD-2,distribution_transformer,,11,100,23.0,72.5,FDR-X
CSV-BAD-3,distribution_transformer,Bad Lat,11,100,123.0,72.5,FDR-X
CSV-BAD-4,distribution_transformer,Bad Num,eleven,100,23.0,72.5,FDR-X
"""


def test_csv_preview_suggests_mapping_and_reports_row_errors(client, auth):
    H = auth["discomadmin"]
    r = client.post(API + "/import/csv/preview", headers=H, data={"entity": "assets"}, files={"file": ("assets.csv", ASSET_CSV, "text/csv")})
    assert r.status_code == 200, r.text
    j = r.json()
    sm = j["suggested_mapping"]
    assert sm["asset_id"] == "ID" and sm["asset_type"] == "Type" and sm["voltage_kv"] == "kV" and sm["lat"] == "Latitude" and sm["feeder_id"] == "Feeder"
    assert j["total_rows"] == 6 and j["validation"]["valid"] == 2 and j["validation"]["invalid"] == 4
    lines = {e["line"] for e in j["validation"]["errors"]}
    assert lines == {4, 5, 6, 7}  # header is line 1
    assert sm["name"] == "Name" and j["missing_required"] == []


def test_csv_import_creates_good_rows_and_quarantines_bad_ones(client, auth, db):
    H = auth["discomadmin"]
    r = client.post(API + "/import/csv", headers=H, data={"entity": "assets"}, files={"file": ("assets.csv", ASSET_CSV, "text/csv")})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["rows"] == 6 and j["valid"] == 2 and j["quarantined"] == 4
    assert db.scalar(select(Asset.name).where(Asset.asset_id == "CSV-DT-2")) == "CSV DT Two" and db.scalar(select(Asset.rated_kva).where(Asset.asset_id == "CSV-DT-1")) == 200
    assert db.scalar(select(Asset.id).where(Asset.asset_id == "CSV-BAD-1")) is None
    dl = client.get(API + "/dead-letters", params={"entity": "csv:assets"}, headers=H).json()
    assert dl["total"] >= 4 and dl["items"][0]["payload"]["line"] and dl["items"][0]["payload"]["file"] == "assets.csv"
    # idempotent re-import: nothing duplicated
    j2 = client.post(API + "/import/csv", headers=H, data={"entity": "assets"}, files={"file": ("assets.csv", ASSET_CSV, "text/csv")}).json()
    assert j2["bulk"]["assets"]["inserted"] == 0 and j2["bulk"]["assets"]["skipped"] == 2


def test_csv_import_with_transform_mapping_and_dry_run(client, auth, db):
    H = auth["discomadmin"]
    csvtxt = "meter,time,watts\nMTR-000003,2026-11-02T10:00:00Z,3500\nMTR-000004,2026-11-02T10:00:00Z,oops\n"
    import json as _j

    mapping = {"asset_id": "meter", "ts": "time", "p_kw": {"column": "watts", "transform": "unit", "params": {"conversion": "w_to_kw"}}}
    dry = client.post(API + "/import/csv", headers=H, data={"entity": "telemetry", "mapping": _j.dumps(mapping), "dry_run": "true"},
                      files={"file": ("t.csv", csvtxt, "text/csv")}).json()
    assert dry["dry_run"] is True and dry["valid"] == 1 and dry["quarantined"] == 1
    assert db.scalar(select(Telemetry.asset_id).where(Telemetry.asset_id == "MTR-000003")) is None  # dry run wrote nothing
    real = client.post(API + "/import/csv", headers=H, data={"entity": "telemetry", "mapping": _j.dumps(mapping)}, files={"file": ("t.csv", csvtxt, "text/csv")}).json()
    assert real["stored_rows"] == 1
    db.expire_all()
    assert db.scalar(select(Telemetry.p_kw).where(Telemetry.asset_id == "MTR-000003")) == pytest.approx(3.5)


def test_csv_consumers_and_errors(client, auth, db):
    H = auth["discomadmin"]
    txt = "consumer_id,name,category,connected_load_kw,dt_id\nCSV-C-1,Shop A,commercial,12.5,DT-0001\n,Missing id,x,1,DT-0001\n"
    j = client.post(API + "/import/csv", headers=H, data={"entity": "consumers"}, files={"file": ("c.csv", txt, "text/csv")}).json()
    assert j["valid"] == 1 and j["quarantined"] == 1
    assert db.scalar(select(Consumer.connected_load_kw).where(Consumer.consumer_id == "CSV-C-1")) == 12.5
    no_req = client.post(API + "/import/csv", headers=H, data={"entity": "assets", "mapping": '{"asset_id":"id"}'}, files={"file": ("a.csv", "id\nX1\n", "text/csv")})
    assert no_req.status_code == 422 and "missing required" in no_req.text
    assert client.post(API + "/import/csv/preview", headers=H, data={"entity": "planets"}, files={"file": ("a.csv", "a\n1\n", "text/csv")}).status_code == 422
    assert client.get(API + "/import/csv/template/assets", headers=H).text.startswith("asset_id,asset_type,name")


# ------------------------------------------------------------------ dead letters
def test_dead_letter_replay_and_discard(client, auth, db):
    H = auth["discomadmin"]
    from app.modules.integration.models import IntegrationDeadLetter

    with session_scope() as s:
        a = IntegrationDeadLetter(connector_key="pytest", system="scada", entity="telemetry", reason="seed replayable",
                                  payload={"msg_id": "dl-replay-1", "ts": "2026-11-02T00:00:00Z", "asset_id": "DL-ASSET", "asset_type": "feeder", "values": {"p_kw": 7.0}})
        b = IntegrationDeadLetter(connector_key="pytest", system="scada", entity="telemetry", reason="seed discardable", payload={"junk": True})
        c = IntegrationDeadLetter(connector_key="pytest", system="csv", entity="csv:assets", reason="needs a human", payload={"line": 3})
        s.add_all([a, b, c])
        s.flush()
        ia, ib, ic = a.id, b.id, c.id
    r = client.post(f"{API}/dead-letters/{ia}/replay", headers=H).json()
    assert r["replayed"] is True and r["status"] == "replayed"
    assert db.scalar(select(Telemetry.p_kw).where(Telemetry.asset_id == "DL-ASSET")) == 7.0
    assert client.post(f"{API}/dead-letters/{ia}/replay", headers=H).status_code == 409  # already resolved
    rc = client.post(f"{API}/dead-letters/{ic}/replay", headers=H).json()
    assert rc["replayed"] is False and "cannot be replayed" in rc["error"]
    assert client.post(f"{API}/dead-letters/{ib}/discard", headers=H).json()["status"] == "discarded"
    open_ids = {d["id"] for d in client.get(API + "/dead-letters", headers=H).json()["items"]}
    assert ib not in open_ids and ia not in open_ids and ic in open_ids
