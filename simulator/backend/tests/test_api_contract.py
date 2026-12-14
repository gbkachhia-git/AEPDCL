"""Contract tests for docs/04: auth, network master data, telemetry envelopes, history, events/alarms, external-system façades."""
from __future__ import annotations

import json

import pytest

from tests.conftest import API, KEY, tick

EXPECTED = {
    "substation": {"v_ll_kv", "v_pu", "freq_hz", "p_kw", "q_kvar", "s_kva", "pf", "energy_kwh", "loading_pct", "bus_voltages_kv", "comm_ok"},
    "power_transformer": {"v_ll_kv", "v_hv_kv", "v_pu", "i_r", "i_y", "i_b", "p_kw", "q_kvar", "s_kva", "pf", "loading_pct", "temp_c", "winding_temp_c", "tap_pos", "energy_kwh"},
    "feeder": {"v_r", "v_y", "v_b", "v_ll_kv", "v_pu", "i_r", "i_y", "i_b", "i_avg_a", "freq_hz", "p_kw", "q_kvar", "s_kva", "pf", "energy_kwh", "demand_kw",
               "thd_v_pct", "thd_i_pct", "loading_pct"},
    "distribution_transformer": {"v_hv_kv", "v_r", "v_y", "v_b", "v_pu", "i_r", "i_y", "i_b", "i_unbalance_pct", "p_kw", "q_kvar", "s_kva", "pf", "loading_pct", "temp_c",
                                 "energy_kwh"},
    "smart_meter": {"v_r", "v_y", "v_b", "i_r", "i_y", "i_b", "p_kw", "q_kvar", "pf", "energy_kwh", "energy_kvarh", "demand_kw", "comm_ok", "supply_ok"},
    "solar_pv": {"p_kw", "q_kvar", "irradiance_wm2", "module_temp_c", "ambient_temp_c", "availability_pct", "energy_kwh", "status"},
    "bess": {"p_kw", "q_kvar", "soc_pct", "mode", "energy_kwh"},
}


# ------------------------------------------------------------------------------------------------ health / auth / RBAC
def test_health_no_auth(client):
    r = client.get(f"{API}/health")
    assert r.status_code == 200
    d = r.json()
    assert d["status"] == "ok" and d["version"] and d["time"].endswith("Z")
    assert client.get("/health").status_code == 200


def test_auth_required(client):
    assert client.get(f"{API}/sim/status").status_code == 401
    assert client.get(f"{API}/sim/status", headers={"X-API-Key": "nope"}).status_code == 401
    assert client.get(f"{API}/sim/status", headers={"Authorization": "Bearer garbage"}).status_code == 401


def test_login_and_me(client, tokens):
    r = client.post(f"{API}/auth/login", json={"username": "simadmin", "password": "Sim@12345"})
    d = r.json()
    assert d["token_type"] == "bearer" and d["expires_in"] > 0 and d["user"]["role"] == "sim_admin"
    me = client.get(f"{API}/auth/me", headers=tokens["simviewer"]).json()
    assert me["role"] == "sim_viewer" and me["scopes"] == ["read"]
    assert client.post(f"{API}/auth/login", json={"username": "simadmin", "password": "wrong"}).status_code == 401


def test_rbac_roles(client, tokens):
    assert client.get(f"{API}/sim/status", headers=tokens["simviewer"]).status_code == 200
    assert client.post(f"{API}/sim/start", headers=tokens["simviewer"]).status_code == 403          # viewer cannot control
    assert client.get(f"{API}/admin/api-keys", headers=tokens["simoperator"]).status_code == 403   # operator is not admin
    assert client.get(f"{API}/admin/api-keys", headers=tokens["simadmin"]).status_code == 200


def test_api_key_scopes_and_lifecycle(client, tokens):
    r = client.post(f"{API}/admin/api-keys", headers=tokens["simadmin"], json={"name": "ro-key", "scopes": ["read"]})
    assert r.status_code == 201
    key = r.json()["api_key"]
    h = {"X-API-Key": key}
    assert client.get(f"{API}/sim/status", headers=h).status_code == 200
    assert client.post(f"{API}/scenarios/start", headers=h, json={"code": "normal"}).status_code == 403   # no control scope
    assert client.post(f"{API}/integration/receive-insight", headers=h, json={}).status_code == 403       # no publish scope
    listing = client.get(f"{API}/admin/api-keys", headers=tokens["simadmin"]).json()["items"]
    assert all("key_hash" not in k and "api_key" not in k for k in listing)                              # secrets never listed
    kid = next(k["id"] for k in listing if k["name"] == "ro-key")
    client.patch(f"{API}/admin/api-keys/{kid}", headers=tokens["simadmin"], json={"active": False})
    assert client.get(f"{API}/sim/status", headers=h).status_code == 401                                 # deactivated key rejected (cache invalidated)
    assert client.delete(f"{API}/admin/api-keys/{kid}", headers=tokens["simadmin"]).status_code == 200


# ------------------------------------------------------------------------------------------------ network
def test_default_network_counts(client, rt):
    st = client.get(f"{API}/sim/status", headers=KEY).json()
    c = st["counts"]
    assert (c["substations"], c["power_transformers"], c["feeders"], c["distribution_transformers"], c["meters"], c["consumers"], c["solar"], c["bess"]) == \
           (10, 30, 50, 200, 2000, 2000, 10, 2)
    ties = client.get(f"{API}/switching/switches?type=switch&limit=2000", headers=KEY).json()["items"]
    assert sum(1 for s in ties if s["asset_id"].startswith("SW-TIE") and s["normally_open"] and s["state"] == "open") == 25
    for k in ("state", "sim_time", "wall_time", "speed", "tick_s", "meter_interval_s", "mqtt", "ws_clients", "counts", "totals", "main_app"):
        assert k in st
    for k in ("demand_kw", "demand_kvar", "generation_kw", "active_alarms", "active_outages", "active_scenarios"):
        assert k in st["totals"]


def test_hierarchy_matches_default(client):
    """DISCOM > Region > Zone > Circle > Division > Sub-division > Substation (counts 1/2/4/8/16/10)."""
    tree = client.get(f"{API}/network/hierarchy", headers=KEY).json()
    assert tree["level"] == "discom"
    regions = tree["children"]
    assert len(regions) == 1 and regions[0]["level"] == "region"
    zones = [z for r in regions for z in r["children"]]
    assert len(zones) == 2 and all(z["level"] == "zone" for z in zones)
    circles = [c for z in zones for c in z["children"]]
    divisions = [d for c in circles for d in c["children"]]
    subdivisions = [s for d in divisions for s in d["children"]]
    assert (len(circles), len(divisions), len(subdivisions)) == (4, 8, 16)
    assert tree["substation_count"] == 10
    z1 = [a["asset_id"] for sub in zones[0]["children"] for dv in sub["children"] for sd in dv["children"] for a in sd["substations"]]
    assert sorted(z1) == [f"SS{i:02d}" for i in range(1, 6)]      # SS01..SS05 in Zone 1


def test_assets_listing_and_detail(client):
    r = client.get(f"{API}/network/assets?type=feeder&limit=10&offset=5", headers=KEY).json()
    assert r["total"] == 50 and len(r["items"]) == 10 and r["offset"] == 5
    assert client.get(f"{API}/network/assets?limit=5000", headers=KEY).json()["limit"] == 1000        # clamp
    a = client.get(f"{API}/network/assets/FDR-SS01-01", headers=KEY).json()
    assert a["asset_type"] == "feeder" and a["upstream"]["asset_id"] == "ISO-SS01-01" and a["downstream_count"] >= 1
    assert a["geojson"]["type"] == "LineString" and a["synthetic"] is True and a["rated_a"] > 0
    dt = client.get(f"{API}/network/assets/DT-0001", headers=KEY).json()
    assert dt["rated_kva"] in (100, 160, 200, 315, 400, 500, 630, 1000) and dt["downstream_count"] >= 10   # 10 meters + next DT/switch
    assert sum(1 for d in dt["downstream"] if d["asset_type"] == "smart_meter") == 10
    assert client.get(f"{API}/network/assets/NOPE", headers=KEY).status_code == 404
    q = client.get(f"{API}/network/assets?q=SS03&type=substation", headers=KEY).json()
    assert q["total"] == 1 and q["items"][0]["asset_id"] == "SS03"
    for path, total in (("substations", 10), ("feeders", 50), ("meters", 2000), ("consumers", 2000), ("der", 12)):
        assert client.get(f"{API}/{path}?limit=1", headers=KEY).json()["total"] == total
    assert client.get(f"{API}/transformers?kind=power&limit=1", headers=KEY).json()["total"] == 30
    assert client.get(f"{API}/transformers?kind=distribution&limit=1", headers=KEY).json()["total"] == 200
    assert client.get(f"{API}/transformers?kind=bogus", headers=KEY).status_code == 422


def test_equipment_sizing_rule(client):
    """docs/04 §8: standard sizes and base-case peak loading within 45–92 %."""
    items = client.get(f"{API}/network/assets?type=distribution_transformer&limit=1000", headers=KEY).json()["items"]
    assert len(items) == 200
    for a in items:
        assert a["rated_kva"] in (100, 160, 200, 315, 400, 500, 630, 1000)
        pk = a["attrs"]["base_peak_kva"] / a["rated_kva"]
        assert 0.43 <= pk <= 0.93, (a["asset_id"], pk)
    assert sum(1 for a in items if a["attrs"]["base_peak_kva"] / a["rated_kva"] >= 0.8) >= 5     # some naturally reach warning


def test_topology_endpoint(client):
    t = client.get(f"{API}/network/topology", headers=KEY).json()
    types = {e["type"] for e in t["edges"]}
    assert {"feeds", "switch", "tie"} <= types
    ties = [e for e in t["edges"] if e["type"] == "tie"]
    assert len(ties) == 25 and all(e["state"] == "open" and e["normally_open"] for e in ties)
    assert all(n["asset_type"] not in ("smart_meter", "consumer") for n in t["nodes"])
    full = client.get(f"{API}/network/topology?include_meters=true", headers=KEY).json()
    assert len(full["nodes"]) > len(t["nodes"]) + 3900


def test_network_generate_requires_confirm(client, tokens):
    assert client.post(f"{API}/network/generate", headers=tokens["simadmin"], json={}).status_code == 422
    assert client.put(f"{API}/network/config", headers=tokens["simadmin"], json={"nonsense": 1}).status_code == 422
    assert client.put(f"{API}/network/config", headers=tokens["simadmin"], json={"feeders": 3}).status_code == 422   # feeders < substations


def test_small_network_generation_is_deterministic_and_configurable():
    from app.network.generator import build_network
    cfg = {"substations": 2, "zones": 1, "circles": 1, "divisions": 1, "feeders": 4, "distribution_transformers": 8, "meters": 40, "consumers": 40, "solar": 1, "bess": 1}
    a, b = build_network(cfg), build_network(cfg)
    assert a["counts"]["substation"] == 2 and a["counts"]["feeder"] == 4 and a["counts"]["distribution_transformer"] == 8 and a["counts"]["smart_meter"] == 40
    assert json.dumps(a["assets"], sort_keys=True) == json.dumps(b["assets"], sort_keys=True)
    assert build_network({**cfg, "seed": 7})["assets"][0]["lat"] != a["assets"][0]["lat"]


# ------------------------------------------------------------------------------------------------ telemetry
def test_latest_envelope_and_values_per_type(client, rt):
    tick(rt, 1, meters=True)
    seen = {}
    for at, keys in EXPECTED.items():
        r = client.get(f"{API}/telemetry/latest?asset_type={at}", headers=KEY).json()
        assert r["items"], at
        env = r["items"][0]
        for k in ("msg_id", "seq", "ts", "emitted_at", "source", "asset_id", "asset_type", "quality", "retained", "values"):
            assert k in env, (at, k)
        assert env["ts"].endswith("Z") and env["quality"] in ("good", "suspect", "bad", "stale")
        missing = keys - set(env["values"])
        assert not missing, (at, missing)
        seen[at] = len(r["items"])
    assert seen == {"substation": 10, "power_transformer": 30, "feeder": 50, "distribution_transformer": 200, "smart_meter": 2000, "solar_pv": 10, "bess": 2}
    one = client.get(f"{API}/telemetry/latest?asset_id=FDR-SS01-01", headers=KEY).json()["items"]
    assert len(one) == 1 and one[0]["source"] == "SIM-SCADA"
    by_fdr = client.get(f"{API}/telemetry/latest?feeder_id=FDR-SS01-01&asset_type=distribution_transformer", headers=KEY).json()["items"]
    assert len(by_fdr) == 4
    assert client.get(f"{API}/telemetry/latest?asset_type=smart_meter", headers=KEY).json()["items"][0]["source"] == "SIM-AMI"


def test_switch_status_envelopes(client, rt):
    rt.publish_switch_status()
    items = client.get(f"{API}/telemetry/latest?asset_type=circuit_breaker", headers=KEY).json()["items"]
    assert len(items) == 50
    assert items[0]["retained"] is True and items[0]["source"] == "SIM-SWITCH" and items[0]["values"]["state"] in ("open", "closed")


def test_stream_has_strictly_increasing_gapless_seq(client, rt):
    first = client.get(f"{API}/telemetry/stream?after_seq=0&limit=1", headers=KEY).json()
    start = rt.ring.last_seq
    tick(rt, 3)
    page = client.get(f"{API}/telemetry/stream?after_seq={start}&limit=5000", headers=KEY).json()
    seqs = [e["seq"] for e in page["items"]]
    assert len(seqs) >= 3 * 300 and seqs == list(range(start + 1, start + 1 + len(seqs)))   # contiguous: gaps would reveal lost messages
    assert page["next_seq"] == seqs[-1] and page["truncated"] is False
    ft = client.get(f"{API}/telemetry/stream?after_seq={start}&limit=500&asset_type=feeder", headers=KEY).json()
    assert ft["items"] and all(e["asset_type"] == "feeder" for e in ft["items"])
    assert client.get(f"{API}/telemetry/stream?limit=99999", headers=KEY).status_code == 422


def test_history_endpoints(client):
    cov = client.get(f"{API}/history/coverage", headers=KEY).json()
    assert cov["rows"] > 100_000 and cov["from"] < cov["to"]
    h = client.get(f"{API}/telemetry/history?asset_id=FDR-SS01-01&resolution=15m&fields=p_kw,v_pu,loading_pct", headers=KEY).json()
    assert h["resolution"] == "15m" and 90 <= h["count"] <= 100                              # 24 h @ 15 min
    assert set(h["points"][0]) == {"ts", "p_kw", "v_pu", "loading_pct"}
    hr = client.get(f"{API}/telemetry/history?asset_id=FDR-SS01-01&resolution=1h&fields=p_kw,energy_kwh", headers=KEY).json()
    assert hr["resolution"] == "1h" and 20 <= hr["count"] <= 26
    e = [p["energy_kwh"] for p in hr["points"]]
    assert e == sorted(e)                                                                    # cumulative register never decreases
    daily = client.get(f"{API}/telemetry/history?asset_id=SS01&resolution=1d&fields=p_kw&from={cov['from']}", headers=KEY).json()
    assert daily["resolution"] == "1d" and daily["count"] >= 3                                # 3 days of history seeded in tests
    m = client.get(f"{API}/telemetry/history?asset_id=MTR-000001&resolution=15m", headers=KEY).json()
    assert m["resolution"] == "1h"                                                           # meters are stored hourly -> honest resolution
    assert client.get(f"{API}/telemetry/history?asset_id=NOPE", headers=KEY).status_code == 404
    assert client.get(f"{API}/telemetry/history?asset_id=SS01&resolution=7m", headers=KEY).status_code == 422
    assert client.get(f"{API}/telemetry/history?asset_id=SS01&fields=bogus", headers=KEY).status_code == 422


def test_history_export_ndjson(client):
    r = client.get(f"{API}/telemetry/history/export?asset_types=feeder,substation&resolution=15m", headers=KEY)
    assert r.status_code == 200 and "ndjson" in r.headers["content-type"]
    lines = [json.loads(x) for x in r.text.strip().split("\n")]
    assert len(lines) >= 60 * 90
    e = lines[0]
    assert e["historical"] is True and e["seq"] == 0 and {"msg_id", "ts", "asset_id", "asset_type", "values"} <= set(e)
    assert {x["asset_type"] for x in lines} == {"feeder", "substation"}
    assert len({x["msg_id"] for x in lines}) == len(lines)                                   # deterministic, unique ids -> idempotent backfill
    assert client.get(f"{API}/telemetry/history/export?format=csv", headers=KEY).status_code == 422


# ------------------------------------------------------------------------------------------------ events / alarms
def test_events_cursor(client):
    all_ev = client.get(f"{API}/events?limit=1000", headers=KEY).json()
    assert all_ev["items"], "history should have produced events"
    ids = [e["event_id"] for e in all_ev["items"]]
    assert ids == sorted(ids, reverse=True)                                                  # newest first without cursor
    mid = sorted(ids)[len(ids) // 2]
    nxt = client.get(f"{API}/events?since_id={mid}&limit=1000", headers=KEY).json()
    nids = [e["event_id"] for e in nxt["items"]]
    assert nids == sorted(nids) and min(nids) > mid and nxt["next_since_id"] == max(nids)
    e = nxt["items"][0]
    assert {"event_id", "ts", "type", "severity", "asset_id", "asset_type", "title", "details"} <= set(e)
    assert e["severity"] in ("info", "warning", "major", "critical")
    typed = client.get(f"{API}/events?type=outage_started&limit=50", headers=KEY).json()["items"]
    assert typed and all(x["type"] == "outage_started" for x in typed)


def test_alarms_ack(client):
    items = client.get(f"{API}/alarms?state=all&limit=50", headers=KEY).json()["items"]
    assert items
    a = items[0]
    assert {"alarm_id", "raised_at", "cleared_at", "state", "asset_id", "asset_type", "type", "severity", "value", "threshold", "unit", "message", "acked"} <= set(a)
    assert client.get(f"{API}/alarms?state=bogus", headers=KEY).status_code == 422
    r = client.post(f"{API}/alarms/{a['alarm_id']}/ack", headers=KEY)
    assert r.status_code == 200 and r.json()["acked"] is True
    assert client.post(f"{API}/alarms/99999999/ack", headers=KEY).status_code == 404


# ------------------------------------------------------------------------------------------------ façades
def test_gis_facade(client):
    fc = client.get(f"{API}/gis/features?type=feeder,substation", headers=KEY).json()
    assert fc["type"] == "FeatureCollection" and len(fc["features"]) == 60 and fc["metadata"]["synthetic"] is True
    line = next(f for f in fc["features"] if f["properties"]["asset_id"] == "FDR-SS01-01")
    assert line["geometry"]["type"] == "LineString" and len(line["geometry"]["coordinates"]) == 5      # substation + 4 DTs
    for f in fc["features"]:
        if f["geometry"]["type"] == "Point":
            lon, lat = f["geometry"]["coordinates"]
            assert 18.0 < lat < 19.1 and 73.3 < lon < 74.4, "coordinates must stay around Pune (default centre)"
    bb = client.get(f"{API}/gis/features?type=substation&bbox=73.75,18.4,73.95,18.65", headers=KEY).json()["features"]
    assert 0 < len(bb) < 10
    assert client.get(f"{API}/gis/features?bbox=1,2", headers=KEY).status_code == 422
    layers = client.get(f"{API}/gis/layers", headers=KEY).json()
    assert next(x for x in layers if x["id"] == "feeders")["count"] == 50


def test_scada_facade(client):
    pts = client.get(f"{API}/scada/points?asset_type=feeder&limit=5", headers=KEY).json()
    assert pts["total"] == 50 and pts["items"][0]["tags"][0]["tag"].startswith("FDR-")
    lat = client.get(f"{API}/scada/latest?asset_type=feeder", headers=KEY).json()
    assert len(lat["items"]) == 50
    assert "items" in client.get(f"{API}/scada/alarms", headers=KEY).json()


def test_ami_facade(client, rt):
    m = client.get(f"{API}/ami/meters?limit=3", headers=KEY).json()
    assert m["total"] == 2000 and m["items"][0]["meter_id"].startswith("MTR-")
    rd = client.get(f"{API}/ami/readings?meter_id=MTR-000001&limit=100", headers=KEY).json()
    assert rd["items"] and rd["items"][-1]["interval_kwh"] is not None and rd["items"][-1]["interval_kwh"] >= 0
    iv = client.get(f"{API}/ami/meters/MTR-000001/intervals?interval=1h", headers=KEY).json()
    assert iv["interval"] == "1h" and len(iv["intervals"]) >= 20 and all(i["kwh"] is None or i["kwh"] >= 0 for i in iv["intervals"])
    assert client.get(f"{API}/ami/meters/NOPE/intervals", headers=KEY).status_code == 404
    assert "items" in client.get(f"{API}/ami/events", headers=KEY).json()


def test_oms_billing_erp_assetmgmt(client):
    o = client.get(f"{API}/oms/outages?state=all", headers=KEY).json()
    assert o["total"] >= 1 and {"outage_id", "asset_id", "start_ts", "state", "cause", "affected_consumers", "crew_status"} <= set(o["items"][0])
    one = client.get(f"{API}/oms/outages/{o['items'][0]['outage_id']}", headers=KEY).json()
    assert "consumer_ids" in one and one["affected_dts"]
    assert client.get(f"{API}/oms/outages?state=bogus", headers=KEY).status_code == 422
    b = client.get(f"{API}/billing/bills?limit=1000", headers=KEY).json()
    assert b["items"] and b["coverage"]
    metered = sum(i["metered_kwh"] for i in b["items"])
    billed = sum(i["billed_kwh"] for i in b["items"])
    assert 0.90 < billed / metered < 0.999, "billing must show a realistic commercial-loss gap vs metered energy"
    assert client.get(f"{API}/billing/consumers?limit=2", headers=KEY).json()["total"] == 2000
    assert client.get(f"{API}/billing/bills?month=2031-01", headers=KEY).json()["items"] == []
    wo = client.get(f"{API}/erp/work-orders?status=open", headers=KEY).json()
    assert wo["total"] > 0 and all(x["status"] == "open" for x in wo["items"])
    assert len(client.get(f"{API}/erp/materials", headers=KEY).json()["items"]) >= 5
    am = client.get(f"{API}/assetmgmt/assets?type=power_transformer&limit=5", headers=KEY).json()
    assert am["total"] == 30 and am["items"][0]["serial_no"] and am["items"][0]["impedance_pct"]
    assert client.get(f"{API}/assetmgmt/maintenance?limit=5", headers=KEY).json()["total"] > 0
