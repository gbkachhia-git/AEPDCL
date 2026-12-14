"""Asset registry: CRUD, history, soft-delete rules, search, GeoJSON/bbox, org scoping, bulk upsert idempotency, maintenance."""
from __future__ import annotations

import copy

import pytest

from tests.factories import load_sample_network, sample_network

API = "/api/v1"


@pytest.fixture()
def net(client, auth, clean_network):
    return load_sample_network(client, auth["sysadmin"])


def test_bulk_upsert_loads_network_and_is_idempotent(client, auth, clean_network):
    payload = sample_network()
    first = client.post(f"{API}/assets/bulk-upsert", json=payload, headers=auth["sysadmin"]).json()
    n_assets = len(payload["assets"])
    assert first["assets"]["inserted"] == n_assets and first["assets"]["errors"] == []
    assert first["connections"]["inserted"] == len(payload["connections"]) and first["connections"]["errors"] == []
    assert first["consumers"]["inserted"] == 4 and first["org_units"]["inserted"] == 10
    # same payload again: nothing inserted, everything skipped, no duplicates
    second = client.post(f"{API}/assets/bulk-upsert", json=payload, headers=auth["sysadmin"]).json()
    assert second["assets"]["inserted"] == 0 and second["assets"]["updated"] == 0 and second["assets"]["skipped"] == n_assets
    assert second["connections"]["inserted"] == 0 and second["consumers"]["skipped"] == 4
    assert client.get(f"{API}/assets", headers=auth["sysadmin"], params={"page_size": 1}).json()["total"] == n_assets
    # a change is detected as an update, partial payloads merge (absent fields unchanged)
    p3 = {"source_system": "test", "assets": [{"asset_id": "DT-0001", "asset_type": "distribution_transformer", "name": "DT 1 renamed", "rated_kva": 630}]}
    third = client.post(f"{API}/assets/bulk-upsert", json=p3, headers=auth["sysadmin"]).json()
    assert third["assets"]["updated"] == 1
    a = client.get(f"{API}/assets/DT-0001", headers=auth["sysadmin"]).json()
    assert a["name"] == "DT 1 renamed" and a["rated_kva"] == 630 and a["org_unit"] == "Z1-C1-D1-S1" and a["feeder_id"] == "FDR-SS01-01"
    hist = client.get(f"{API}/assets/DT-0001/history", headers=auth["sysadmin"]).json()["items"]
    assert hist[0]["action"] == "bulk_update" and hist[0]["after"]["rated_kva"] == 630


def test_bulk_upsert_reports_per_record_errors(client, auth, clean_network):
    p = {"source_system": "t", "org_units": [{"unit_id": "U1", "name": "U", "level": "zone", "parent_unit_id": None}], "assets": [
        {"asset_id": "OK-1", "asset_type": "feeder", "name": "ok", "org_unit": "U1"},
        {"asset_id": "BAD-TYPE", "asset_type": "toaster", "name": "x"},
        {"asset_id": "BAD-LAT", "asset_type": "feeder", "name": "x", "lat": 123},
        {"asset_id": "BAD-ORG", "asset_type": "feeder", "name": "x", "org_unit": "NOPE"},
        {"asset_id": "OK-1", "asset_type": "feeder", "name": "dup in batch"},
        {"asset_id": "SW-BAD", "asset_type": "feeder", "name": "x", "switch_state": "open"},
    ], "connections": [{"from_asset_id": "OK-1", "to_asset_id": "MISSING", "connection_type": "feeds"}]}
    r = client.post(f"{API}/assets/bulk-upsert", json=p, headers=auth["sysadmin"]).json()
    assert r["assets"]["inserted"] == 1 and len(r["assets"]["errors"]) == 5
    assert r["connections"]["errors"] and "unknown endpoint" in r["connections"]["errors"][0]["error"]
    assert client.get(f"{API}/assets/OK-1", headers=auth["sysadmin"]).status_code == 200
    assert client.get(f"{API}/assets/BAD-TYPE", headers=auth["sysadmin"]).status_code == 404


def test_bulk_upsert_dry_run_writes_nothing(client, auth, clean_network):
    p = sample_network()
    p["dry_run"] = True
    r = client.post(f"{API}/assets/bulk-upsert", json=p, headers=auth["sysadmin"]).json()
    assert r["dry_run"] is True and r["assets"]["inserted"] == len(p["assets"])
    assert client.get(f"{API}/assets", headers=auth["sysadmin"]).json()["total"] == 0


def test_asset_crud_lifecycle_with_history_and_audit(client, auth, net):
    body = {"asset_id": "CAP-SS01-1", "asset_type": "capacitor_bank", "name": "Cap bank 1", "org_unit": "Z1-C1-D1-S1", "substation_id": "SS01",
            "voltage_kv": 11, "rated_kva": 1200, "lat": 23.03, "lon": 72.58, "attrs": {"address": "Navrangpura substation yard"}}
    r = client.post(f"{API}/assets", json=body, headers=auth["engineer"])
    assert r.status_code == 201, r.text
    a = r.json()
    assert a["status"] == "in_service" and a["container_id"] == "SS01" and a["health_status"] == "unknown"
    assert client.post(f"{API}/assets", json=body, headers=auth["engineer"]).status_code == 409
    # update: partial, tracked as a diff
    r = client.put(f"{API}/assets/CAP-SS01-1", json={"rated_kva": 1500, "health_score": 72}, headers=auth["engineer"])
    assert r.status_code == 200 and r.json()["rated_kva"] == 1500 and r.json()["health_status"] == "fair"
    assert client.put(f"{API}/assets/CAP-SS01-1", json={"asset_type": "feeder"}, headers=auth["engineer"]).status_code == 422  # immutable
    assert client.put(f"{API}/assets/CAP-SS01-1", json={"lat": 999}, headers=auth["engineer"]).status_code == 422
    h = client.get(f"{API}/assets/CAP-SS01-1/history", headers=auth["engineer"]).json()["items"]
    assert [x["action"] for x in h] == ["update", "create"]
    assert h[0]["before"] == {"rated_kva": 1200, "health_score": None} and h[0]["after"] == {"rated_kva": 1500, "health_score": 72}
    assert h[0]["actor"] == "engineer"
    # audit
    rows = client.get(f"{API}/admin/audit", headers=auth["sysadmin"], params={"entity_type": "asset", "entity_id": "CAP-SS01-1"}).json()["items"]
    assert {x["action"] for x in rows} == {"asset.create", "asset.update"}
    # engineer cannot delete (no assets:delete); asset manager can
    assert client.delete(f"{API}/assets/CAP-SS01-1", headers=auth["engineer"]).status_code == 403
    d = client.delete(f"{API}/assets/CAP-SS01-1", headers=auth["assetmgr"])
    assert d.status_code == 200
    assert client.get(f"{API}/assets/CAP-SS01-1", headers=auth["sysadmin"]).status_code == 404
    # re-creating a soft-deleted id revives it (history preserved)
    assert client.post(f"{API}/assets", json=body, headers=auth["engineer"]).status_code == 201
    acts = [x["action"] for x in client.get(f"{API}/assets/CAP-SS01-1/history", headers=auth["sysadmin"]).json()["items"]]
    assert acts[:2] == ["revive", "delete"]


def test_delete_blocked_by_dependents_unless_forced(client, auth, net):
    r = client.delete(f"{API}/assets/FDR-SS01-01", headers=auth["assetmgr"])
    assert r.status_code == 409 and r.json()["error"]["code"] == "asset_has_dependents"
    det = r.json()["error"]["details"]
    assert det["children"] == 2 + 0 and det["downstream_connections"] >= 2  # DT-0001, DT-0002 (+ tie)
    # force needs admin:config on top of assets:delete
    assert client.delete(f"{API}/assets/FDR-SS01-01", headers=auth["assetmgr"], params={"force": True}).status_code == 403
    ok = client.delete(f"{API}/assets/FDR-SS01-01", headers=auth["sysadmin"], params={"force": True})
    assert ok.status_code == 200 and ok.json()["orphaned_children"] == 2 and ok.json()["connections_removed"] >= 3
    # connections are gone, DTs are orphaned (no longer in the feeder's containment), meters remain under their DT
    assert client.get(f"{API}/assets/DT-0001", headers=auth["sysadmin"]).json()["container_id"] is None


def test_leaf_asset_deletes_without_force(client, auth, net):
    assert client.delete(f"{API}/assets/MTR-000004", headers=auth["assetmgr"]).status_code == 200


def test_filters_sorting_pagination(client, auth, net):
    h = auth["sysadmin"]
    dts = client.get(f"{API}/assets", headers=h, params={"type": "distribution_transformer"}).json()
    assert dts["total"] == 4 and all(i["asset_type"] == "distribution_transformer" for i in dts["items"])
    both = client.get(f"{API}/assets", headers=h, params={"type": "feeder,substation"}).json()
    assert both["total"] == 3
    f2 = client.get(f"{API}/assets", headers=h, params={"feeder_id": "FDR-SS01-02", "type": "distribution_transformer"}).json()
    assert {i["asset_id"] for i in f2["items"]} == {"DT-0003", "DT-0004"}
    p = client.get(f"{API}/assets", headers=h, params={"page_size": 3, "page": 2, "sort": "-asset_id"}).json()
    ids = [i["asset_id"] for i in p["items"]]
    assert len(ids) == 3 and ids == sorted(ids, reverse=True) and p["page"] == 2
    z = client.get(f"{API}/assets", headers=h, params={"org_unit": "Z1", "type": "substation"}).json()  # descendant org units included
    assert z["total"] == 1
    assert client.get(f"{API}/assets", headers=h, params={"org_unit": "Z2", "type": "substation"}).json()["total"] == 0
    assert client.get(f"{API}/assets", headers=h, params={"org_unit": "NOPE"}).status_code == 422


def test_search_by_id_name_feeder_substation_and_location(client, auth, net):
    h = auth["operator"]
    s = lambda q, **kw: client.get(f"{API}/assets/search", headers=h, params={"q": q, **kw}).json()["items"]  # noqa: E731
    assert s("DT-0003")[0]["asset_id"] == "DT-0003"                      # exact id ranks first
    assert {i["asset_id"] for i in s("Feeder 02")} >= {"FDR-SS01-02"}      # by name
    assert "DT-0001" in {i["asset_id"] for i in s("FDR-SS01-01")}          # by feeder
    assert len(s("SS01", type="power_transformer")) == 1                   # by substation + type filter
    assert any(i["kind"] == "consumer" for i in s("Consumer 2"))           # consumers are searchable too
    client.put(f"{API}/assets/DT-0001", json={"attrs": {"locality": "Satellite Road, Ahmedabad"}}, headers=auth["engineer"])
    assert [i["asset_id"] for i in s("satellite")] == ["DT-0001"]          # by location text
    assert s("zzzz-nothing") == []


def test_bbox_filter_and_geojson(client, auth, net):
    h = auth["operator"]
    # a box around only the first feeder's area/DT-0001
    box = "72.570,23.020,72.590,23.036"
    r = client.get(f"{API}/assets/geojson", headers=h, params={"bbox": box, "type": "feeder"}).json()
    assert r["type"] == "FeatureCollection"
    ids = {f["properties"]["asset_id"] for f in r["features"]}
    assert "FDR-SS01-01" in ids                                              # LineString intersects the box (portable bbox columns)
    far = client.get(f"{API}/assets/geojson", headers=h, params={"bbox": "10,10,11,11"}).json()
    assert far["features"] == []
    allf = client.get(f"{API}/assets/geojson", headers=h, params={"type": "feeder,distribution_transformer"}).json()
    kinds = {f["geometry"]["type"] for f in allf["features"]}
    assert kinds == {"LineString", "Point"}
    fdr = next(f for f in allf["features"] if f["id"] == "FDR-SS01-01")
    assert fdr["geometry"]["coordinates"][0] == [72.57, 23.02] and "color" not in fdr["properties"]
    assert client.get(f"{API}/assets/geojson", headers=h, params={"bbox": "bad"}).status_code == 422
    # operators hold gis:read/assets:read; the sample network has no telemetry yet -> status 'unknown'
    t = client.get(f"{API}/assets/geojson", headers=h, params={"include_telemetry": True, "type": "feeder"}).json()
    assert all(f["properties"]["status_class"] == "unknown" for f in t["features"])


def test_org_scope_restricts_visibility(client, auth, net):
    sysadmin = auth["sysadmin"]
    # second substation in Z2 (outside the scoped user's subtree)
    client.post(f"{API}/assets", json={"asset_id": "SS02", "asset_type": "substation", "name": "Substation 02", "org_unit": "Z2-C1-D1-S1", "voltage_kv": 33}, headers=sysadmin)
    client.post(f"{API}/admin/users", headers=sysadmin, json={"username": "z1only", "password": "Valid@1234", "roles": ["control_room_operator"], "scope_unit_id": "Z1"})
    tok = client.post(f"{API}/auth/login", json={"username": "z1only", "password": "Valid@1234"}).json()
    assert tok["user"]["scope"] == {"unit_id": "Z1", "level": "zone", "name": "Zone 1"}
    h = {"Authorization": f"Bearer {tok['access_token']}"}
    subs = {i["asset_id"] for i in client.get(f"{API}/assets", headers=h, params={"type": "substation"}).json()["items"]}
    assert subs == {"SS01"}
    assert client.get(f"{API}/assets/SS02", headers=h).status_code == 404          # not 403: no existence leak
    assert client.get(f"{API}/assets/SS02", headers=sysadmin).status_code == 200
    ou = client.get(f"{API}/org-units", headers=h).json()["items"]
    assert {u["unit_id"] for u in ou} == {"Z1", "Z1-C1", "Z1-C1-D1", "Z1-C1-D1-S1"}
    assert client.get(f"{API}/assets/summary", headers=h).json()["by_type"]["substation"] == 1


def test_summary_counts(client, auth, net):
    s = client.get(f"{API}/assets/summary", headers=auth["viewer"]).json()
    assert s["by_type"]["distribution_transformer"] == 4 and s["by_type"]["smart_meter"] == 4 and s["by_type"]["feeder"] == 2
    assert s["capacity_kva"]["distribution_transformer"] == 2000 and s["consumers"] == 4 and s["total"] == len(sample_network()["assets"])


def test_maintenance_crud(client, auth, net):
    r = client.post(f"{API}/assets/DT-0001/maintenance", headers=auth["engineer"], json={"kind": "preventive", "description": "Oil test", "due_date": "2026-12-01"})
    assert r.status_code == 201
    mid = r.json()["id"]
    assert client.get(f"{API}/assets/DT-0001", headers=auth["viewer"]).json()["open_maintenance"] == 1
    done = client.put(f"{API}/maintenance/{mid}", headers=auth["engineer"], json={"status": "completed", "cost": 1200, "performed_by": "Crew A"}).json()
    assert done["status"] == "completed" and done["completed_at"] and done["cost"] == 1200
    assert client.get(f"{API}/assets/DT-0001", headers=auth["viewer"]).json()["open_maintenance"] == 0
    assert client.get(f"{API}/assets/DT-0001/maintenance", headers=auth["viewer"]).json()["total"] == 1
    assert client.get(f"{API}/maintenance", headers=auth["viewer"], params={"status": "completed"}).json()["total"] == 1
    assert client.post(f"{API}/assets/DT-0001/maintenance", headers=auth["viewer"], json={"kind": "x"}).status_code == 403
    assert client.delete(f"{API}/maintenance/{mid}", headers=auth["engineer"]).status_code == 200
    assert client.put(f"{API}/maintenance/{mid}", headers=auth["engineer"], json={"status": "planned"}).status_code == 404
    hist = [x["action"] for x in client.get(f"{API}/assets/DT-0001/history", headers=auth["viewer"]).json()["items"]]
    assert {"maintenance.add", "maintenance.update", "maintenance.delete"} <= set(hist)


def test_org_unit_crud_and_guards(client, auth, net):
    h = auth["sysadmin"]
    assert client.post(f"{API}/org-units", headers=h, json={"unit_id": "Z3", "name": "Zone 3", "level": "zone", "parent_unit_id": "DISCOM-01"}).status_code == 201
    assert client.post(f"{API}/org-units", headers=h, json={"unit_id": "Z3", "name": "dup", "level": "zone"}).status_code == 409
    assert client.post(f"{API}/org-units", headers=h, json={"unit_id": "Zx", "name": "x", "level": "planet"}).status_code == 422
    assert client.put(f"{API}/org-units/Z3", headers=h, json={"parent_unit_id": "Z3"}).status_code == 422   # cannot parent itself
    assert client.put(f"{API}/org-units/Z1", headers=h, json={"parent_unit_id": "Z1-C1"}).status_code == 422  # nor a descendant
    assert client.delete(f"{API}/org-units/Z1", headers=h).status_code == 409                               # in use
    assert client.delete(f"{API}/org-units/Z3", headers=h).status_code == 200


def test_consumers_listing(client, auth, net):
    r = client.get(f"{API}/consumers", headers=auth["viewer"], params={"dt_id": "DT-0001"}).json()
    assert r["total"] == 1 and r["items"][0]["meter_id"] == "MTR-000001"
    assert client.get(f"{API}/consumers/CON-000002", headers=auth["viewer"]).json()["feeder_id"] == "FDR-SS01-01"
    assert client.get(f"{API}/consumers/NOPE", headers=auth["viewer"]).status_code == 404


def test_asset_detail_has_connectivity_and_org_path(client, auth, net):
    d = client.get(f"{API}/assets/DT-0001", headers=auth["viewer"]).json()
    assert [u["asset_id"] for u in d["upstream"]] == ["FDR-SS01-01"] and [x["asset_id"] for x in d["downstream"]] == ["MTR-000001"]
    assert [o["unit_id"] for o in d["org_path"]] == ["DISCOM-01", "R1", "Z1", "Z1-C1", "Z1-C1-D1", "Z1-C1-D1-S1"]
    assert d["contained_counts"] == {"smart_meter": 1} and d["consumer_count"] == 1 and d["latest_telemetry"] is None
