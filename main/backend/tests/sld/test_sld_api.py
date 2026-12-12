"""SLD module: generation from topology, versions/diff, validation, persistent undo/redo, approval workflow, RBAC, audit."""
from __future__ import annotations

import copy

import pytest
from sqlalchemy import text

from app.core.db import get_engine
from tests.sld.sldutil import API, get_doc, new_dt_nodes, save_version

SLD_TYPES_NO_METER = ("grid_source", "power_transformer", "busbar", "circuit_breaker", "isolator", "feeder", "distribution_transformer", "switch",
                      "capacitor_bank", "solar_pv", "wind", "bess", "other_der")


def q(sql, **p):
    with get_engine().connect() as c:
        return c.execute(text(sql), p).all()


# ------------------------------------------------------------------------------------------ rules / RBAC
def test_rules_endpoint_exposes_matrix_and_ports(client, auth, net):
    r = client.get(f"{API}/sld/rules", headers=auth["operator"])
    assert r.status_code == 200
    j = r.json()
    assert "feeder" in j["matrix"]["busbar"] and "distribution_transformer" in j["matrix"]["feeder"]
    assert j["ports"]["power_transformer"]["hv"]["max"] == 1 and set(j["ports"]["busbar"]) == {"top", "bottom"}
    assert len(j["node_types"]) == 14


def test_rbac_matrix(client, auth, net, sld_clean):
    body = {"scope": {"type": "substation", "id": "SS01"}}
    assert client.post(f"{API}/sld/generate", json=body, headers=auth["operator"]).status_code == 403   # sld:read only
    assert client.get(f"{API}/sld", headers=auth["viewer"]).status_code == 403                          # management_viewer has no sld:read
    assert client.post(f"{API}/sld/generate", json=body, headers=auth["assetmgr"]).status_code == 403   # asset_manager approves but cannot edit
    r = client.post(f"{API}/sld/generate", json=body, headers=auth["engineer"])
    assert r.status_code == 201
    did = r.json()["diagram"]["id"]
    assert client.get(f"{API}/sld", headers=auth["operator"]).json()["total"] == 1
    assert client.get(f"{API}/sld/{did}", headers=auth["operator"]).status_code == 200
    assert "draft" not in client.get(f"{API}/sld/{did}", headers=auth["operator"]).json()          # read-only user never sees drafts
    assert client.post(f"{API}/sld/{did}/versions/1/approve", json={}, headers=auth["engineer"]).status_code == 403
    assert client.delete(f"{API}/sld/{did}", headers=auth["operator"]).status_code == 403


# ------------------------------------------------------------------------------------------ generation
def test_generate_substation_matches_registry_topology(client, auth, gen):
    did = gen["diagram"]["id"]
    assert gen["diagram"]["status"] == "approved" and gen["diagram"]["published_version"] == 1 and gen["version"]["source"] == "generated"
    assert gen["validation"]["valid"] is True
    doc = get_doc(client, auth, did)
    nodes = doc["nodes"]
    shown = {n["data"]["asset_id"] for n in nodes if n["data"].get("asset_id") and not n["data"].get("stub")}
    expected = {r[0] for r in q("SELECT asset_id FROM assets WHERE deleted_at IS NULL AND substation_id='SS01' AND asset_type = ANY(:t)", t=list(SLD_TYPES_NO_METER))}
    assert shown == expected, (shown ^ expected)
    # one aggregated load node per DT (4 DTs in the sample network)
    assert sum(1 for n in nodes if n["type"] == "load") == 4
    # every registry connection between shown elements is represented (directly or through a junction busbar)
    import networkx as nx

    g = nx.Graph()
    g.add_edges_from((e["source"], e["target"]) for e in doc["edges"])
    for f, t_, ct in q("SELECT from_asset_id, to_asset_id, connection_type FROM asset_connections"):
        if f in shown and t_ in shown and ct != "lt":
            assert nx.has_path(g, f, t_), f"{f} -> {t_} ({ct}) missing in the diagram"
    # the normally-open tie is drawn as a tie link
    assert any(e["data"].get("connection_type") == "tie" and e["data"].get("normally_open") for e in doc["edges"])
    assert doc["meta"]["generated"]["scope"] == "substation"


def test_generate_feeder_network_and_preview(client, auth, net, sld_clean):
    r = client.post(f"{API}/sld/generate", json={"scope": {"type": "feeder", "id": "FDR-SS01-01"}}, headers=auth["engineer"])
    assert r.status_code == 201
    ids = {n["data"].get("asset_id") for n in get_doc(client, auth, r.json()["diagram"]["id"])["nodes"]}
    assert {"FDR-SS01-01", "CB-SS01-01", "BUS-SS01-A", "PTR-SS01-1", "GS-01", "DT-0001", "DT-0002"} <= ids and "DT-0003" not in ids  # source chain + own DTs only
    r = client.post(f"{API}/sld/generate", json={"scope": {"type": "network"}, "name": "Whole network"}, headers=auth["engineer"])
    assert r.status_code == 201 and r.json()["diagram"]["name"] == "Whole network"
    n_before = client.get(f"{API}/sld", headers=auth["engineer"]).json()["total"]
    pr = client.post(f"{API}/sld/generate", json={"scope": {"type": "substation", "id": "SS01"}, "save": False}, headers=auth["engineer"])
    assert pr.status_code == 201 and pr.json()["preview"] is True and pr.json()["doc"]["nodes"]
    assert client.get(f"{API}/sld", headers=auth["engineer"]).json()["total"] == n_before   # nothing persisted
    bad = client.post(f"{API}/sld/generate", json={"scope": {"type": "substation", "id": "FDR-SS01-01"}}, headers=auth["engineer"])
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "invalid_scope"
    assert client.post(f"{API}/sld/generate", json={"scope": {"type": "feeder", "id": "NOPE"}}, headers=auth["engineer"]).status_code == 404


# ------------------------------------------------------------------------------------------ versions / diff / validation
def test_versions_compare_restore(client, auth, gen):
    did = gen["diagram"]["id"]
    doc = get_doc(client, auth, did)
    d2 = copy.deepcopy(doc)
    d2["nodes"][0]["position"]["x"] += 120                          # a layout-only move
    v2 = save_version(client, auth, did, d2, "moved a node")
    assert v2["version"]["version"] == 2 and v2["version"]["status"] == "draft" and v2["version"]["parent_version"] == 1
    d3 = new_dt_nodes(d2)
    save_version(client, auth, did, d3, "add DT-9001")
    c = client.get(f"{API}/sld/{did}/compare", params={"from": 1, "to": 3}, headers=auth["operator"]).json()
    assert c["diff"]["summary"]["nodes_added"] == 2 and c["diff"]["summary"]["nodes_moved"] == 1 and c["diff"]["summary"]["edges_added"] == 2   # DT + its LV load
    ops = {x["op"] for x in c["topology_changes"]}
    assert {"add_asset", "connect"} <= ops
    vers = client.get(f"{API}/sld/{did}/versions", headers=auth["operator"]).json()["items"]
    assert [v["version"] for v in vers] == [3, 2, 1]
    r = client.post(f"{API}/sld/{did}/versions/1/restore", headers=auth["engineer"])
    assert r.status_code == 201 and r.json()["version"]["version"] == 4 and "Restored from v1" in r.json()["version"]["comment"]
    c2 = client.get(f"{API}/sld/{did}/compare", params={"from": 1, "to": 4}, headers=auth["operator"]).json()
    assert c2["diff"]["summary"]["identical"] is True
    assert client.get(f"{API}/sld/{did}/versions/9", headers=auth["operator"]).status_code == 404


def test_validation_and_check_connection(client, auth, gen):
    doc = get_doc(client, auth, gen["diagram"]["id"])
    ok = client.post(f"{API}/sld/validate", json={"doc": doc}, headers=auth["operator"]).json()
    assert ok["valid"] is True and ok["data_class"] == "calculated"
    bad = copy.deepcopy(doc)
    bad["nodes"].append({"id": "ORPHAN", "type": "load", "position": {"x": 0, "y": 0}, "data": {"label": "x", "voltage_kv": 0.4}})
    bad["edges"].append({"id": "bad-e", "source": "CB-SS01-01", "sourceHandle": "b", "target": "ORPHAN", "targetHandle": "conn", "data": {}})
    rep = client.post(f"{API}/sld/validate", json={"doc": bad}, headers=auth["operator"]).json()
    rules = {i["rule"] for i in rep["issues"]}
    assert rep["valid"] is False and "VOLTAGE_MISMATCH" in rules
    nodes = {n["id"]: n for n in doc["nodes"]}
    # drag-time check: CB (11 kV) straight onto a 33 kV transformer winding is refused with a reason
    r = client.post(f"{API}/sld/check-connection", json={"doc": doc, "from_node": nodes["CB-SS01-01"], "to_node": nodes["PTR-SS01-1"], "from_handle": "a", "to_handle": "hv"},
                    headers=auth["operator"]).json()
    assert r["ok"] is False and any(x["rule"] in ("VOLTAGE_MISMATCH", "PORT_OVERLOAD") for x in r["reasons"])
    # an incompatible type pair
    r = client.post(f"{API}/sld/check-connection", json={"from_node": nodes["GS-01"], "to_node": nodes["DT-0001"], "from_handle": "out", "to_handle": "hv"},
                    headers=auth["operator"]).json()
    assert r["ok"] is False and r["reasons"][0]["rule"] == "CONN_NOT_ALLOWED"
    # operation sequencing: isolator may not be operated under load
    iso = next((n for n in doc["nodes"] if n["type"] == "isolator"), None)
    if iso:
        res = client.post(f"{API}/sld/check-operation", json={"doc": doc, "node_id": iso["id"], "action": "open"}, headers=auth["operator"]).json()
        assert res["ok"] is False and res["reasons"][0]["rule"] == "ISOLATOR_UNDER_LOAD"
    assert client.post(f"{API}/sld/validate", json={"doc": {"nodes": "nope"}}, headers=auth["operator"]).json()["valid"] is False


def test_invalid_document_rejected(client, auth, gen):
    r = client.post(f"{API}/sld/{gen['diagram']['id']}/versions", json={"doc": {"nodes": [{"id": "x", "type": "bogus"}]}}, headers=auth["engineer"])
    assert r.status_code == 422 and r.json()["error"]["code"] == "invalid_diagram"
    assert client.post(f"{API}/sld/{gen['diagram']['id']}/versions", json={}, headers=auth["engineer"]).json()["error"]["code"] == "nothing_to_save"


# ------------------------------------------------------------------------------------------ persistent undo / redo
def test_undo_redo_persists_across_sessions(client, auth, gen):
    did = gen["diagram"]["id"]
    doc = get_doc(client, auth, did)
    n0 = len(doc["nodes"])
    assert client.get(f"{API}/sld/{did}/draft", headers=auth["engineer"]).json() == {"exists": False}
    new = {"id": "SW-NEW", "type": "switch", "position": {"x": 10, "y": 10}, "data": {"label": "SW", "asset_id": "SW-NEW", "voltage_kv": 11, "state": "closed"}}
    do1 = {"nodes": {"upsert": [new], "remove": []}, "edges": {"upsert": [], "remove": []}}
    undo1 = {"nodes": {"upsert": [], "remove": ["SW-NEW"]}, "edges": {"upsert": [], "remove": []}}
    r = client.post(f"{API}/sld/{did}/draft/ops", json={"label": "Add switch", "do": do1, "undo": undo1}, headers=auth["engineer"])
    assert r.status_code == 200 and r.json()["cursor"] == 1 and r.json()["can_undo"] and not r.json()["can_redo"]
    moved = copy.deepcopy(new)
    moved["position"] = {"x": 200, "y": 300}
    do2 = {"nodes": {"upsert": [moved], "remove": []}, "edges": {"upsert": [], "remove": []}}
    undo2 = {"nodes": {"upsert": [new], "remove": []}, "edges": {"upsert": [], "remove": []}}
    client.post(f"{API}/sld/{did}/draft/ops", json={"label": "Move switch", "do": do2, "undo": undo2}, headers=auth["engineer"])
    # "closing the browser": nothing is held in memory — read the draft back from the DB
    d = client.get(f"{API}/sld/{did}/draft", headers=auth["engineer"]).json()
    assert d["exists"] and d["cursor"] == 2 and len(d["doc"]["nodes"]) == n0 + 1 and [h["label"] for h in d["history"]] == ["Add switch", "Move switch"]
    assert next(n for n in d["doc"]["nodes"] if n["id"] == "SW-NEW")["position"] == {"x": 200, "y": 300}
    u = client.post(f"{API}/sld/{did}/draft/undo", headers=auth["engineer"]).json()
    assert u["cursor"] == 1 and u["can_redo"] and u["label"] == "Move switch"
    assert next(n for n in client.get(f"{API}/sld/{did}/draft", headers=auth["engineer"]).json()["doc"]["nodes"] if n["id"] == "SW-NEW")["position"] == {"x": 10, "y": 10}
    client.post(f"{API}/sld/{did}/draft/undo", headers=auth["engineer"])
    assert len(client.get(f"{API}/sld/{did}/draft", headers=auth["engineer"]).json()["doc"]["nodes"]) == n0
    assert client.post(f"{API}/sld/{did}/draft/undo", headers=auth["engineer"]).status_code == 409   # nothing left to undo
    r = client.post(f"{API}/sld/{did}/draft/redo", headers=auth["engineer"]).json()
    assert r["cursor"] == 1 and r["can_redo"]
    # a NEW action after an undo drops the redo tail
    client.post(f"{API}/sld/{did}/draft/ops", json={"label": "Other", "do": do2, "undo": undo2}, headers=auth["engineer"])
    assert client.post(f"{API}/sld/{did}/draft/redo", headers=auth["engineer"]).status_code == 409
    # drafts are per user
    assert client.get(f"{API}/sld/{did}/draft", headers=auth["discomadmin"]).json() == {"exists": False}
    # saving a version snapshots the draft and keeps the history
    v = client.post(f"{API}/sld/{did}/versions", json={"comment": "from draft"}, headers=auth["engineer"])
    assert v.status_code == 201 and v.json()["version"]["node_count"] == n0 + 1
    assert client.get(f"{API}/sld/{did}/draft", headers=auth["engineer"]).json()["can_undo"] is True
    assert client.delete(f"{API}/sld/{did}/draft", headers=auth["engineer"]).status_code == 204
    assert client.get(f"{API}/sld/{did}/draft", headers=auth["engineer"]).json() == {"exists": False}
    assert client.post(f"{API}/sld/{did}/draft/ops", json={"do": {}, "undo": {}}, headers=auth["engineer"]).status_code == 422


# ------------------------------------------------------------------------------------------ approval workflow
def _count(table):
    return q(f"SELECT count(*) FROM {table}")[0][0]


def test_approval_applies_connectivity_changes(client, auth, gen):
    did = gen["diagram"]["id"]
    base_assets, base_conns = _count("assets"), _count("asset_connections")
    v = save_version(client, auth, did, new_dt_nodes(get_doc(client, auth, did)), "add DT-9001 on feeder 1")["version"]["version"]
    assert _count("assets") == base_assets                                        # saving a version changes nothing in the registry
    sub = client.post(f"{API}/sld/{did}/versions/{v}/submit", headers=auth["engineer"])
    assert sub.status_code == 200, sub.text
    assert sub.json()["decision"] == "pending" and sub.json()["changes"] >= 2
    assert _count("assets") == base_assets and _count("asset_connections") == base_conns   # still nothing: awaiting approval
    rv = client.get(f"{API}/sld/{did}/versions/{v}/review", headers=auth["assetmgr"]).json()
    assert {c["op"] for c in rv["topology_changes"]} == {"add_asset", "connect"} and rv["applicability"]["ok"] is True
    assert _count("assets") == base_assets                                         # the dry run left no trace
    assert client.get(f"{API}/sld/approvals", headers=auth["assetmgr"]).json()["total"] == 1
    # RBAC: engineer cannot approve; asset manager (sld:approve) can
    assert client.post(f"{API}/sld/{did}/versions/{v}/approve", json={}, headers=auth["engineer"]).status_code == 403
    ap = client.post(f"{API}/sld/{did}/versions/{v}/approve", json={"comment": "checked with field team"}, headers=auth["assetmgr"])
    assert ap.status_code == 200, ap.text
    assert {a["op"] for a in ap.json()["applied"]["applied"]} == {"add_asset", "connect"}
    a = q("SELECT asset_type, substation_id, feeder_id, voltage_kv, rated_kva, status, source_system FROM assets WHERE asset_id='DT-9001'")
    assert a == [("distribution_transformer", "SS01", "FDR-SS01-01", 11.0, 315.0, "in_service", "sld_editor")]
    c = q("SELECT from_asset_id, to_asset_id, connection_type, state FROM asset_connections WHERE to_asset_id='DT-9001'")
    assert c == [("FDR-SS01-01", "DT-9001", "feeds", "closed")]
    assert _count("asset_connections") == base_conns + 1
    d = client.get(f"{API}/sld/{did}", headers=auth["operator"]).json()
    assert d["diagram"]["published_version"] == v and d["diagram"]["status"] == "approved"
    states = {x["version"]: x["status"] for x in client.get(f"{API}/sld/{did}/versions", headers=auth["operator"]).json()["items"]}
    assert states == {1: "superseded", v: "approved"}
    acts = [r[0] for r in q("SELECT action FROM audit_log WHERE entity_type IN ('sld','asset','connection') ORDER BY id")]
    assert {"sld.generate", "sld.version.save", "sld.submit", "sld.approve", "asset.create", "connection.create"} <= set(acts)
    assert q("SELECT count(*) FROM asset_history WHERE asset_id='DT-9001'")[0][0] >= 2
    # connectivity through the real platform API agrees
    assert any(n["asset_id"] == "DT-9001" for n in client.get(f"{API}/assets/FDR-SS01-01/downstream", headers=auth["sysadmin"]).json()["nodes"])
    # a second approval attempt is refused
    assert client.post(f"{API}/sld/{did}/versions/{v}/approve", json={}, headers=auth["assetmgr"]).status_code == 409


def test_rejected_or_unapproved_changes_nothing(client, auth, gen):
    did = gen["diagram"]["id"]
    snap = (_count("assets"), _count("asset_connections"))
    v = save_version(client, auth, did, new_dt_nodes(get_doc(client, auth, did), "DT-9100"))["version"]["version"]
    client.post(f"{API}/sld/{did}/versions/{v}/submit", headers=auth["engineer"])
    assert client.post(f"{API}/sld/{did}/versions/{v}/reject", json={}, headers=auth["assetmgr"]).status_code == 422          # a reason is mandatory
    rj = client.post(f"{API}/sld/{did}/versions/{v}/reject", json={"comment": "wrong feeder"}, headers=auth["assetmgr"])
    assert rj.status_code == 200 and rj.json()["version"]["status"] == "rejected"
    assert (_count("assets"), _count("asset_connections")) == snap
    assert q("SELECT count(*) FROM assets WHERE asset_id='DT-9100'")[0][0] == 0
    d = client.get(f"{API}/sld/{did}", headers=auth["operator"]).json()["diagram"]
    assert d["published_version"] == 1 and d["status"] == "approved"
    assert q("SELECT decision, comment FROM sld_approvals WHERE version=:v", v=v) == [("rejected", "wrong feeder")]
    # a rejected version can be corrected and resubmitted
    assert client.post(f"{API}/sld/{did}/versions/{v}/submit", headers=auth["engineer"]).status_code == 200
    w = client.post(f"{API}/sld/{did}/versions/{v}/withdraw", headers=auth["engineer"])
    assert w.status_code == 200 and w.json()["version"]["status"] == "draft"


def test_conflict_at_approval_rolls_back_the_whole_change_set(client, auth, gen):
    did = gen["diagram"]["id"]
    doc = new_dt_nodes(new_dt_nodes(get_doc(client, auth, did), "DT-9003"), "DT-9004", x=1100)
    v = save_version(client, auth, did, doc)["version"]["version"]
    assert client.post(f"{API}/sld/{did}/versions/{v}/submit", headers=auth["engineer"]).status_code == 200
    # meanwhile somebody registers DT-9003 directly -> the change set can no longer be applied as a whole
    r = client.post(f"{API}/assets", json={"asset_id": "DT-9003", "asset_type": "distribution_transformer", "name": "intruder", "voltage_kv": 11}, headers=auth["sysadmin"])
    assert r.status_code == 201
    before = (_count("assets"), _count("asset_connections"))
    rv = client.get(f"{API}/sld/{did}/versions/{v}/review", headers=auth["assetmgr"]).json()
    assert rv["applicability"]["ok"] is False and any(c["code"] == "asset_exists" for c in rv["applicability"]["conflicts"])
    ap = client.post(f"{API}/sld/{did}/versions/{v}/approve", json={}, headers=auth["assetmgr"])
    assert ap.status_code == 409 and ap.json()["error"]["code"] == "topology_conflict"
    assert (_count("assets"), _count("asset_connections")) == before                 # DT-9004 (valid) was NOT created either: atomic
    assert q("SELECT count(*) FROM assets WHERE asset_id='DT-9004'")[0][0] == 0
    st = {x["version"]: x["status"] for x in client.get(f"{API}/sld/{did}/versions", headers=auth["operator"]).json()["items"]}
    assert st[v] == "pending_approval"
    assert q("SELECT outcome FROM audit_log WHERE action='sld.approve' ORDER BY id DESC LIMIT 1") == [("failure",)]


def test_maker_checker_and_submit_guards(client, auth, gen):
    did = gen["diagram"]["id"]
    v = save_version(client, auth, did, new_dt_nodes(get_doc(client, auth, did), "DT-9200"), who="discomadmin")["version"]["version"]
    assert client.post(f"{API}/sld/{did}/versions/{v}/submit", headers=auth["discomadmin"]).status_code == 200
    r = client.post(f"{API}/sld/{did}/versions/{v}/approve", json={}, headers=auth["discomadmin"])        # submitter == approver
    assert r.status_code == 403 and r.json()["error"]["code"] == "self_approval"
    # only one version may wait for approval at a time
    v2 = save_version(client, auth, did, new_dt_nodes(get_doc(client, auth, did), "DT-9201"))["version"]["version"]
    assert client.post(f"{API}/sld/{did}/versions/{v2}/submit", headers=auth["engineer"]).json()["error"]["code"] == "approval_pending"
    # a system administrator may self-approve (documented break-glass)
    assert client.post(f"{API}/sld/{did}/versions/{v}/approve", json={}, headers=auth["sysadmin"]).status_code == 200


def test_layout_only_version_publishes_without_approval(client, auth, gen):
    did = gen["diagram"]["id"]
    doc = copy.deepcopy(get_doc(client, auth, did))
    doc["nodes"][2]["position"]["y"] += 40
    v = save_version(client, auth, did, doc, "tidy")["version"]["version"]
    r = client.post(f"{API}/sld/{did}/versions/{v}/submit", headers=auth["engineer"])
    assert r.status_code == 200 and r.json()["decision"] == "auto"
    assert client.get(f"{API}/sld/{did}", headers=auth["operator"]).json()["diagram"]["published_version"] == v


def test_submit_blocked_by_validation_errors(client, auth, gen):
    did = gen["diagram"]["id"]
    doc = copy.deepcopy(get_doc(client, auth, did))
    doc["edges"].append({"id": "bad", "source": "GS-01", "sourceHandle": "out", "target": "DT-0001", "targetHandle": "hv", "data": {}})   # grid source straight onto a DT
    v = save_version(client, auth, did, doc)["version"]["version"]
    r = client.post(f"{API}/sld/{did}/versions/{v}/submit", headers=auth["engineer"])
    assert r.status_code == 422 and r.json()["error"]["code"] == "validation_failed"


def _without(doc, ids):
    doc = copy.deepcopy(doc)
    doc["nodes"] = [n for n in doc["nodes"] if n["id"] not in ids]
    keep = {n["id"] for n in doc["nodes"]}
    doc["edges"] = [e for e in doc["edges"] if e["source"] in keep and e["target"] in keep]
    return doc


def test_removal_refused_while_asset_has_dependents(client, auth, gen):
    """DT-0002 contains meter MTR-000002 in the registry: removing it from the diagram alone must NOT go through."""
    did = gen["diagram"]["id"]
    doc = _without(get_doc(client, auth, did), {"DT-0002", "LOAD:DT-0002"})
    v = save_version(client, auth, did, doc, "decommission DT-0002")["version"]["version"]
    assert client.post(f"{API}/sld/{did}/versions/{v}/submit", headers=auth["engineer"]).status_code == 200
    rv = client.get(f"{API}/sld/{did}/versions/{v}/review", headers=auth["assetmgr"]).json()
    assert "remove_asset" in {c["op"] for c in rv["topology_changes"]} and rv["applicability"]["ok"] is False
    before = (_count("assets"), _count("asset_connections"))
    ap = client.post(f"{API}/sld/{did}/versions/{v}/approve", json={}, headers=auth["assetmgr"])
    assert ap.status_code == 409 and ap.json()["error"]["code"] == "topology_conflict"
    assert any(c["code"] == "has_dependents" for c in ap.json()["error"]["details"]["conflicts"])
    assert (_count("assets"), _count("asset_connections")) == before            # the feeder->DT connection was NOT removed either (atomic)
    assert q("SELECT deleted_at IS NULL FROM assets WHERE asset_id='DT-0002'") == [(True,)]


def test_remove_standalone_asset_flow(client, auth, gen):
    """A capacitor bank without dependents: remove it (and its link) in the editor -> after approval it is retired in the registry."""
    did = gen["diagram"]["id"]
    assert client.post(f"{API}/assets", json={"asset_id": "CAP-SS01-1", "asset_type": "capacitor_bank", "name": "Cap", "voltage_kv": 11, "substation_id": "SS01"},
                       headers=auth["sysadmin"]).status_code == 201
    assert client.post(f"{API}/connections", json={"from_asset_id": "BUS-SS01-A", "to_asset_id": "CAP-SS01-1", "connection_type": "busbar"},
                       headers=auth["sysadmin"]).status_code in (200, 201)
    assert client.post(f"{API}/sld/{did}/regenerate", headers=auth["engineer"]).status_code == 200     # v2 = baseline that includes the capacitor
    doc = _without(get_doc(client, auth, did), {"CAP-SS01-1"})
    v = save_version(client, auth, did, doc, "retire capacitor")["version"]["version"]
    assert client.post(f"{API}/sld/{did}/versions/{v}/submit", headers=auth["engineer"]).status_code == 200
    rv = client.get(f"{API}/sld/{did}/versions/{v}/review", headers=auth["assetmgr"]).json()
    assert {"remove_asset", "disconnect"} <= {c["op"] for c in rv["topology_changes"]} and rv["applicability"]["ok"] is True
    ap = client.post(f"{API}/sld/{did}/versions/{v}/approve", json={}, headers=auth["assetmgr"])
    assert ap.status_code == 200, ap.text
    assert q("SELECT status, deleted_at IS NOT NULL FROM assets WHERE asset_id='CAP-SS01-1'") == [("out_of_service", True)]
    assert q("SELECT count(*) FROM asset_connections WHERE from_asset_id='CAP-SS01-1' OR to_asset_id='CAP-SS01-1'")[0][0] == 0
    assert q("SELECT action FROM audit_log WHERE action IN ('asset.delete','connection.delete') AND entity_id='CAP-SS01-1'") == [("asset.delete",)]


def test_regenerate_picks_up_registry_changes_and_delete_rules(client, auth, gen):
    did = gen["diagram"]["id"]
    r = client.post(f"{API}/assets", json={"asset_id": "CAP-SS01-1", "asset_type": "capacitor_bank", "name": "Cap", "voltage_kv": 11, "substation_id": "SS01"}, headers=auth["sysadmin"])
    assert r.status_code == 201
    assert client.post(f"{API}/connections", json={"from_asset_id": "BUS-SS01-A", "to_asset_id": "CAP-SS01-1", "connection_type": "busbar"}, headers=auth["sysadmin"]).status_code in (200, 201)
    out = client.post(f"{API}/sld/{did}/regenerate", headers=auth["engineer"])
    assert out.status_code == 200 and out.json()["version"]["version"] == 2 and out.json()["version"]["source"] == "regenerated"
    assert any(n["data"].get("asset_id") == "CAP-SS01-1" for n in get_doc(client, auth, did)["nodes"])
    assert client.delete(f"{API}/sld/{did}", headers=auth["engineer"]).status_code == 204
    assert client.get(f"{API}/sld/{did}", headers=auth["engineer"]).status_code == 404
    blank = client.post(f"{API}/sld", json={"name": "Scratch"}, headers=auth["engineer"])
    assert blank.status_code == 201 and blank.json()["version"]["status"] == "draft"
    assert client.post(f"{API}/sld/{blank.json()['diagram']['id']}/regenerate", headers=auth["engineer"]).json()["error"]["code"] == "not_regenerable"


def test_report_pdf_title_block(client, auth, gen):
    pytest.importorskip("pypdf")
    import io

    from pypdf import PdfReader

    r = client.get(f"{API}/sld/{gen['diagram']['id']}/report.pdf", headers=auth["operator"])
    assert r.status_code == 200 and r.headers["content-type"] == "application/pdf" and r.content[:4] == b"%PDF"
    text_ = " ".join(p.extract_text() for p in PdfReader(io.BytesIO(r.content)).pages)
    assert "Title block" in text_ and "Component inventory" in text_ and "PASS" in text_ and "SLD Substation 01" in text_


# ------------------------------------------------------------------------------------------ simulator-style topology (regression)
def _sim_style_network(client, auth):
    """Feeder trunk stored as a chain  DT -> sectionaliser -> DT -> ...  (each DT is a tap AND a pass-through), a tie to another
    feeder's last DT, a solar plant attached to a DT with a DER->host link, and stale `parent_asset_id` hints — exactly the
    shape the simulator's network has in the registry."""
    from tests.factories import TOP_UNITS, _a

    org = "Z1-C1-D1-S1"
    b = {"org_unit": org, "substation_id": "SSX", "source_system": "test"}
    dt = lambda i, par, fdr: _a(f"DT-{i}", "distribution_transformer", f"DT {i}", voltage_kv=11, rated_kva=500, attrs={"hv_kv": 11, "lv_kv": 0.433},   # noqa: E731
                                **{**b, "feeder_id": fdr, "parent_asset_id": par})
    sw = lambda i, par, fdr, **kw: _a(i, "switch", i, voltage_kv=11, switch_state="closed", **{**b, "feeder_id": fdr, "parent_asset_id": par}, **kw)    # noqa: E731
    assets = [
        _a("SSX", "substation", "Substation X", org_unit=org, voltage_kv=33, source_system="test"),
        _a("GSX", "grid_source", "Grid", voltage_kv=33, **b), _a("BUS-X-33", "busbar", "33 kV bus", voltage_kv=33, **b),
        _a("PTR-X-1", "power_transformer", "PTR", voltage_kv=33, rated_kva=10000, attrs={"hv_kv": 33, "lv_kv": 11}, **b), _a("BUS-X-A", "busbar", "11 kV bus", voltage_kv=11, **b),
    ]
    conns = [{"from_asset_id": "GSX", "to_asset_id": "BUS-X-33", "connection_type": "feeds"}, {"from_asset_id": "BUS-X-33", "to_asset_id": "PTR-X-1", "connection_type": "feeds"},
             {"from_asset_id": "PTR-X-1", "to_asset_id": "BUS-X-A", "connection_type": "feeds"}]
    for k in (1, 2):
        f = f"FDR-X-0{k}"
        assets += [_a(f"CB-X-0{k}", "circuit_breaker", "CB", voltage_kv=11, switch_state="closed", **{**b, "parent_asset_id": "BUS-X-A"}),
                   _a(f"ISO-X-0{k}", "isolator", "ISO", voltage_kv=11, switch_state="closed", **{**b, "parent_asset_id": f"CB-X-0{k}"}),
                   _a(f, "feeder", f"Feeder {k}", voltage_kv=11, rated_a=300, feeder_id=f, **{**b, "parent_asset_id": f"ISO-X-0{k}"})]
        conns += [{"from_asset_id": "BUS-X-A", "to_asset_id": f"CB-X-0{k}", "connection_type": "feeds"}, {"from_asset_id": f"CB-X-0{k}", "to_asset_id": f"ISO-X-0{k}", "connection_type": "feeds"},
                  {"from_asset_id": f"ISO-X-0{k}", "to_asset_id": f, "connection_type": "feeds"}]
    chain = [("A1", "FDR-X-01", "FDR-X-01"), ("A2", "DT-A1", "FDR-X-01"), ("A3", "DT-A2", "FDR-X-01")]
    for n, par, f in chain:
        assets.append(dt(n, par, f))
    assets += [dt("B1", "FDR-X-02", "FDR-X-02"), sw("SW-X-01", "DT-A1", "FDR-X-01"), sw("SW-X-02", "DT-A2", "FDR-X-01"),
               _a("SW-TIE-X", "switch", "Tie X", voltage_kv=11, switch_state="open", attrs={"normally_open": True}, **{**b, "feeder_id": "FDR-X-01", "parent_asset_id": "DT-A3"}), _a("SOL-X", "solar_pv", "Solar X", voltage_kv=11, rated_kw=100, **b)]
    conns += [{"from_asset_id": "FDR-X-01", "to_asset_id": "DT-A1", "connection_type": "feeds"}, {"from_asset_id": "DT-A1", "to_asset_id": "SW-X-01", "connection_type": "feeds"},
              {"from_asset_id": "SW-X-01", "to_asset_id": "DT-A2", "connection_type": "feeds"}, {"from_asset_id": "DT-A2", "to_asset_id": "SW-X-02", "connection_type": "feeds"},
              {"from_asset_id": "SW-X-02", "to_asset_id": "DT-A3", "connection_type": "feeds"}, {"from_asset_id": "FDR-X-02", "to_asset_id": "DT-B1", "connection_type": "feeds"},
              {"from_asset_id": "DT-A3", "to_asset_id": "SW-TIE-X", "connection_type": "tie", "normally_open": True},
              {"from_asset_id": "SW-TIE-X", "to_asset_id": "DT-B1", "connection_type": "tie", "normally_open": True},
              {"from_asset_id": "SOL-X", "to_asset_id": "DT-A2", "connection_type": "der"}]
    r = client.post(f"{API}/assets/bulk-upsert", json={"source_system": "test", "org_units": TOP_UNITS, "assets": assets, "connections": conns, "consumers": []}, headers=auth["sysadmin"])
    assert r.status_code == 200 and not any(v.get("errors") for v in r.json().values() if isinstance(v, dict)), r.text[:500]


def test_simulator_style_trunk_chain_der_and_tie_generate_a_valid_diagram(client, auth, clean_network, sld_clean):
    _sim_style_network(client, auth)
    r = client.post(f"{API}/sld/generate", json={"scope": {"type": "substation", "id": "SSX"}}, headers=auth["engineer"])
    assert r.status_code == 201, r.text
    assert r.json()["validation"]["valid"] is True, client.post(f"{API}/sld/validate", json={"doc": get_doc(client, auth, r.json()["diagram"]["id"])}, headers=auth["engineer"]).json()["issues"]
    did = r.json()["diagram"]["id"]
    doc = get_doc(client, auth, did)
    nm = {n["id"]: n for n in doc["nodes"]}
    # a DER hosted on a DT is drawn at the attachment (LV) voltage although the registry lists 11 kV - and the diagram says so
    assert nm["SOL-X"]["data"]["voltage_kv"] == 0.433 and any("SOL-X" in x for x in doc["meta"]["generated"]["notes"])
    assert q("SELECT voltage_kv FROM assets WHERE asset_id='SOL-X'") == [(11.0,)]                    # registry data untouched
    # one tap bus per trunk position (flagged as helper: no asset of its own)
    for dt in ("DT-A1", "DT-A2", "DT-A3", "DT-B1"):
        t = nm[f"TAP:{dt}"]
        assert t["type"] == "busbar" and t["data"]["junction"] is True and t["data"]["asset_id"] is None
        assert any({e["source"], e["target"]} == {t["id"], dt} for e in doc["edges"])        # the DT hangs off its tap bus
    assert not any(n["id"].startswith("TAP:") and n["data"].get("asset_id") for n in doc["nodes"])
    # the DER hangs BELOW its host (host -> DER), never feeds it
    sol = [e for e in doc["edges"] if "SOL-X" in (e["source"], e["target"])]
    assert sol and all(e["target"] == "SOL-X" or e["source"].startswith("JCT:") for e in sol) and nm["SOL-X"]["position"]["y"] > nm["DT-A2"]["position"]["y"]
    assert any(e["data"].get("connection_type") == "tie" and e["data"].get("normally_open") for e in doc["edges"])
    # editing a property of a DT and approving touches only that asset (helper tap buses never reach the registry)
    d2 = copy.deepcopy(doc)
    next(n for n in d2["nodes"] if n["id"] == "DT-A2")["data"]["rating"] = 630
    next(n for n in d2["nodes"] if n["id"] == "DT-A2")["data"]["rating_unit"] = "kVA"
    v = save_version(client, auth, did, d2, "uprate DT-A2")["version"]["version"]
    assert client.post(f"{API}/sld/{did}/versions/{v}/submit", headers=auth["engineer"]).status_code == 200
    rv = client.get(f"{API}/sld/{did}/versions/{v}/review", headers=auth["assetmgr"]).json()
    assert [c["op"] for c in rv["topology_changes"]] == ["modify_asset"] and rv["applicability"]["ok"] is True
    assert client.post(f"{API}/sld/{did}/versions/{v}/approve", json={}, headers=auth["assetmgr"]).status_code == 200
    assert q("SELECT rated_kva FROM assets WHERE asset_id='DT-A2'") == [(630.0,)]
    assert q("SELECT count(*) FROM assets WHERE asset_id LIKE 'TAP:%'")[0][0] == 0


def test_new_device_connection_direction_follows_supply_hierarchy_not_the_drag(client, auth, gen):
    """An isolator dragged FROM its terminal TO the busbar must still be registered as busbar -> isolator (the bus supplies it)."""
    did = gen["diagram"]["id"]
    doc = copy.deepcopy(get_doc(client, auth, did))
    doc["nodes"].append({"id": "ISO-DIR", "type": "isolator", "position": {"x": 40, "y": 40}, "width": 40, "height": 40, "rotation": 0,
                         "data": {"label": "ISO-DIR", "asset_id": "ISO-DIR", "voltage_kv": 11, "state": "closed"}})
    doc["edges"].append({"id": "e-iso-bus", "source": "ISO-DIR", "sourceHandle": "a", "target": "BUS-SS01-A", "targetHandle": "bottom", "type": "smoothstep", "data": {"connection_type": "line"}})
    v = save_version(client, auth, did, doc, "isolator drawn from its own terminal")["version"]["version"]
    assert client.post(f"{API}/sld/{did}/versions/{v}/submit", headers=auth["engineer"]).status_code == 200
    assert client.post(f"{API}/sld/{did}/versions/{v}/approve", json={}, headers=auth["assetmgr"]).status_code == 200
    assert q("SELECT from_asset_id, to_asset_id, connection_type FROM asset_connections WHERE to_asset_id='ISO-DIR' OR from_asset_id='ISO-DIR'") == [("BUS-SS01-A", "ISO-DIR", "feeds")]
