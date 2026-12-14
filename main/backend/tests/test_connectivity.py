"""Connectivity rules, traversal, switch operations (radial / tie logic) and the hierarchy tree."""
from __future__ import annotations

import pytest

from tests.factories import load_sample_network

API = "/api/v1"


@pytest.fixture()
def net(client, auth, clean_network):
    return load_sample_network(client, auth["sysadmin"])


def _ids(nodes):
    return {n["asset_id"] for n in nodes}


# ------------------------------------------------------------------ validation rules
def _validate(client, auth, frm, to, ctype="feeds", **extra):
    return client.post(f"{API}/connections/validate", headers=auth["engineer"],
                       json={"from_asset_id": frm, "to_asset_id": to, "connection_type": ctype, **extra}).json()


def test_validate_accepts_a_legal_connection(client, auth, net):
    client.post(f"{API}/assets", headers=auth["engineer"], json={"asset_id": "DT-0005", "asset_type": "distribution_transformer", "name": "DT 5",
                                                                  "voltage_kv": 11, "attrs": {"hv_kv": 11, "lv_kv": 0.433}, "substation_id": "SS01"})
    rep = _validate(client, auth, "FDR-SS01-02", "DT-0005")
    assert rep["ok"] is True and rep["errors"] == []
    assert {c["rule"] for c in rep["checks"]} >= {"endpoints_exist", "not_self", "type_pair_allowed", "voltage_compatible", "no_duplicate", "single_parent", "no_cycle"}


@pytest.mark.parametrize("frm,to,ctype,rule", [
    ("FDR-SS01-01", "FDR-SS01-01", "feeds", "not_self"),
    ("FDR-SS01-01", "GHOST", "feeds", "endpoints_exist"),
    ("MTR-000001", "FDR-SS01-02", "feeds", "type_pair_allowed"),                 # a meter cannot supply a feeder
    ("DT-0001", "PTR-SS01-1", "feeds", "type_pair_allowed"),                      # distribution tx cannot feed a power tx
    ("FDR-SS01-01", "DT-0001", "feeds", "no_duplicate"),
    ("FDR-SS01-02", "DT-0001", "feeds", "single_parent"),                         # radial: DT-0001 already has a supplier
    ("FDR-SS01-01", "DT-0002", "switch", "switch_endpoint"),                      # 'switch' connection needs a switching device
])
def test_validate_rejects_illegal_connections(client, auth, net, frm, to, ctype, rule):
    rep = _validate(client, auth, frm, to, ctype)
    assert rep["ok"] is False and rule in {e["rule"] for e in rep["errors"]}, rep


def _add_asset(client, auth, **kw):
    r = client.post(f"{API}/assets", headers=auth["engineer"], json={"substation_id": "SS01", **kw})
    assert r.status_code == 201, r.text


def test_voltage_compatibility_rules(client, auth, net):
    # 11 kV feeder straight onto a 0.433 kV meter: no transformer in between -> incompatible
    _add_asset(client, auth, asset_id="MTR-LV", asset_type="smart_meter", name="lv", voltage_kv=0.433)
    assert "voltage_compatible" in {e["rule"] for e in _validate(client, auth, "FDR-SS01-02", "MTR-LV")["errors"]}
    # a transformer may join levels: PTR 33/11 -> 11 kV bus matches the LV winding (only the duplicate rule trips)
    assert {e["rule"] for e in _validate(client, auth, "PTR-SS01-1", "BUS-SS01-A")["errors"]} == {"no_duplicate"}
    # 11 kV bus onto the same PTR: matches the LV winding -> no voltage error
    _add_asset(client, auth, asset_id="BUS-X", asset_type="busbar", name="11kV bus X", voltage_kv=11)
    _add_asset(client, auth, asset_id="PTR-X", asset_type="power_transformer", name="PTR X", voltage_kv=33, attrs={"hv_kv": 33, "lv_kv": 11})
    assert "voltage_compatible" not in {e["rule"] for e in _validate(client, auth, "BUS-X", "PTR-X")["errors"]}
    # a 22 kV bus matches neither winding
    _add_asset(client, auth, asset_id="BUS-22X", asset_type="busbar", name="22kV bus", voltage_kv=22)
    assert "voltage_compatible" in {e["rule"] for e in _validate(client, auth, "BUS-22X", "PTR-X")["errors"]}
    # unknown voltage is only a warning (cannot be verified), never a hard failure
    _add_asset(client, auth, asset_id="BUS-NOV", asset_type="busbar", name="no voltage")
    rep = _validate(client, auth, "BUS-NOV", "PTR-X")
    assert rep["ok"] is True and "voltage_compatible" in {w["rule"] for w in rep["warnings"]}


def test_supply_loop_is_rejected(client, auth, net):
    # FDR-SS01-02 →feeds→ DT-0004 →feeds→ SW-NEW →feeds→ FDR-SS01-02 would be a closed supply loop
    _add_asset(client, auth, asset_id="SW-NEW", asset_type="switch", name="loop switch", voltage_kv=11)
    r = client.post(f"{API}/connections", headers=auth["gisengineer"], json={"from_asset_id": "DT-0004", "to_asset_id": "SW-NEW", "connection_type": "feeds"})
    assert r.status_code == 201, r.text
    rep = _validate(client, auth, "SW-NEW", "FDR-SS01-02")
    assert rep["ok"] is False and "no_cycle" in {e["rule"] for e in rep["errors"]}
    r = client.post(f"{API}/connections", headers=auth["gisengineer"], json={"from_asset_id": "SW-NEW", "to_asset_id": "FDR-SS01-02", "connection_type": "feeds"})
    assert r.status_code == 422 and "loop" in r.json()["error"]["message"]


def test_create_and_delete_connection_with_history(client, auth, net):
    client.post(f"{API}/assets", headers=auth["engineer"], json={"asset_id": "DT-0005", "asset_type": "distribution_transformer", "name": "DT 5", "voltage_kv": 11,
                                                                  "attrs": {"hv_kv": 11, "lv_kv": 0.433}, "substation_id": "SS01"})
    r = client.post(f"{API}/connections", headers=auth["gisengineer"], json={"from_asset_id": "FDR-SS01-02", "to_asset_id": "DT-0005", "connection_type": "feeds",
                                                                              "length_km": 0.4, "conductor_type": "ACSR Rabbit"})
    assert r.status_code == 201, r.text
    cid = r.json()["id"]
    assert r.json()["state"] == "closed" and r.json()["validation"]["ok"] is True
    # illegal → 422 with the full rule report
    bad = client.post(f"{API}/connections", headers=auth["gisengineer"], json={"from_asset_id": "MTR-000001", "to_asset_id": "DT-0005", "connection_type": "feeds"})
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "invalid_connection" and bad.json()["error"]["details"]["errors"]
    # operators cannot edit connectivity
    assert client.post(f"{API}/connections", headers=auth["operator"], json={"from_asset_id": "FDR-SS01-02", "to_asset_id": "DT-0005", "connection_type": "feeds"}).status_code == 403
    assert "DT-0005" in _ids(client.get(f"{API}/assets/FDR-SS01-02/downstream", headers=auth["viewer"]).json()["nodes"])
    hist = [h["action"] for h in client.get(f"{API}/assets/DT-0005/history", headers=auth["viewer"]).json()["items"]]
    assert "connect" in hist
    assert client.delete(f"{API}/connections/{cid}", headers=auth["gisengineer"]).status_code == 200
    assert "DT-0005" not in _ids(client.get(f"{API}/assets/FDR-SS01-02/downstream", headers=auth["viewer"]).json()["nodes"])
    assert "disconnect" in [h["action"] for h in client.get(f"{API}/assets/DT-0005/history", headers=auth["viewer"]).json()["items"]]
    assert client.delete(f"{API}/connections/{cid}", headers=auth["gisengineer"]).status_code == 404


# ------------------------------------------------------------------ traversal
def test_upstream_and_downstream_traversal(client, auth, net):
    h = auth["viewer"]
    down = client.get(f"{API}/assets/FDR-SS01-01/downstream", headers=h).json()
    assert _ids(down["nodes"]) == {"FDR-SS01-01", "DT-0001", "DT-0002", "MTR-000001", "MTR-000002"}   # tie (open) is NOT traversed
    assert down["count_by_type"] == {"distribution_transformer": 2, "smart_meter": 2}
    assert any(b["reason"] == "open_switch" and b["at"] == "SW-TIE-001" or b["reason"] == "open_connection" for b in down["boundary"])
    assert {n["asset_id"]: n["depth"] for n in down["nodes"]}["MTR-000002"] == 2
    up = client.get(f"{API}/assets/MTR-000003/upstream", headers=h).json()
    path = [n["asset_id"] for n in up["nodes"]]
    assert path == ["MTR-000003", "DT-0003", "FDR-SS01-02", "CB-SS01-02", "BUS-SS01-A", "PTR-SS01-1", "BUS-SS01-33", "GS-01"]
    assert client.get(f"{API}/assets/DT-0003/downstream", headers=h, params={"depth": 1}).json()["count_by_type"] == {"smart_meter": 1}
    whole = client.get(f"{API}/assets/GS-01/downstream", headers=h).json()
    assert {"DT-0001", "DT-0004", "MTR-000004"} <= _ids(whole["nodes"]) and "SW-TIE-001" not in _ids(whole["nodes"])
    assert client.get(f"{API}/assets/NOPE/downstream", headers=h).status_code == 404


def test_impact_counts_downstream_consumers(client, auth, net):
    imp = client.get(f"{API}/assets/FDR-SS01-01/impact", headers=auth["operator"]).json()
    assert imp["affected_dts"] == ["DT-0001", "DT-0002"] and imp["affected_consumers"] == 2 and imp["affected_meters"] == 2
    assert set(imp["affected_asset_ids"]) == {"DT-0001", "DT-0002", "MTR-000001", "MTR-000002"}
    sub = client.get(f"{API}/assets/PTR-SS01-1/impact", headers=auth["operator"]).json()
    assert sub["affected_consumers"] == 4


# ------------------------------------------------------------------ switching
def test_open_breaker_deenergises_feeder_and_reports_impact(client, auth, net):
    h = auth["operator"]
    assert client.get(f"{API}/assets/FDR-SS01-01/source", headers=h).json()["energised"] is True
    r = client.post(f"{API}/assets/CB-SS01-01/switch", headers=h, json={"action": "open", "reason": "planned maintenance"})
    assert r.status_code == 200 and r.json()["changed"] is True and r.json()["state"] == "open"
    assert r.json()["affected_consumers"] == 2 and r.json()["downstream_assets"] >= 5
    src = client.get(f"{API}/assets/FDR-SS01-01/source", headers=h).json()
    assert src["energised"] is False
    assert client.get(f"{API}/assets/DT-0001/source", headers=h).json()["energised"] is False
    assert client.get(f"{API}/assets/FDR-SS01-02/source", headers=h).json()["energised"] is True   # other feeder unaffected
    # idempotent
    assert client.post(f"{API}/assets/CB-SS01-01/switch", headers=h, json={"action": "open"}).json()["changed"] is False
    # the downstream traversal now stops at the open breaker
    d = client.get(f"{API}/assets/BUS-SS01-A/downstream", headers=h).json()
    assert "FDR-SS01-01" not in _ids(d["nodes"]) and "FDR-SS01-02" in _ids(d["nodes"])
    assert client.post(f"{API}/assets/CB-SS01-01/switch", headers=h, json={"action": "close"}).json()["changed"] is True
    assert client.get(f"{API}/assets/FDR-SS01-01/source", headers=h).json()["energised"] is True
    hist = [x["action"] for x in client.get(f"{API}/assets/CB-SS01-01/history", headers=h).json()["items"]]
    assert hist[:2] == ["switch.closed", "switch.open"]


def test_only_switching_devices_can_be_switched_and_viewer_cannot(client, auth, net):
    assert client.post(f"{API}/assets/DT-0001/switch", headers=auth["operator"], json={"action": "open"}).status_code == 409
    assert client.post(f"{API}/assets/CB-SS01-01/switch", headers=auth["viewer"], json={"action": "open"}).status_code == 403
    assert client.post(f"{API}/assets/CB-SS01-01/switch", headers=auth["engineer"], json={"action": "open"}).status_code == 403  # engineer: no ops:switch, no assets:connectivity
    assert client.post(f"{API}/assets/CB-SS01-01/switch", headers=auth["gisengineer"], json={"action": "open"}).status_code == 200  # assets:connectivity
    client.post(f"{API}/assets/CB-SS01-01/switch", headers=auth["gisengineer"], json={"action": "close"})


def test_tie_switch_enforces_radial_operation_then_allows_restoration(client, auth, net):
    h = auth["operator"]
    # both feeders energised -> closing the tie would parallel two sources
    r = client.post(f"{API}/assets/SW-TIE-001/switch", headers=h, json={"action": "close"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "loop_closure"
    assert set(r.json()["error"]["details"]["energised_sides"]) == {"FDR-SS01-01", "FDR-SS01-02"}
    # feeder 1 trips: its breaker opens
    client.post(f"{API}/assets/CB-SS01-01/switch", headers=h, json={"action": "open"})
    # restoration: closing the tie now back-feeds feeder 1 from feeder 2
    ok = client.post(f"{API}/assets/SW-TIE-001/switch", headers=h, json={"action": "close", "reason": "restore via tie"})
    assert ok.status_code == 200 and ok.json()["changed"] is True
    src = client.get(f"{API}/assets/DT-0001/source", headers=h).json()
    assert src["energised"] is True and "GS-01" in src["roots"]
    # the alternate path now carries feeder 1's DTs under feeder 2
    d = client.get(f"{API}/assets/FDR-SS01-02/downstream", headers=h).json()
    assert {"DT-0001", "DT-0002", "DT-0003", "DT-0004"} <= _ids(d["nodes"])
    # explicit override exists for deliberate parallel operation
    client.post(f"{API}/assets/CB-SS01-01/switch", headers=h, json={"action": "close", "allow_parallel": True})  # not a tie → no check, fine
    client.post(f"{API}/assets/SW-TIE-001/switch", headers=h, json={"action": "open"})


def test_connection_state_endpoint(client, auth, net):
    conns = client.get(f"{API}/connections", headers=auth["viewer"], params={"connection_type": "tie"}).json()["items"]
    assert len(conns) == 2 and all(c["state"] == "open" and c["normally_open"] for c in conns)
    cid = conns[0]["id"]
    r = client.post(f"{API}/connections/{cid}/state", headers=auth["operator"], json={"state": "open"})
    assert r.status_code == 200 and r.json()["changed"] is False
    # closing ONE half of the tie only links feeder 1 to the (still open) tie switch: no second energised side, so allowed …
    r = client.post(f"{API}/connections/{cid}/state", headers=auth["operator"], json={"state": "closed", "reason": "pre-position"})
    assert r.status_code == 200 and r.json()["changed"] is True and r.json()["connection"]["state"] == "closed"
    # … but closing the switch itself would now parallel two live feeders and is refused
    r = client.post(f"{API}/assets/SW-TIE-001/switch", headers=auth["operator"], json={"action": "close"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "loop_closure"
    # a tie edge joining two LIVE feeders directly (feeder↔feeder tie) is refused at the edge level
    r = client.post(f"{API}/connections", headers=auth["gisengineer"], json={"from_asset_id": "FDR-SS01-01", "to_asset_id": "FDR-SS01-02", "connection_type": "tie"})
    assert r.status_code == 201 and r.json()["state"] == "open"
    direct = r.json()["id"]
    r = client.post(f"{API}/connections/{direct}/state", headers=auth["operator"], json={"state": "closed"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "loop_closure"
    assert client.post(f"{API}/connections/{direct}/state", headers=auth["operator"], json={"state": "closed", "allow_parallel": True}).status_code == 200


# ------------------------------------------------------------------ hierarchy tree
def test_hierarchy_tree_levels_counts_and_lazy_expansion(client, auth, net):
    h = auth["viewer"]
    top = client.get(f"{API}/hierarchy/tree", headers=h, params={"depth": 0}).json()["nodes"]
    assert [n["node_id"] for n in top] == ["DISCOM-01"] and top[0]["children"] is None
    c = top[0]["counts"]
    assert c["substations"] == 1 and c["feeders"] == 2 and c["power_transformers"] == 1
    assert c["distribution_transformers"] == 4 and c["smart_meters"] == 4 and c["consumers"] == 4
    # 6 org levels now sit between DISCOM and the substation: depth=6 reaches the substation NODE, depth=7 lists its children
    t6 = client.get(f"{API}/hierarchy/tree", headers=h, params={"depth": 6}).json()
    assert t6["level_labels"]["region"] == "Region" and t6["level_labels"]["subdivision"] == "Sub-division"
    node6 = t6["nodes"][0]
    assert [x["type"] for x in [node6]] == ["discom"]
    walk6 = ["R1", "Z1", "Z1-C1", "Z1-C1-D1", "Z1-C1-D1-S1", "SS01"]
    types6 = ["region", "zone", "circle", "division", "subdivision", "substation"]
    for nid, ty in zip(walk6, types6):
        node6 = next(x for x in node6["children"] if x["node_id"] == nid)
        assert node6["type"] == ty
    assert node6["children"] is None and node6["child_count"] > 0 and node6["counts"]["feeders"] == 2   # reached, not expanded
    t5 = client.get(f"{API}/hierarchy/tree", headers=h, params={"depth": 5}).json()["nodes"][0]
    sub5 = t5
    for nid in walk6[:5]:
        sub5 = next(x for x in sub5["children"] if x["node_id"] == nid)
    assert sub5["type"] == "subdivision" and sub5["children"] is None                          # depth 5 stops at the sub-division
    t = client.get(f"{API}/hierarchy/tree", headers=h, params={"depth": 7}).json()["nodes"][0]   # 7 levels below DISCOM reach the substation's children
    assert [x["node_id"] for x in t["children"]] == ["R1"]
    assert [x["node_id"] for x in t["children"][0]["children"]] == ["Z1", "Z2"]
    node = t["children"][0]
    path = ["Z1", "Z1-C1", "Z1-C1-D1", "Z1-C1-D1-S1", "SS01"]
    for nid in path:
        node = next(x for x in node["children"] if x["node_id"] == nid)
    assert node["type"] == "substation" and node["counts"]["feeders"] == 2 and node["counts"]["distribution_transformers"] == 4
    kids = {k["type"] for k in node["children"]}
    assert {"power_transformer", "busbar", "circuit_breaker", "feeder", "switch"} <= kids
    ptr_idx = [k["type"] for k in node["children"]].index("power_transformer")
    assert ptr_idx < [k["type"] for k in node["children"]].index("feeder")        # ordered by electrical rank
    # lazy expansion from an asset: feeder → DTs → meters + consumers
    f = client.get(f"{API}/hierarchy/tree", headers=h, params={"root": "FDR-SS01-01", "depth": 3}).json()["nodes"][0]
    dts = [k for k in f["children"] if k["type"] == "distribution_transformer"]
    assert [d["node_id"] for d in dts] == ["DT-0001", "DT-0002"]
    kinds = {k["kind"] for k in dts[0]["children"]}
    assert kinds == {"asset", "consumer"} and dts[0]["child_count"] == 2
    assert client.get(f"{API}/hierarchy/tree", headers=h, params={"root": "NOPE"}).status_code == 404
    z2 = client.get(f"{API}/hierarchy/tree", headers=h, params={"root": "Z2", "depth": 1}).json()["nodes"][0]
    assert z2["counts"]["substations"] == 0 and z2["child_count"] == 1
