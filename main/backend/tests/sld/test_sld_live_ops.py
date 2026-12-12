"""SLD live operational overlay (real telemetry rows) and circuit operations (move / rotate / insert)."""
from __future__ import annotations

import copy
import math
import time
from datetime import datetime, timezone

import pytest
from sqlalchemy import text

from app.core.db import get_engine
from app.modules.telemetry import repository as repo
from tests.sld.sldutil import API, get_doc


def tel(db, asset_id, atype, **values):
    row = repo.normalize_message({"asset_id": asset_id, "asset_type": atype, "ts": datetime.now(timezone.utc).isoformat(), "values": values})
    repo.upsert_latest(db, [row])


def overlay(client, auth, did, who="operator"):
    r = client.get(f"{API}/sld/{did}/live", headers=auth[who])
    assert r.status_code == 200, r.text
    return r.json()


# ------------------------------------------------------------------------------------------ live overlay
def test_overlay_levels_follow_thresholds_and_flag_gaps(client, auth, db, gen):
    did = gen["diagram"]["id"]
    tel(db, "FDR-SS01-01", "feeder", loading_pct=110.0, v_pu=1.0, p_kw=2100, i_avg_a=330)      # >100 % -> critical (red)
    tel(db, "FDR-SS01-02", "feeder", loading_pct=95.0, v_pu=1.0)                                # 90-100 % -> high (orange)
    tel(db, "PTR-SS01-1", "power_transformer", loading_pct=50.0, v_pu=1.0, temp_c=60)
    tel(db, "DT-0001", "distribution_transformer", loading_pct=60.0, v_pu=0.88)                 # outside 0.90..1.10 -> critical
    tel(db, "DT-0002", "distribution_transformer", loading_pct=50.0, v_pu=1.0, temp_c=99)       # hot oil -> critical although loading is fine
    o = overlay(client, auth, did)
    n = o["nodes"]
    assert o["data_class"] == "measured" and o["topology_has_source"] is True
    assert n["FDR-SS01-01"]["level"] == "critical" and n["FDR-SS01-01"]["values"]["loading_pct"] == 110.0
    assert n["FDR-SS01-02"]["level"] == "high"
    assert n["PTR-SS01-1"]["level"] == "normal"
    assert n["DT-0001"]["level"] == "critical" and n["DT-0001"]["voltage_class"] == "critical"
    assert n["DT-0002"]["level"] == "critical" and n["DT-0002"]["temp_class"] == "critical" and n["DT-0002"]["loading_class"] == "normal"
    # data gaps: DTs that should report but have no telemetry row at all
    assert n["DT-0003"]["level"] == "no_comms" and n["DT-0003"]["gap"] is True and n["DT-0003"]["has_telemetry"] is False
    assert {"DT-0003", "DT-0004"} <= set(o["summary"]["gaps"]) and "FDR-SS01-01" not in o["summary"]["gaps"]
    # a bus takes the VOLTAGE class of what hangs on it (a feeder overload must not turn the bus red)
    assert n["BUS-SS01-A"]["inferred"] is True and n["BUS-SS01-A"]["level"] in ("normal", "critical")
    assert n["BUS-SS01-A"]["level"] != "high"
    # edges inherit the level of the element they feed; everything is energised
    e_ids = {e["id"] for e in get_doc(client, auth, did)["edges"] if e["target"] == "FDR-SS01-01"}
    assert all(o["edges"][i]["level"] == "critical" and o["edges"][i]["energised"] for i in e_ids)
    # the registry is the source of the per-class counts
    assert o["summary"]["levels"]["critical"] >= 3 and o["summary"]["with_telemetry"] == 5
    # stale telemetry -> no comms (grey), not a false "normal"
    with get_engine().begin() as c:
        c.execute(text("UPDATE telemetry_latest SET stale = true WHERE asset_id='PTR-SS01-1'"))
    o2 = overlay(client, auth, did)
    assert o2["nodes"]["PTR-SS01-1"]["level"] == "no_comms" and o2["nodes"]["PTR-SS01-1"]["stale"] is True


def test_open_breaker_deenergises_downstream_from_topology(client, auth, db, gen):
    did = gen["diagram"]["id"]
    tel(db, "FDR-SS01-01", "feeder", loading_pct=40.0, v_pu=1.0)
    tel(db, "FDR-SS01-02", "feeder", loading_pct=40.0, v_pu=1.0)
    base = overlay(client, auth, did)["nodes"]
    assert base["DT-0001"]["energised"] and base["FDR-SS01-01"]["level"] == "normal"
    r = client.post(f"{API}/assets/CB-SS01-01/switch", json={"action": "open", "reason": "test"}, headers=auth["sysadmin"])
    assert r.status_code == 200, r.text
    n = overlay(client, auth, did)["nodes"]
    for dead in ("FDR-SS01-01", "DT-0001", "DT-0002", "LOAD:DT-0001"):
        assert n[dead]["level"] == "de_energised" and n[dead]["energised"] is False, dead
    assert n["FDR-SS01-02"]["level"] == "normal" and n["DT-0003"]["energised"] is True      # the other feeder is unaffected
    assert n["CB-SS01-01"]["state"] == "open" and n["CB-SS01-01"]["level"] != "de_energised"  # the open device itself is shown, not "dead"
    o = overlay(client, auth, did)
    assert o["summary"]["de_energised"] >= 5


def test_overlay_for_unsaved_document_and_guards(client, auth, db, gen):
    doc = copy.deepcopy(get_doc(client, auth, gen["diagram"]["id"]))
    doc["nodes"].append({"id": "DT-NEW", "type": "distribution_transformer", "position": {"x": 1, "y": 1}, "data": {"label": "n", "asset_id": "DT-NEW", "hv_kv": 11, "lv_kv": 0.433}})
    r = client.post(f"{API}/sld/live", json={"doc": doc}, headers=auth["operator"])
    assert r.status_code == 200 and "DT-NEW" in r.json()["summary"]["unregistered"]
    assert r.json()["nodes"]["DT-NEW"]["registered"] is False
    assert isinstance(r.json()["alerts_available"], bool)
    assert client.post(f"{API}/sld/live", json={"doc": doc}, headers=auth["viewer"]).status_code == 403   # needs sld:read


def test_overlay_performance_on_substation(client, auth, db, gen):
    did = gen["diagram"]["id"]
    t0 = time.perf_counter()
    overlay(client, auth, did)
    assert time.perf_counter() - t0 < 2.0


# ------------------------------------------------------------------------------------------ circuit operations
def _centre(n):
    return n["position"]["x"] + (n.get("width") or 40) / 2, n["position"]["y"] + (n.get("height") or 40) / 2


def test_move_circuit_shifts_only_the_downstream_circuit(client, auth, gen):
    doc = get_doc(client, auth, gen["diagram"]["id"])
    nm = {n["id"]: n for n in doc["nodes"]}
    r = client.post(f"{API}/sld/ops/move-circuit", json={"doc": doc, "node_id": "CB-SS01-01", "dx": 30, "dy": 40}, headers=auth["engineer"])
    assert r.status_code == 200, r.text
    up = {n["id"]: n for n in r.json()["patch"]["nodes"]["upsert"]}
    assert {"CB-SS01-01", "FDR-SS01-01", "DT-0001", "DT-0002"} <= set(up)
    assert "FDR-SS01-02" not in up and "CB-SS01-02" not in up and "BUS-SS01-A" not in up and "PTR-SS01-1" not in up   # not downstream
    for i, n in up.items():
        assert n["position"]["x"] == pytest.approx(nm[i]["position"]["x"] + 30) and n["position"]["y"] == pytest.approx(nm[i]["position"]["y"] + 40)
    assert r.json()["undo_patch"]["nodes"]["upsert"] and r.json()["validation"]["valid"] is True      # layout moves never break the rules
    assert client.post(f"{API}/sld/ops/move-circuit", json={"doc": doc, "node_id": "NOPE"}, headers=auth["engineer"]).status_code == 422
    assert client.post(f"{API}/sld/ops/move-circuit", json={"doc": doc, "node_id": "CB-SS01-01"}, headers=auth["operator"]).status_code == 403


def test_rotate_circuit_about_its_source_preserves_distances(client, auth, gen):
    doc = get_doc(client, auth, gen["diagram"]["id"])
    nm = {n["id"]: n for n in doc["nodes"]}
    src = _centre(nm["CB-SS01-01"])
    for deg in (90, 37.5, -120):
        r = client.post(f"{API}/sld/ops/rotate-circuit", json={"doc": doc, "node_id": "CB-SS01-01", "degrees": deg}, headers=auth["engineer"]).json()
        up = {n["id"]: n for n in r["patch"]["nodes"]["upsert"]}
        assert "DT-0001" in up and "BUS-SS01-A" not in up
        for i in ("FDR-SS01-01", "DT-0001"):
            before, after = _centre(nm[i]), _centre(up[i])
            assert math.dist(src, after) == pytest.approx(math.dist(src, before), abs=0.05)             # rigid rotation
        a0 = math.atan2(_centre(nm["DT-0001"])[1] - src[1], _centre(nm["DT-0001"])[0] - src[0])
        a1 = math.atan2(_centre(up["DT-0001"])[1] - src[1], _centre(up["DT-0001"])[0] - src[0])
        assert ((math.degrees(a1 - a0) - deg + 180) % 360) - 180 == pytest.approx(0, abs=0.2)
    r = client.post(f"{API}/sld/ops/rotate-circuit", json={"doc": doc, "node_id": "CB-SS01-01", "degrees": 90, "rotate_nodes": True}, headers=auth["engineer"]).json()
    assert all(n["rotation"] == 90 for n in r["patch"]["nodes"]["upsert"])


def test_rotate_asymmetric_equipment(client, auth, gen):
    doc = get_doc(client, auth, gen["diagram"]["id"])
    r = client.post(f"{API}/sld/ops/rotate-node", json={"doc": doc, "node_id": "PTR-SS01-1", "degrees": 90}, headers=auth["engineer"])
    assert r.status_code == 200 and r.json()["patch"]["nodes"]["upsert"][0]["rotation"] == 90
    after = {"nodes": [r.json()["patch"]["nodes"]["upsert"][0] if n["id"] == "PTR-SS01-1" else n for n in doc["nodes"]], "edges": doc["edges"]}
    rr = client.post(f"{API}/sld/ops/rotate-node", json={"doc": {**doc, **after}, "node_id": "PTR-SS01-1", "degrees": 270}, headers=auth["engineer"])
    assert rr.json()["patch"]["nodes"]["upsert"][0]["rotation"] == 0                                  # wraps at 360


def test_insert_node_between_two_existing_nodes(client, auth, gen):
    doc = get_doc(client, auth, gen["diagram"]["id"])
    edge = next(e for e in doc["edges"] if e["source"] == "CB-SS01-01" and e["target"] in ("FDR-SS01-01", "JCT:CB-SS01-01"))
    iso = {"id": "ISO-NEW", "type": "isolator", "position": {"x": 300, "y": 300}, "data": {"label": "Line isolator", "asset_id": "ISO-NEW", "voltage_kv": 11, "state": "closed"}}
    r = client.post(f"{API}/sld/ops/insert-node", json={"doc": doc, "edge_id": edge["id"], "node": iso}, headers=auth["engineer"])
    assert r.status_code == 200, r.text
    p = r.json()["patch"]
    assert p["edges"]["remove"] == [edge["id"]] and len(p["edges"]["upsert"]) == 2 and p["nodes"]["upsert"][0]["id"] == "ISO-NEW"
    ends = {(e["source"], e["target"]) for e in p["edges"]["upsert"]}
    assert ends == {("CB-SS01-01", "ISO-NEW"), ("ISO-NEW", edge["target"])}
    assert r.json()["validation"]["valid"] is True
    # a rule-breaking insertion (33/11 kV transformer in the middle of an 11 kV link) is refused, with the reason
    ptr = {"id": "PTR-NEW", "type": "power_transformer", "position": {"x": 300, "y": 300}, "data": {"label": "x", "asset_id": "PTR-NEW", "hv_kv": 33, "lv_kv": 11}}
    bad = client.post(f"{API}/sld/ops/insert-node", json={"doc": doc, "edge_id": edge["id"], "node": ptr}, headers=auth["engineer"])
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "insert_refused" and bad.json()["error"]["details"]["reasons"]
    dup = client.post(f"{API}/sld/ops/insert-node", json={"doc": doc, "edge_id": edge["id"], "node": {**iso, "id": "FDR-SS01-01"}}, headers=auth["engineer"])
    assert dup.status_code == 422
    tie = next(e for e in doc["edges"] if (e["data"] or {}).get("normally_open") and e["data"].get("connection_type") == "tie")
    assert client.post(f"{API}/sld/ops/insert-node", json={"doc": doc, "edge_id": tie["id"], "node": iso}, headers=auth["engineer"]).status_code == 422
