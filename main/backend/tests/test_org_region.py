"""Region level (DISCOM → Region → Zone → Circle → Division → Sub-division): ingestion, re-parenting of existing zones on re-sync,
tree depth, org filters, user scope at region level, level labels, GIS search, analytics scope and the sync's hierarchy flattening."""
from __future__ import annotations

import copy

from app.modules.integration.sync import _flatten_hierarchy

API = "/api/v1"


def units(region: bool, second_region: bool = False) -> list[dict]:
    """MSEDCL-style placeholder units; with region=False the OLD layout (zones directly under the DISCOM) that a server already holds."""
    zp = "R1" if region else "DISCOM-01"
    u = [{"unit_id": "DISCOM-01", "name": "MSEDCL (synthetic demo)", "level": "discom", "parent_unit_id": None}]
    if region:
        u.append({"unit_id": "R1", "name": "Pune Region", "level": "region", "parent_unit_id": "DISCOM-01"})
    u += [{"unit_id": "Z1", "name": "Pune Zone", "level": "zone", "parent_unit_id": zp},
          {"unit_id": "Z1-C1", "name": "Rastapeth Urban Circle", "level": "circle", "parent_unit_id": "Z1"},
          {"unit_id": "Z1-C1-D1", "name": "Rastapeth Division", "level": "division", "parent_unit_id": "Z1-C1"},
          {"unit_id": "Z1-C1-D1-S1", "name": "Shivajinagar Sub-division", "level": "subdivision", "parent_unit_id": "Z1-C1-D1"}]
    zp2 = "R2" if second_region else zp
    if second_region:
        u.append({"unit_id": "R2", "name": "Kolhapur Region", "level": "region", "parent_unit_id": "DISCOM-01"})
    u += [{"unit_id": "Z2", "name": "Baramati Zone", "level": "zone", "parent_unit_id": zp2},
          {"unit_id": "Z2-C1", "name": "Baramati Circle", "level": "circle", "parent_unit_id": "Z2"},
          {"unit_id": "Z2-C1-D1", "name": "Baramati Division", "level": "division", "parent_unit_id": "Z2-C1"},
          {"unit_id": "Z2-C1-D1-S1", "name": "Baramati Urban Sub-division", "level": "subdivision", "parent_unit_id": "Z2-C1-D1"}]
    return u


def sub(aid: str, org: str, lat: float, lon: float) -> dict:
    return {"asset_id": aid, "asset_type": "substation", "name": f"{aid} Hadapsar 33/11 kV S/S (synthetic)", "org_unit": org, "voltage_kv": 33,
            "lat": lat, "lon": lon, "source_system": "GIS", "external_id": aid, "attrs": {"synthetic": True}}


def put(client, auth, org_units, assets=()):
    r = client.post(f"{API}/assets/bulk-upsert", headers=auth["sysadmin"], json={"org_units": org_units, "assets": list(assets), "source_system": "GIS"})
    assert r.status_code == 200, r.text
    return r.json()


def test_region_ingest_reparent_existing_zones_and_idempotent(client, auth, clean_network):
    old = units(region=False)
    first = put(client, auth, old, [sub("SS01", "Z1-C1-D1-S1", 18.52, 73.85), sub("SS02", "Z2-C1-D1-S1", 18.2, 74.6)])
    assert first["org_units"]["inserted"] == 9 and first["org_units"]["errors"] == []
    assert put(client, auth, old)["org_units"]["skipped"] == 9
    got = {u["unit_id"]: u for u in client.get(f"{API}/org-units", headers=auth["viewer"]).json()["items"]}
    assert got["Z1"]["parent_unit_id"] == "DISCOM-01" and "R1" not in got
    # the new simulator output: R1 appears and the EXISTING zones move under it (update, not duplicate)
    new = units(region=True)
    res = put(client, auth, new)
    assert res["org_units"]["inserted"] == 1 and res["org_units"]["updated"] == 2 and res["org_units"]["skipped"] == 7 and res["org_units"]["errors"] == []
    body = client.get(f"{API}/org-units", headers=auth["viewer"]).json()
    got = {u["unit_id"]: u for u in body["items"]}
    assert len(got) == 10 and got["R1"]["level"] == "region" and got["R1"]["parent_unit_id"] == "DISCOM-01"
    assert got["Z1"]["parent_unit_id"] == "R1" and got["Z2"]["parent_unit_id"] == "R1" and got["Z1"]["name"] == "Pune Zone"
    assert [u["level"] for u in body["items"]][:3] == ["discom", "region", "zone"]          # hierarchy order, not alphabetical
    assert body["level_labels"]["region"] == "Region"
    # idempotent from here on, assets stay where they were
    again = put(client, auth, new)
    assert again["org_units"] == {"inserted": 0, "updated": 0, "skipped": 10, "errors": []}
    assert {i["asset_id"] for i in client.get(f"{API}/assets", headers=auth["viewer"], params={"org_unit": "R1", "type": "substation"}).json()["items"]} == {"SS01", "SS02"}
    # a unit-less parent is still reported, never silently dropped
    bad = put(client, auth, [{"unit_id": "Z9", "name": "Orphan", "level": "zone", "parent_unit_id": "NOPE"}])
    assert bad["org_units"]["errors"] and bad["org_units"]["errors"][0]["error"] == "unknown parent_unit_id"


def test_region_org_filters(client, auth, clean_network):
    put(client, auth, units(region=True, second_region=True), [sub("SS01", "Z1-C1-D1-S1", 18.52, 73.85), sub("SS02", "Z2-C1-D1-S1", 18.2, 74.6)])
    ids = lambda **p: {i["asset_id"] for i in client.get(f"{API}/assets", headers=auth["viewer"], params={"type": "substation", **p}).json()["items"]}  # noqa: E731
    assert ids(org_unit="R1") == {"SS01"} and ids(org_unit="R2") == {"SS02"} and ids(org_unit="DISCOM-01") == {"SS01", "SS02"}
    assert ids(org_unit="Z1") == {"SS01"} and ids(org_unit="Z1-C1-D1-S1") == {"SS01"}
    assert client.get(f"{API}/assets", headers=auth["viewer"], params={"org_unit": "R9"}).status_code == 422
    assert [u["unit_id"] for u in client.get(f"{API}/org-units", headers=auth["viewer"], params={"level": "region"}).json()["items"]] == ["R1", "R2"]
    assert [u["unit_id"] for u in client.get(f"{API}/org-units", headers=auth["viewer"], params={"parent": "R2"}).json()["items"]] == ["Z2"]
    # org-unit CRUD accepts the level; unknown levels are still rejected
    assert client.post(f"{API}/org-units", headers=auth["sysadmin"], json={"unit_id": "R3", "name": "Nashik Region", "level": "region", "parent_unit_id": "DISCOM-01"}).status_code == 201
    assert client.post(f"{API}/org-units", headers=auth["sysadmin"], json={"unit_id": "Rx", "name": "x", "level": "state"}).status_code == 422
    # GIS search: region by name and by ordinal alias → area result with the bbox of everything below it
    for q in ("Pune Region", "Region 1"):
        r = client.get(f"{API}/gis/search", headers=auth["viewer"], params={"q": q}).json()
        orgs = [i for i in r["items"] if i["kind"] == "org_unit"]
        assert orgs and orgs[0]["id"] == "R1" and "(Region)" in orgs[0]["label"], (q, r)


def test_user_scope_at_region_level(client, auth, clean_network):
    put(client, auth, units(region=True, second_region=True), [sub("SS01", "Z1-C1-D1-S1", 18.52, 73.85), sub("SS02", "Z2-C1-D1-S1", 18.2, 74.6)])
    sysadmin = auth["sysadmin"]
    r = client.post(f"{API}/admin/users", headers=sysadmin, json={"username": "r1only", "password": "Valid@1234", "roles": ["control_room_operator"], "scope_unit_id": "R1"})
    assert r.status_code in (200, 201), r.text
    tok = client.post(f"{API}/auth/login", json={"username": "r1only", "password": "Valid@1234"}).json()
    assert tok["user"]["scope"] == {"unit_id": "R1", "level": "region", "name": "Pune Region"}
    h = {"Authorization": f"Bearer {tok['access_token']}"}
    assert {i["asset_id"] for i in client.get(f"{API}/assets", headers=h, params={"type": "substation"}).json()["items"]} == {"SS01"}
    assert client.get(f"{API}/assets/SS02", headers=h).status_code == 404
    assert {u["unit_id"] for u in client.get(f"{API}/org-units", headers=h).json()["items"]} == {"R1", "Z1", "Z1-C1", "Z1-C1-D1", "Z1-C1-D1-S1"}
    tree = client.get(f"{API}/hierarchy/tree", headers=h, params={"depth": 6}).json()["nodes"]
    assert [n["node_id"] for n in tree] == ["R1"] and tree[0]["type"] == "region" and tree[0]["counts"]["substations"] == 1
    for other in ("R2", "Z2"):   # units outside the scope do not exist for this user
        assert client.get(f"{API}/hierarchy/tree", headers=h, params={"root": other, "depth": 0}).status_code == 404
    assert client.get(f"{API}/assets/summary", headers=h).json()["by_type"]["substation"] == 1
    # whole-network operator sees both regions
    assert {i["asset_id"] for i in client.get(f"{API}/assets", headers=sysadmin, params={"type": "substation"}).json()["items"]} == {"SS01", "SS02"}


def test_level_labels_follow_the_simulator(client, auth, clean_network):
    u = units(region=True)
    u[0] = {**u[0], "attrs": {"synthetic": True, "level_labels": {"zone": "Zone (MSEDCL)", "subdivision": "Sub-division"}}}
    put(client, auth, u)
    labels = client.get(f"{API}/org-units", headers=auth["viewer"]).json()["level_labels"]
    assert labels["zone"] == "Zone (MSEDCL)" and labels["region"] == "Region" and labels["circle"] == "Circle"
    assert client.get(f"{API}/hierarchy/tree", headers=auth["viewer"]).json()["level_labels"]["zone"] == "Zone (MSEDCL)"


def test_sync_flattens_simulator_hierarchy_region_first_with_labels():
    hier = {"unit_id": "DISCOM-01", "name": "MSEDCL (synthetic demo)", "level": "discom", "level_labels": {"region": "Region", "zone": "Zone"}, "children": [
        {"unit_id": "R1", "name": "Pune Region", "level": "region", "children": [
            {"unit_id": "Z1", "name": "Pune Zone", "level": "zone", "children": [
                {"unit_id": "Z1-C1", "name": "Rastapeth Urban Circle", "level": "circle", "children": [
                    {"unit_id": "Z1-C1-D1", "name": "Rastapeth Division", "level": "division", "children": [
                        {"unit_id": "Z1-C1-D1-S1", "name": "Shivajinagar Sub-division", "level": "subdivision", "children": [], "substations": []}]}]}]}]}]}
    out: list[dict] = []
    _flatten_hierarchy(copy.deepcopy(hier), None, out, hier["level_labels"])
    assert [(o["unit_id"], o["level"], o["parent_unit_id"]) for o in out] == [
        ("DISCOM-01", "discom", None), ("R1", "region", "DISCOM-01"), ("Z1", "zone", "R1"), ("Z1-C1", "circle", "Z1"),
        ("Z1-C1-D1", "division", "Z1-C1"), ("Z1-C1-D1-S1", "subdivision", "Z1-C1-D1")]
    assert out[0]["attrs"]["level_labels"] == {"region": "Region", "zone": "Zone"} and "level_labels" not in out[1]["attrs"]


def test_analytics_scope_by_region_even_without_region_attr(client, auth, clean_network, db):
    """Substations synced before the Region level existed carry attrs.zone only: the scope falls back to the org tree."""
    put(client, auth, units(region=True, second_region=True), [
        {**sub("SS01", "Z1-C1-D1-S1", 18.52, 73.85), "attrs": {"zone": "Z1", "circle": "Z1-C1"}},                       # no `region` attr
        {**sub("SS02", "Z2-C1-D1-S1", 18.2, 74.6), "attrs": {"region": "R2", "zone": "Z2", "circle": "Z2-C1"}}])
    from app.modules.analytics.network import load_net, scope_assets

    net = load_net(db, None, use_cache=False)
    assert scope_assets(net, "region:R1")["substations"] == ["SS01"] and scope_assets(net, "region:R2")["substations"] == ["SS02"]
    assert scope_assets(net, "zone:Z2")["substations"] == ["SS02"] and scope_assets(net, "circle:Z1-C1")["substations"] == ["SS01"]
    assert scope_assets(net, "region:R1")["name"] == "Pune Region"
    assert net.region("SS01", "region") == ("R1", "Pune Region")
