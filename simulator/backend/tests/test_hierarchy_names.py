"""MSEDCL-style hierarchy (DISCOM > Region > Zone > Circle > Division > Sub-division > Substation) and the editable names file."""
from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path

import pytest

from app.network import naming
from app.network.generator import build_network

from tests.conftest import API, KEY

BASELINE = json.loads((Path(__file__).parent / "data" / "baseline_ids_v1.json").read_text(encoding="utf-8"))
SMALL = {"substations": 4, "zones": 4, "circles": 4, "divisions": 4, "feeders": 8, "distribution_transformers": 16, "meters": 64, "consumers": 64,
         "solar": 1, "bess": 1}
LEVEL_ORDER = ["discom", "region", "zone", "circle", "division", "subdivision"]


@pytest.fixture(scope="module")
def default_bundle():
    return build_network()


def _org(bundle):
    return {o["unit_id"]: o for o in bundle["org"]}


def _write(tmp_path, doc, name="names.json"):
    p = tmp_path / name
    p.write_text(doc if isinstance(doc, str) else json.dumps(doc), encoding="utf-8")
    return p


# ---------------------------------------------------------------------------------------------- structure
def test_region_level_present_with_correct_parents(default_bundle):
    org = _org(default_bundle)
    by_level: dict[str, list[dict]] = {}
    for o in org.values():
        by_level.setdefault(o["level"], []).append(o)
    assert {k: len(v) for k, v in by_level.items()} == {"discom": 1, "region": 1, "zone": 2, "circle": 4, "division": 8, "subdivision": 16}
    assert org["DISCOM-01"]["parent_id"] is None
    assert org["R1"]["parent_id"] == "DISCOM-01"
    for z in by_level["zone"]:
        assert z["parent_id"] == "R1"                      # zones hang below the region, no longer below the DISCOM
    for lvl, parent_lvl in zip(LEVEL_ORDER[3:], LEVEL_ORDER[2:]):
        for o in by_level[lvl]:
            assert org[o["parent_id"]]["level"] == parent_lvl, o
    # substations are owned by sub-divisions and carry the region in their attrs
    subs = [a for a in default_bundle["assets"] if a["asset_type"] == "substation"]
    assert len(subs) == 10
    for a in subs:
        assert org[a["org_unit_id"]]["level"] == "subdivision"
        assert a["attrs"]["region"] == "R1" and a["attrs"]["zone"] in ("Z1", "Z2")
        assert a["name"].startswith(f"{a['asset_id']} ") and a["name"].endswith(" 33/11 kV S/S (synthetic)")
    feeders = [a for a in default_bundle["assets"] if a["asset_type"] == "feeder"]
    assert all(f["attrs"]["region"] == "R1" for f in feeders)


def test_ids_unchanged_for_default_config(default_bundle):
    """Every asset id / org-unit id / asset->org-unit link / connection of the pre-region (5-level) generator is still produced."""
    ids = sorted(a["asset_id"] for a in default_bundle["assets"])
    assert ids == BASELINE["asset_ids"] and default_bundle["counts"] == BASELINE["counts"]
    org_ids = [o["unit_id"] for o in default_bundle["org"]]
    assert [u for u in org_ids if not u.startswith("R")] == BASELINE["org_unit_ids"]       # old ids, same order
    assert [u for u in org_ids if u.startswith("R")] == ["R1"]                               # the ONLY new id
    aou = sorted((a["asset_id"], a["org_unit_id"] or "") for a in default_bundle["assets"])
    assert hashlib.sha256(json.dumps(aou).encode()).hexdigest() == BASELINE["asset_org_unit_sha256"]
    conn = sorted((c["from_id"], c["to_id"], c["conn_type"]) for c in default_bundle["connections"])
    assert hashlib.sha256(json.dumps(conn).encode()).hexdigest() == BASELINE["connections_sha256"]
    old = {o[0]: o for o in BASELINE["org_old"]}
    for o in default_bundle["org"]:
        if o["unit_id"] in old and o["level"] != "zone":
            assert o["parent_id"] == old[o["unit_id"]][3] and o["level"] == old[o["unit_id"]][1]


def test_default_centre_is_pune(default_bundle):
    cfg = default_bundle["config"]
    assert (cfg["centre_lat"], cfg["centre_lon"], cfg["radius_km"], cfg["regions"]) == (18.5204, 73.8567, 25.0, 1)
    for a in default_bundle["assets"]:
        if a["asset_type"] in ("substation", "distribution_transformer"):
            assert 18.0 < a["lat"] < 19.1 and 73.3 < a["lon"] < 74.4, a["asset_id"]


def test_two_regions_split_zones_evenly():
    b = build_network({**SMALL, "regions": 2})
    org = _org(b)
    regions = [o for o in b["org"] if o["level"] == "region"]
    assert [r["unit_id"] for r in regions] == ["R1", "R2"] and all(r["parent_id"] == "DISCOM-01" for r in regions)
    zones = {z["unit_id"]: z["parent_id"] for z in b["org"] if z["level"] == "zone"}
    assert zones == {"Z1": "R1", "Z2": "R1", "Z3": "R2", "Z4": "R2"}         # zone ids stay globally numbered
    subs = [a for a in b["assets"] if a["asset_type"] == "substation"]
    assert {a["attrs"]["region"] for a in subs} == {"R1", "R2"}
    for a in subs:   # substation -> sub-division -> ... -> zone -> region agrees with attrs
        u = org[a["org_unit_id"]]
        while u["level"] != "region":
            u = org[u["parent_id"]]
        assert u["unit_id"] == a["attrs"]["region"]
    # uneven split: remainder goes to the first regions
    odd = build_network({**SMALL, "regions": 3})
    z_by_r: dict[str, int] = {}
    for z in odd["org"]:
        if z["level"] == "zone":
            z_by_r[z["parent_id"]] = z_by_r.get(z["parent_id"], 0) + 1
    assert z_by_r == {"R1": 2, "R2": 1, "R3": 1}
    with pytest.raises(ValueError, match="regions"):
        build_network({**SMALL, "regions": 5})
    with pytest.raises(ValueError, match="regions"):
        build_network({**SMALL, "regions": 0})


def test_generation_is_deterministic_including_org_and_names(default_bundle):
    again = build_network()
    assert json.dumps(default_bundle["org"], sort_keys=True) == json.dumps(again["org"], sort_keys=True)
    assert json.dumps(default_bundle["assets"], sort_keys=True) == json.dumps(again["assets"], sort_keys=True)
    assert json.dumps(default_bundle["connections"], sort_keys=True) == json.dumps(again["connections"], sort_keys=True)
    a, b = build_network({**SMALL, "regions": 2, "seed": 11}), build_network({**SMALL, "regions": 2, "seed": 11})
    assert json.dumps(a, sort_keys=True, default=str) == json.dumps(b, sort_keys=True, default=str)


# ---------------------------------------------------------------------------------------------- names file
def test_default_names_file_content(default_bundle):
    doc = json.loads(naming.DEFAULT_NAMES_FILE.read_text(encoding="utf-8"))
    assert "placeholder" in doc["_note"].lower() and "synthetic" in doc["_note"].lower()
    ns = naming.read_names_file(naming.DEFAULT_NAMES_FILE)
    assert ns.discom == "MSEDCL (synthetic demo)" and ns.lists["region"] == ("Pune Region",)
    assert [len(ns.lists[k]) for k in ("region", "zone", "circle", "division", "subdivision")] == [1, 2, 4, 8, 16]
    assert len(ns.lists["substation"]) >= 20 and {"Hadapsar", "Kothrud", "Hinjewadi", "Wakad"} <= set(ns.lists["substation"])
    org = _org(default_bundle)
    assert org["DISCOM-01"]["name"] == "MSEDCL (synthetic demo)" and org["R1"]["name"] == "Pune Region" and org["Z1"]["name"] == "Pune Zone"
    assert org["Z1-C1"]["name"] == "Rastapeth Urban Circle"
    assert all(o["name"].endswith("Division") for o in org.values() if o["level"] == "division")
    assert all(o["name"].endswith("Sub-division") for o in org.values() if o["level"] == "subdivision")
    assert next(a for a in default_bundle["assets"] if a["asset_id"] == "SS01")["name"] == "SS01 Hadapsar 33/11 kV S/S (synthetic)"
    assert ns.level_labels["subdivision"] == "Sub-division"


def test_custom_names_file_via_env(tmp_path, monkeypatch):
    p = _write(tmp_path, {"discom": "Test Power Co", "regions": ["North"], "zones": ["Alpha", "Beta"], "circles": ["C-one"], "divisions": ["D-one"],
                          "subdivisions": ["SD-one"], "substations": ["Sitea", "Siteb"], "level_labels": {"zone": "Area", "subdivision": "Sub-div"}})
    monkeypatch.setenv(naming.ENV_VAR, str(p))
    ns = naming.load_names()
    assert ns.source == str(p) and ns.level_labels["zone"] == "Area" and ns.level_labels["region"] == "Region"
    b = build_network(SMALL)
    org = _org(b)
    assert org["DISCOM-01"]["name"] == "Test Power Co" and org["R1"]["name"] == "North" and org["Z1"]["name"] == "Alpha" and org["Z2"]["name"] == "Beta"
    assert org["Z1-C1"]["name"] == "C-one"
    assert [a["name"] for a in b["assets"] if a["asset_type"] == "substation"] == ["SS01 Sitea 33/11 kV S/S (synthetic)", "SS02 Siteb 33/11 kV S/S (synthetic)",
                                                                                   "SS03 Locality 3 33/11 kV S/S (synthetic)",
                                                                                   "SS04 Locality 4 33/11 kV S/S (synthetic)"]
    # IDs are independent of the names
    assert sorted(a["asset_id"] for a in b["assets"]) == sorted(a["asset_id"] for a in build_network(SMALL)["assets"])


def test_short_lists_fall_back_to_generic_names(tmp_path, monkeypatch):
    p = _write(tmp_path, {"zones": ["Only Zone"], "level_labels": {"zone": "Area"}})        # everything else missing
    monkeypatch.setenv(naming.ENV_VAR, str(p))
    org = _org(build_network({**SMALL, "regions": 2}))
    assert org["DISCOM-01"]["name"] == naming.BUILTIN_DISCOM
    assert (org["R1"]["name"], org["R2"]["name"]) == ("Region 1", "Region 2")
    assert (org["Z1"]["name"], org["Z2"]["name"], org["Z3"]["name"]) == ("Only Zone", "Area 2", "Area 3")
    assert org["Z1-C1"]["name"] == "Circle 1" and org["Z2-C1"]["name"] == "Circle 2"
    assert org["Z3-C1-D1"]["name"] == "Division 3" and org["Z3-C1-D1-S1"]["name"] == "Sub-division 5"
    ns = naming.NameSet(lists={**naming.NameSet().lists, "zone": ("A", "B")})
    assert (ns.name("zone", 1), ns.name("zone", 2), ns.name("substation", 10)) == ("B", "Zone 3", "Locality 11")


@pytest.mark.parametrize("content, expect", [
    ("{ this is not json", "not valid JSON"),
    ('["a", "b"]', "top level must be a JSON object"),
    ({"zones": "Pune Zone"}, "'zones' must be a list"),
    ({"circles": ["ok", 5, ""]}, "'circles[1]' must be a non-empty string"),
    ({"discom": ""}, "'discom' must be a non-empty string"),
    ({"level_labels": {"planet": "X"}}, "not a known level"),
    ({"level_labels": []}, "'level_labels' must be an object"),
])
def test_invalid_names_file_falls_back_to_default_with_warning(tmp_path, monkeypatch, caplog, content, expect):
    p = _write(tmp_path, content)
    monkeypatch.setenv(naming.ENV_VAR, str(p))
    with pytest.raises(naming.NamesFileError, match="invalid names file") as ei:
        naming.read_names_file(p)
    assert expect in str(ei.value)
    with caplog.at_level(logging.WARNING, logger="sim.network.names"):
        ns = naming.load_names()
    assert any(expect in r.getMessage() and str(p) in r.getMessage() for r in caplog.records), [r.getMessage() for r in caplog.records]
    assert ns.source == str(naming.DEFAULT_NAMES_FILE) and ns.discom == "MSEDCL (synthetic demo)"       # shipped default used
    assert _org(build_network(SMALL))["Z1"]["name"] == "Pune Zone"                                      # and generation still works


def test_missing_names_file_falls_back_to_default_with_warning(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv(naming.ENV_VAR, str(tmp_path / "does-not-exist.json"))
    with caplog.at_level(logging.WARNING, logger="sim.network.names"):
        ns = naming.load_names()
    assert "cannot read file" in caplog.text and ns.source == str(naming.DEFAULT_NAMES_FILE)


def test_names_file_edits_are_picked_up(tmp_path, monkeypatch):
    p = _write(tmp_path, {"discom": "One"})
    monkeypatch.setenv(naming.ENV_VAR, str(p))
    assert naming.load_names().discom == "One"
    p.write_text(json.dumps({"discom": "Two, edited"}), encoding="utf-8")
    import os
    st = p.stat()
    os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))      # make sure the mtime differs on coarse filesystems
    assert naming.load_names().discom == "Two, edited"


# ---------------------------------------------------------------------------------------------- API
def test_hierarchy_endpoint_nesting_and_counts(client):
    tree = client.get(f"{API}/network/hierarchy", headers=KEY).json()
    assert tree["level"] == "discom" and tree["level_label"] == "DISCOM" and tree["name"] == "MSEDCL (synthetic demo)"
    assert tree["level_labels"]["region"] == "Region" and tree["level_labels"]["subdivision"] == "Sub-division"
    chain = ["discom", "region", "zone", "circle", "division", "subdivision"]

    def walk(node, depth):
        assert node["level"] == chain[depth], (node["unit_id"], node["level"])
        assert node["level_label"] == ({"discom": "DISCOM", **naming.load_names().level_labels})[node["level"]]
        if depth < 5:
            assert node["substations"] == [], "substations hang only below sub-divisions"
            assert node["children"]
            assert node["substation_count"] == sum(c["substation_count"] for c in node["children"])
            assert node["feeders"] == sum(c["feeders"] for c in node["children"])
            assert node["distribution_transformers"] == sum(c["distribution_transformers"] for c in node["children"])
            return [leaf for c in node["children"] for leaf in walk(c, depth + 1)]
        assert node["children"] == []
        assert node["substation_count"] == len(node["substations"])
        assert node["feeders"] == sum(s["feeders"] for s in node["substations"])
        return node["substations"]

    leaves = walk(tree, 0)
    assert sorted(s["asset_id"] for s in leaves) == [f"SS{i:02d}" for i in range(1, 11)]
    assert all(s["level"] == "substation" and s["level_label"] == "Substation" for s in leaves)
    assert (tree["substation_count"], tree["feeders"], tree["distribution_transformers"]) == (10, 50, 200)
    reg = tree["children"][0]
    assert reg["unit_id"] == "R1" and reg["name"] == "Pune Region" and (reg["substation_count"], reg["feeders"]) == (10, 50)
    assert [z["unit_id"] for z in reg["children"]] == ["Z1", "Z2"] and [z["name"] for z in reg["children"]] == ["Pune Zone", "Baramati Zone"]


def test_network_config_exposes_regions_and_labels(client, tokens):
    r = client.get(f"{API}/network/config", headers=KEY).json()
    assert r["config"]["regions"] == 1 and r["defaults"]["regions"] == 1
    assert (r["defaults"]["centre_lat"], r["defaults"]["centre_lon"]) == (18.5204, 73.8567)
    assert r["level_labels"]["zone"] == "Zone" and r["names_source"]
    adm = tokens["simadmin"]
    assert client.put(f"{API}/network/config", headers=adm, json={"regions": 3}).status_code == 422      # more regions than zones (2)
    assert client.put(f"{API}/network/config", headers=adm, json={"regions": 0}).status_code == 422
    assert client.put(f"{API}/network/config", headers=adm, json={"regions": "x"}).status_code == 422
    assert client.get(f"{API}/network/config", headers=KEY).json()["config"]["regions"] == 1              # nothing was saved


def test_assets_and_gis_carry_region(client):
    a = client.get(f"{API}/network/assets/SS01", headers=KEY).json()
    assert a["attrs"]["region"] == "R1" and a["attrs"]["zone"] == "Z1" and a["org_unit_id"].startswith("Z1-")
    assert a["name"] == "SS01 Hadapsar 33/11 kV S/S (synthetic)"
    f = client.get(f"{API}/network/assets/FDR-SS06-01", headers=KEY).json()
    assert f["attrs"]["region"] == "R1" and f["attrs"]["zone"] == "Z2"
    meta = client.get(f"{API}/gis/features?type=substation", headers=KEY).json()["metadata"]
    assert "Ahmedabad" not in meta["disclaimer"] and meta["synthetic"] is True
