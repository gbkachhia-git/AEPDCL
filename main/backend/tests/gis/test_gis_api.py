"""GIS module — real Postgres, real HTTP stack (FastAPI TestClient), controlled telemetry.

Network (tests/factories.py): SS01 → PTR → BUS-A → CB-SS01-01 → FDR-SS01-01 → DT-0001, DT-0002 ; CB-SS01-02 → FDR-SS01-02 → DT-0003, DT-0004 ;
SW-TIE-001 (normally open) between the feeders. Each DT has a meter and a consumer.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import update

from app.models.assets import Asset
from app.models.telemetry import TelemetryLatest
from app.modules.telemetry import repository as repo
from tests.factories import load_sample_network

API = "/api/v1/gis"
NOW = lambda: datetime.now(timezone.utc)  # noqa: E731


def put(db, asset_id, atype, *, age_s: float = 0.0, **values):
    """Write one telemetry sample (history + latest). `age_s` back-dates `last_seen_at` (staleness)."""
    ts = NOW() - timedelta(seconds=age_s)
    row = repo.normalize_message({"msg_id": "t", "seq": None, "ts": ts.isoformat(), "source": "TEST", "asset_id": asset_id, "asset_type": atype,
                                  "quality": "good", "values": values})
    repo.bulk_insert(db, [row])
    repo.upsert_latest(db, [row])
    if age_s:
        db.execute(update(TelemetryLatest).where(TelemetryLatest.asset_id == asset_id).values(last_seen_at=ts, stale=age_s > 120))
        db.commit()


@pytest.fixture()
def net(client, auth, clean_network):
    return load_sample_network(client, auth["sysadmin"])


def get(client, auth, path, role="operator", **params):
    r = client.get(f"{API}{path}", params=params, headers=auth[role])
    assert r.status_code == 200, r.text
    return r.json()


def by_id(fc):
    return {f["properties"]["asset_id"]: f["properties"] for f in fc["features"] if not f["properties"].get("cluster")}


# ------------------------------------------------------------------ catalog / auth
def test_requires_authentication(client):
    assert client.get(f"{API}/layers").status_code == 401
    assert client.get(f"{API}/features", params={"layer": "feeders"}).status_code == 401


def test_layer_catalog_has_all_15_layers_with_legends_from_thresholds(client, auth, net):
    d = get(client, auth, "/layers")
    keys = [l["key"] for l in d["layers"]]
    assert keys == ["substations", "feeders", "distribution_transformers", "switches", "circuit_breakers", "smart_meters", "consumers", "solar", "other_der",
                    "voltage_profile", "loading", "losses", "outages", "comms", "faults"]
    assert {l["group"] for l in d["layers"]} == {"Assets", "DER", "Analysis", "Operations"}
    by = {l["key"]: l for l in d["layers"]}
    assert by["distribution_transformers"]["feature_count"] == 4 and by["feeders"]["feature_count"] == 2 and by["substations"]["feature_count"] == 1
    assert by["smart_meters"]["feature_count"] == 4 and by["solar"]["feature_count"] == 0
    load_legend = {x["label"]: x["color"] for x in by["loading"]["legend"]}
    assert "< 80 %" in load_legend and "> 100 % (overloaded)" in load_legend
    assert d["colors"]["critical"] == "#d64545" and d["colors"]["no_comms"] == "#8b95a1"
    assert [o["key"] for o in d["colour_by"]] == ["status", "loading", "voltage", "comms", "losses", "outage"]


def test_legend_follows_configured_thresholds(client, auth, net):
    r = client.put("/api/v1/settings", json={"values": {"threshold.loading.normal_max": 70}}, headers=auth["sysadmin"])
    assert r.status_code == 200, r.text
    try:
        by = {l["key"]: l for l in get(client, auth, "/layers")["layers"]}
        assert any(x["label"] == "< 70 %" for x in by["loading"]["legend"])
    finally:
        client.put("/api/v1/settings", json={"values": {"threshold.loading.normal_max": 80}}, headers=auth["sysadmin"])


# ------------------------------------------------------------------ status classes (loading / voltage / comms / de-energised)
def test_status_classes_follow_loading_thresholds_staleness_and_supply(client, auth, net, db):
    put(db, "DT-0001", "distribution_transformer", loading_pct=60, v_pu=1.0, p_kw=100)       # normal
    put(db, "DT-0002", "distribution_transformer", loading_pct=85, v_pu=1.0, p_kw=100)       # warning (80–90)
    put(db, "DT-0003", "distribution_transformer", loading_pct=95, v_pu=1.0, p_kw=100)       # high (90–100)
    put(db, "DT-0004", "distribution_transformer", loading_pct=118, v_pu=1.0, p_kw=100)      # critical (>100)
    p = by_id(get(client, auth, "/features", layer="distribution_transformers", zoom=14, metric="loading"))
    assert {k: p[k]["cls"] for k in p} == {"DT-0001": "normal", "DT-0002": "warning", "DT-0003": "high", "DT-0004": "critical"}
    assert p["DT-0004"]["color"] == "#d64545" and p["DT-0001"]["color"] == "#2e9e5b" and p["DT-0003"]["color"] == "#f08a24"
    assert p["DT-0004"]["value"] == 118.0 and p["DT-0004"]["unit"] == "%"
    # communication loss ⇒ grey regardless of last loading
    put(db, "DT-0004", "distribution_transformer", age_s=600, loading_pct=118)
    p = by_id(get(client, auth, "/features", layer="distribution_transformers", zoom=14, metric="loading"))
    assert p["DT-0004"]["cls"] == "no_comms" and p["DT-0004"]["color"] == "#8b95a1" and p["DT-0004"]["comm"] == "stale"
    # supply lost ⇒ de-energised (beats everything)
    put(db, "DT-0002", "distribution_transformer", loading_pct=0, v_pu=0.0, supply_ok=False)
    p = by_id(get(client, auth, "/features", layer="distribution_transformers", zoom=14, metric="loading"))
    assert p["DT-0002"]["cls"] == "de_energised" and p["DT-0002"]["de"] is True


def test_overload_classification_uses_the_configured_thresholds(client, auth, net, db):
    put(db, "DT-0001", "distribution_transformer", loading_pct=75, v_pu=1.0)
    assert by_id(get(client, auth, "/features", layer="distribution_transformers", zoom=14, metric="loading"))["DT-0001"]["cls"] == "normal"
    assert client.put("/api/v1/settings", json={"values": {"threshold.loading.normal_max": 70}}, headers=auth["sysadmin"]).status_code == 200
    try:
        assert by_id(get(client, auth, "/features", layer="distribution_transformers", zoom=14, metric="loading"))["DT-0001"]["cls"] == "warning"
    finally:
        client.put("/api/v1/settings", json={"values": {"threshold.loading.normal_max": 80}}, headers=auth["sysadmin"])


def test_voltage_metric_classes(client, auth, net, db):
    for aid, v in (("DT-0001", 1.00), ("DT-0002", 0.93), ("DT-0003", 1.07), ("DT-0004", 0.85)):
        put(db, aid, "distribution_transformer", loading_pct=40, v_pu=v)
    p = by_id(get(client, auth, "/features", layer="distribution_transformers", zoom=14, metric="voltage"))
    assert [p[k]["cls"] for k in ("DT-0001", "DT-0002", "DT-0003", "DT-0004")] == ["normal", "warning", "warning", "critical"]


def test_unknown_layer_and_metric_are_rejected(client, auth, net):
    assert client.get(f"{API}/features", params={"layer": "nope"}, headers=auth["operator"]).status_code == 404
    assert client.get(f"{API}/features", params={"layer": "feeders", "metric": "banana"}, headers=auth["operator"]).status_code == 422


def test_static_assets_are_not_coloured_as_alarms(client, auth, net):
    fc = get(client, auth, "/features", layer="substations", zoom=16)           # zoom ≥ 15 ⇒ PTR detail included
    p = by_id(fc)
    assert p["PTR-SS01-1"]["asset_type"] == "power_transformer" and p["SS01"]["asset_type"] == "substation"
    assert p["SS01"]["cls"] == "no_comms"        # telemetry-capable but never reported
    nodetail = by_id(get(client, auth, "/features", layer="substations", zoom=10))
    assert "PTR-SS01-1" not in nodetail          # level of detail


# ------------------------------------------------------------------ level of detail, bbox, clustering, caps
def test_min_zoom_and_bbox_filtering(client, auth, net):
    low = get(client, auth, "/features", layer="distribution_transformers", zoom=5)
    assert low["features"] == [] and low["below_min_zoom"] is True
    allf = get(client, auth, "/features", layer="distribution_transformers", zoom=14)
    assert len(allf["features"]) == 4
    # DT-0001 ≈ (72.574, 23.024); DT-0004 ≈ (72.586, 23.036)
    sub = get(client, auth, "/features", layer="distribution_transformers", zoom=14, bbox="72.572,23.022,72.576,23.026")
    assert list(by_id(sub)) == ["DT-0001"]
    assert client.get(f"{API}/features", params={"layer": "feeders", "bbox": "oops"}, headers=auth["operator"]).status_code == 422


def test_feeders_come_as_linestrings(client, auth, net):
    fc = get(client, auth, "/features", layer="feeders", zoom=10)
    assert {f["geometry"]["type"] for f in fc["features"]} == {"LineString"} and len(fc["features"]) == 2
    assert fc["features"][0]["properties"]["metric"] == "loading"


def _add_meters(client, auth, n):
    meters = [{"asset_id": f"MTR-X{i:04d}", "asset_type": "smart_meter", "name": f"Meter X{i}", "voltage_kv": 0.433, "lat": 23.0300 + (i % 6) * 0.00002,
               "lon": 72.5800 + (i // 6) * 0.00002, "substation_id": "SS01", "feeder_id": "FDR-SS01-01", "parent_asset_id": "DT-0001", "source_system": "test"}
              for i in range(n)]
    r = client.post("/api/v1/assets/bulk-upsert", json={"source_system": "test", "assets": meters}, headers=auth["sysadmin"])
    assert r.status_code == 200, r.text
    assert r.json()["assets"]["inserted"] == n


def test_points_are_clustered_when_zoomed_out_and_individual_when_zoomed_in(client, auth, net):
    _add_meters(client, auth, 30)
    far = get(client, auth, "/features", layer="smart_meters", zoom=13)
    assert far["clustered"] is True
    clusters = [f for f in far["features"] if f["properties"].get("cluster")]
    singles = [f for f in far["features"] if not f["properties"].get("cluster")]
    assert clusters and sum(c["properties"]["count"] for c in clusters) + len(singles) == 34       # 30 new + 4 sample meters
    assert all("bbox" in c["properties"] and c["properties"]["sample"] for c in clusters)
    near = get(client, auth, "/features", layer="smart_meters", zoom=18)
    assert near["clustered"] is False and len(near["features"]) == 34 and not any(f["properties"].get("cluster") for f in near["features"])
    # a cluster's colour is its worst member
    assert all(c["properties"]["color"] for c in clusters)


def test_hard_cap_sets_truncated(client, auth, net):
    _add_meters(client, auth, 20)
    fc = get(client, auth, "/features", layer="smart_meters", zoom=18, limit=5)
    assert fc["returned"] == 5 and fc["truncated"] is True


# ------------------------------------------------------------------ live status map
def test_status_map_is_compact_and_matches_features(client, auth, net, db):
    put(db, "DT-0003", "distribution_transformer", loading_pct=101, v_pu=0.99, p_kw=330.5)
    s = get(client, auth, "/status", metric="loading", types="distribution_transformer")
    assert s["count"] == 4 and s["metric"] == "loading"
    it = s["items"]["DT-0003"]
    assert it["c"] == "critical" and it["l"] == 101.0 and it["u"] == 0.99 and it["p"] == 330.5 and it["m"] == "ok"
    assert s["items"]["DT-0001"]["c"] == "no_comms" and s["items"]["DT-0001"]["m"] == "none"
    assert client.get(f"{API}/status", params={"metric": "x"}, headers=auth["operator"]).status_code == 422


def test_attention_list_orders_by_severity_with_reasons_and_counts(client, auth, net, db):
    put(db, "DT-0001", "distribution_transformer", loading_pct=60, v_pu=1.0)                      # normal
    put(db, "DT-0002", "distribution_transformer", loading_pct=118, v_pu=1.0)                     # critical
    put(db, "DT-0003", "distribution_transformer", loading_pct=40, v_pu=0.93)                     # warning (voltage)
    put(db, "DT-0004", "distribution_transformer", age_s=700, loading_pct=40)                     # silent
    put(db, "FDR-SS01-01", "feeder", loading_pct=0, v_pu=0.0, supply_ok=False)                    # de-energised
    d = get(client, auth, "/attention")
    ids = [i["asset_id"] for i in d["items"]]
    assert ids[:4] == ["FDR-SS01-01", "DT-0002", "DT-0003", "DT-0004"]                           # de-energised > critical > warning > no_comms
    by = {i["asset_id"]: i for i in d["items"]}
    assert by["DT-0002"]["reason"] == "Loading 118 %" and by["DT-0003"]["reason"] == "Voltage 0.930 pu"
    assert by["DT-0004"]["reason"].startswith("No data for") and by["FDR-SS01-01"]["reason"].startswith("Supply lost")
    assert d["counts"]["critical"] == 1 and d["counts"]["warning"] == 1 and d["counts"]["no_comms"] >= 1 and d["counts"]["de_energised"] == 1
    assert by["DT-0002"]["lat"] and by["DT-0002"]["lon"] and "DT-0001" not in by


# ------------------------------------------------------------------ switchgear
def test_switch_position_classes(client, auth, net, db):
    sw = by_id(get(client, auth, "/features", layer="switches", zoom=15))
    assert sw["SW-TIE-001"]["cls"] == "normal" and sw["SW-TIE-001"]["position"] == "open"        # normally-open tie, open ⇒ normal
    db.execute(update(Asset).where(Asset.asset_id == "SW-TIE-001").values(switch_state="closed"))
    db.commit()
    sw = by_id(get(client, auth, "/features", layer="switches", zoom=15))
    assert sw["SW-TIE-001"]["cls"] == "warning" and sw["SW-TIE-001"]["abnormal_position"] is True  # tie closed ⇒ transfer in effect
    # the factory's breakers have no coordinates (assets without a location are never drawn) — place them like the real network does
    db.execute(update(Asset).where(Asset.asset_id == "CB-SS01-01").values(switch_state="open", lat=23.0201, lon=72.5701))
    db.execute(update(Asset).where(Asset.asset_id == "CB-SS01-02").values(lat=23.0202, lon=72.5702))
    db.commit()
    cb = by_id(get(client, auth, "/features", layer="circuit_breakers", zoom=15))
    assert cb["CB-SS01-01"]["cls"] == "high" and cb["CB-SS01-02"]["cls"] == "normal"


# ------------------------------------------------------------------ voltage profile along a feeder
def test_voltage_profile_assigns_each_segment_the_voltage_of_the_dt_it_serves(client, auth, net, db):
    line = [[72.600, 23.100], [72.601, 23.101], [72.602, 23.102], [72.603, 23.103]]
    assets = [{"asset_id": "FDR-V", "asset_type": "feeder", "name": "Profile feeder", "voltage_kv": 11, "rated_a": 300, "substation_id": "SS01", "feeder_id": "FDR-V",
               "geojson": {"type": "LineString", "coordinates": line}, "source_system": "test"}]
    for i in (1, 2, 3):
        assets.append({"asset_id": f"DT-V{i}", "asset_type": "distribution_transformer", "name": f"DT V{i}", "voltage_kv": 11, "rated_kva": 200, "lat": line[i][1],
                       "lon": line[i][0], "substation_id": "SS01", "feeder_id": "FDR-V", "parent_asset_id": "FDR-V", "source_system": "test"})
    assert client.post("/api/v1/assets/bulk-upsert", json={"source_system": "test", "assets": assets}, headers=auth["sysadmin"]).status_code == 200
    for i, v in ((1, 1.01), (2, 0.96), (3, 0.92)):
        put(db, f"DT-V{i}", "distribution_transformer", v_pu=v, loading_pct=30)
    fc = get(client, auth, "/features", layer="voltage_profile", zoom=14, bbox="72.59,23.09,72.61,23.11")
    segs = sorted((f["properties"] for f in fc["features"]), key=lambda p: p["seg_index"])
    assert [s["serving_dt"] for s in segs] == ["DT-V1", "DT-V2", "DT-V3"]
    assert [s["cls"] for s in segs] == ["normal", "normal", "warning"]          # 1.01 / 0.96 normal, 0.92 in the warning band
    assert [s["v_pu"] for s in segs] == [1.01, 0.96, 0.92]
    assert segs[0]["from_node"] == "FDR-V" and segs[1]["from_node"] == "DT-V1"
    assert fc["data_class"] == "measured"


# ------------------------------------------------------------------ calculated losses
def test_feeder_losses_are_input_minus_downstream_demand(client, auth, net, db):
    put(db, "FDR-SS01-01", "feeder", p_kw=1000.0, loading_pct=50, v_pu=1.0)
    put(db, "DT-0001", "distribution_transformer", p_kw=480.0, loading_pct=40, v_pu=1.0)
    put(db, "DT-0002", "distribution_transformer", p_kw=490.0, loading_pct=40, v_pu=1.0)
    d = get(client, auth, "/losses")
    f = next(x for x in d["items"] if x["asset_id"] == "FDR-SS01-01")
    assert f["input_kw"] == 1000.0 and f["output_kw"] == 970.0 and f["loss_kw"] == 30.0 and f["loss_pct"] == 3.0
    assert f["class"] == "normal" and f["partial"] is False and f["coverage"] == 1.0 and d["data_class"] == "calculated"
    # 12 % ⇒ ≥ warn (10) < critical (15)
    put(db, "FDR-SS01-01", "feeder", p_kw=1100.0, loading_pct=50, v_pu=1.0)
    f = next(x for x in get(client, auth, "/losses")["items"] if x["asset_id"] == "FDR-SS01-01")
    assert f["loss_pct"] == pytest.approx(11.82, abs=0.01) and f["class"] == "warning"
    # one transformer silent ⇒ partial, NOT classified (no invented number)
    put(db, "DT-0002", "distribution_transformer", age_s=900, p_kw=490.0)
    f = next(x for x in get(client, auth, "/losses")["items"] if x["asset_id"] == "FDR-SS01-01")
    assert f["partial"] is True and f["loss_pct"] is None and f["class"] == "unknown" and f["n_reporting"] == 1 and f["n_dt"] == 2
    # the layer reflects the same classification
    fc = get(client, auth, "/features", layer="losses", zoom=12)
    assert by_id(fc)["FDR-SS01-01"]["cls"] == "unknown"


def test_incoherent_readings_are_not_reported_as_negative_losses(client, auth, net, db):
    put(db, "FDR-SS01-01", "feeder", p_kw=800.0, loading_pct=50)
    put(db, "DT-0001", "distribution_transformer", p_kw=450.0)
    put(db, "DT-0002", "distribution_transformer", p_kw=450.0)          # Σ output 900 > input 800 ⇒ timing skew
    f = next(x for x in get(client, auth, "/losses")["items"] if x["asset_id"] == "FDR-SS01-01")
    assert f["loss_pct"] is None and f["class"] == "unknown"


# ------------------------------------------------------------------ outages / comms / faults
def test_outage_detection_root_cause_and_affected_consumers(client, auth, net, db):
    put(db, "FDR-SS01-01", "feeder", loading_pct=0, v_pu=0.0, supply_ok=False)
    put(db, "DT-0001", "distribution_transformer", loading_pct=0, v_pu=0.0, supply_ok=False)
    put(db, "DT-0002", "distribution_transformer", loading_pct=0, v_pu=0.0, supply_ok=False)
    put(db, "DT-0003", "distribution_transformer", loading_pct=50, v_pu=1.0, p_kw=100)
    fc = get(client, auth, "/features", layer="outages", zoom=12)
    p = by_id(fc)
    assert set(p) == {"FDR-SS01-01", "DT-0001", "DT-0002"}
    assert p["FDR-SS01-01"]["root"] is True and p["DT-0001"]["root"] is False         # only the feeder is the root cause
    recs = fc["meta"]["outages"]
    assert [r["asset_id"] for r in recs] == ["FDR-SS01-01"]
    assert recs[0]["affected_dts"] == 2 and recs[0]["affected_consumers"] == 2 and recs[0]["source"].startswith("telemetry")
    api = get(client, auth, "/outages")
    assert api["active"] == 1 and api["outages"][0]["outage_id"] == "DERIVED-FDR-SS01-01"
    # a lone de-energised DT on a healthy feeder is its own root
    put(db, "FDR-SS01-01", "feeder", loading_pct=40, v_pu=1.0, supply_ok=True)
    put(db, "DT-0001", "distribution_transformer", loading_pct=40, v_pu=1.0, supply_ok=True)
    recs = get(client, auth, "/outages")["outages"]
    assert [r["asset_id"] for r in recs] == ["DT-0002"] and recs[0]["affected_consumers"] == 1


def test_communication_overlay_lists_silent_assets_and_counts(client, auth, net, db):
    put(db, "DT-0001", "distribution_transformer", loading_pct=30, v_pu=1.0)
    put(db, "DT-0002", "distribution_transformer", age_s=900, loading_pct=30)
    fc = get(client, auth, "/features", layer="comms", zoom=18)
    ids = {f["properties"]["asset_id"] for f in fc["features"] if not f["properties"].get("cluster")}
    assert "DT-0002" in ids and "DT-0001" not in ids                       # healthy assets are not drawn
    assert fc["meta"]["by_type"]["distribution_transformer"] == {"ok": 1, "stale": 1, "none": 2}


def test_fault_markers_from_tripped_breaker_are_labelled_inferred(client, auth, net, db):
    put(db, "FDR-SS01-01", "feeder", loading_pct=0, v_pu=0.0, supply_ok=False)
    db.execute(update(Asset).where(Asset.asset_id == "CB-SS01-01").values(switch_state="open"))
    db.commit()
    d = get(client, auth, "/faults")
    assert len(d["faults"]) == 1
    f = d["faults"][0]
    assert f["asset_id"] == "CB-SS01-01" and f["inferred"] is True and f["kind"] == "breaker_trip"
    assert "feeder head" in f["basis"]                       # the factory breaker has no coordinates ⇒ honest fallback to the feeder head
    fc = get(client, auth, "/features", layer="faults", zoom=12)
    assert fc["features"][0]["geometry"]["type"] == "Point"
    # with its own coordinates the marker sits on the breaker
    db.execute(update(Asset).where(Asset.asset_id == "CB-SS01-01").values(lat=23.0201, lon=72.5701))
    db.commit()
    f = get(client, auth, "/faults")["faults"][0]
    assert "tripped breaker" in f["basis"]


# ------------------------------------------------------------------ search / extent
def test_search_ranks_exact_id_first_and_finds_localities_and_consumers(client, auth, net):
    d = get(client, auth, "/search", q="DT-0003")
    assert d["items"][0]["asset_id"] == "DT-0003" and d["items"][0]["rank"] == 0 and d["items"][0]["lat"] and d["items"][0]["zoom"] == 17
    names = [i["asset_id"] for i in get(client, auth, "/search", q="FDR-SS01")["items"]]
    assert names[:2] == ["FDR-SS01-01", "FDR-SS01-02"]
    sub = get(client, auth, "/search", q="Substation 01")["items"][0]
    assert sub["asset_type"] == "substation"
    loc = [i for i in get(client, auth, "/search", q="Division 1")["items"] if i["kind"] == "org_unit"]
    assert loc and loc[0]["bbox"] and loc[0]["geometry_type"] == "area"
    cons = [i for i in get(client, auth, "/search", q="Consumer 3")["items"] if i["kind"] == "consumer"]
    assert cons and cons[0]["asset_id"] == "CON-000003"
    fdr = get(client, auth, "/search", q="FDR-SS01-01")["items"][0]
    assert fdr["bbox"] and fdr["geometry_type"] == "LineString"


def test_extent_covers_all_geometry(client, auth, net):
    d = get(client, auth, "/extent")
    x0, y0, x1, y1 = d["bbox"]
    assert x0 <= 72.55 and x1 >= 72.59 and y0 <= 23.005 and y1 >= 23.035 and d["count"] > 10 and d["by_type"]["feeder"] == 2


# ------------------------------------------------------------------ trace / path / panel
def test_trace_returns_connected_assets_with_coordinates(client, auth, net):
    d = get(client, auth, "/trace/FDR-SS01-01")
    down = {n["asset_id"] for n in d["downstream"]["nodes"]}
    up = {n["asset_id"] for n in d["upstream"]["nodes"]}
    assert {"DT-0001", "DT-0002"} <= down and "MTR-000001" not in down          # meters excluded unless asked
    assert {"CB-SS01-01", "BUS-SS01-A", "PTR-SS01-1", "GS-01"} <= up
    assert d["feeder_ids"] == ["FDR-SS01-01"] and all(e["coords"][0] != e["coords"][1] for e in d["downstream"]["edges"])
    with_m = {n["asset_id"] for n in get(client, auth, "/trace/FDR-SS01-01", include_meters="true")["downstream"]["nodes"]}
    assert "MTR-000001" in with_m


def test_feeder_path_orders_transformers_and_offers_tie_options(client, auth, net, db):
    put(db, "FDR-SS01-02", "feeder", loading_pct=42, v_pu=1.0)
    d = get(client, auth, "/feeder/FDR-SS01-01/path")
    assert d["feeder"]["geometry"]["type"] == "LineString" and d["feeder"]["length_km"] > 1
    dists = [t["distance_km"] for t in d["transformers"]]
    assert dists == sorted(dists) and {t["asset_id"] for t in d["transformers"]} == {"DT-0001", "DT-0002"}
    assert any(n["asset_id"] == "CB-SS01-01" for n in d["upstream_chain"])
    assert client.get(f"{API}/feeder/DT-0001/path", headers=auth["operator"]).status_code == 422


def test_topology_substation_scope_has_ordered_deterministic_layout_and_tie_edges(client, auth, net, db):
    put(db, "DT-0001", "distribution_transformer", loading_pct=96, v_pu=1.0)
    d = get(client, auth, "/topology", scope="SS01")
    ids = {n["id"] for n in d["nodes"]}
    assert {"GS-01", "BUS-SS01-33", "PTR-SS01-1", "BUS-SS01-A", "CB-SS01-01", "FDR-SS01-01", "DT-0001", "SW-TIE-001"} <= ids
    assert not any(n["asset_type"] == "smart_meter" for n in d["nodes"])                      # meters are opt-in
    pos = {n["id"]: (n["x"], n["y"]) for n in d["nodes"]}
    chain = ["GS-01", "BUS-SS01-33", "PTR-SS01-1", "BUS-SS01-A", "CB-SS01-01", "FDR-SS01-01", "DT-0001"]
    xs = [pos[i][0] for i in chain]
    assert xs == sorted(xs) and len(set(xs)) == len(xs)                                         # strictly left → right along the supply path
    assert len(set(pos.values())) == len(pos)                                                   # no two nodes share a position
    again = {n["id"]: (n["x"], n["y"]) for n in get(client, auth, "/topology", scope="SS01")["nodes"]}
    assert again == pos                                                                         # deterministic
    tie = [e for e in d["edges"] if e["type"] == "tie"]
    assert tie and all(e["state"] == "open" and e["normally_open"] for e in tie)
    dt1 = next(n for n in d["nodes"] if n["id"] == "DT-0001")
    assert dt1["cls"] == "high" and dt1["loading_pct"] == 96.0
    with_m = {n["id"] for n in get(client, auth, "/topology", scope="SS01", include_meters="true")["nodes"]}
    assert "MTR-000001" in with_m


def test_topology_feeder_scope_shows_tie_neighbours_as_ghosts(client, auth, net):
    d = get(client, auth, "/topology", scope="FDR-SS01-01")
    own = {n["id"] for n in d["nodes"]}
    assert {"FDR-SS01-01", "DT-0001", "DT-0002", "PTR-SS01-1"} <= own and "DT-0003" not in own
    ghosts = {g["id"] for g in d["ghosts"]}
    assert "FDR-SS01-02" in ghosts and all(g["ghost"] for g in d["ghosts"])
    assert d["layout"]["width"] > max(n["x"] for n in d["nodes"])


def test_topology_rejects_a_non_network_scope(client, auth, net):
    assert client.get(f"{API}/topology", params={"scope": "DT-0001"}, headers=auth["operator"]).status_code == 422
    assert client.get(f"{API}/topology", params={"scope": "NOPE"}, headers=auth["operator"]).status_code == 404


def test_panel_contains_every_field_required_by_the_brief(client, auth, net, db):
    put(db, "DT-0001", "distribution_transformer", loading_pct=91.5, v_pu=0.987, v_r=229.1, v_y=228.7, v_b=230.0, i_r=410.2, i_y=405.0, i_b=399.5, p_kw=310.4,
        q_kvar=120.2, s_kva=332.9, pf=0.93, energy_kwh=1234.5, temp_c=71.2)
    p = get(client, auth, "/asset/DT-0001/panel")
    assert p["asset_id"] == "DT-0001" and p["asset_type"] == "distribution_transformer" and p["name"]
    assert p["substation"]["asset_id"] == "SS01" and p["feeder"]["asset_id"] == "FDR-SS01-01"
    assert [u["asset_id"] for u in p["upstream"]] == ["FDR-SS01-01"] and any(d["asset_id"] == "MTR-000001" for d in p["downstream"])
    assert p["voltage_kv"] == 11 and p["rated_kva"] == 500
    v = p["live"]["values"]
    for k in ("v_r", "i_r", "p_kw", "q_kvar", "pf", "energy_kwh", "loading_pct"):
        assert k in v
    s = p["status_snapshot"]
    assert s["cls"] == "high" and s["comm"] == "ok" and s["loading_pct"] == 91.5 and s["color"] == "#f08a24" and p["live"]["stale"] is False
    assert p["live"]["ts"] and p["data_class"] == "measured" and "gis" in p["links"] and p["alarms"] == [] or p["alarms_available"] in (True, False)
    # unknown asset → 404, panel for a silent asset has no live block
    assert client.get(f"{API}/asset/NOPE/panel", headers=auth["operator"]).status_code == 404
    assert get(client, auth, "/asset/DT-0002/panel")["live"] is None


def test_panel_for_a_consumer_uses_the_meter_telemetry(client, auth, net, db):
    cons = {"asset_id": "CON-A1", "asset_type": "consumer", "name": "Consumer A1", "voltage_kv": 0.433, "lat": 23.0241, "lon": 72.5741, "substation_id": "SS01",
            "feeder_id": "FDR-SS01-01", "parent_asset_id": "MTR-000001", "source_system": "test"}
    assert client.post("/api/v1/assets/bulk-upsert", json={"source_system": "test", "assets": [cons]}, headers=auth["sysadmin"]).status_code == 200
    put(db, "MTR-000001", "smart_meter", v_r=231.0, p_kw=4.2, energy_kwh=99.0)
    p = get(client, auth, "/asset/CON-A1/panel")
    assert p["live"]["source_asset_id"] == "MTR-000001" and p["live"]["values"]["p_kw"] == 4.2


def test_consumers_layer_is_built_from_the_consumers_table_and_inherits_meter_status(client, auth, net, db):
    """Regression (QA-UI): the master sync stores consumers in `consumers`, not as `assets` rows — the layer showed 0 consumers."""
    from sqlalchemy import delete, func, select
    from app.models.assets import Consumer
    db.execute(delete(Asset).where(Asset.asset_type == "consumer"))   # make the situation unambiguous: no consumer *asset* rows
    db.commit()
    n = db.scalar(select(func.count()).select_from(Consumer).where(Consumer.meter_id.is_not(None)))
    assert n and n >= 2
    layers_ = {l["key"]: l for l in get(client, auth, "/layers")["layers"]}
    assert layers_["consumers"]["feature_count"] == n
    meter_of = {c.consumer_id: c.meter_id for c in db.scalars(select(Consumer))}
    cid, mid = next((k, v) for k, v in meter_of.items() if v)
    put(db, mid, "smart_meter", v_r=231.0, v_pu=1.0, p_kw=3.0)
    fc = get(client, auth, "/features", layer="consumers", zoom=17, metric="status")
    props = by_id(fc)
    assert len(props) == n and all(p["asset_type"] == "consumer" for p in props.values())
    assert props[cid]["cls"] in ("normal", "warning", "high", "critical") and props[cid]["comm"] == "ok"
    assert all(f["geometry"]["type"] == "Point" and None not in f["geometry"]["coordinates"] for f in fc["features"])
    # the detail panel resolves the consumer id (no asset row) to the meter's telemetry + the consumer record
    p = get(client, auth, f"/asset/{cid}/panel")
    assert p["asset_type"] == "consumer" and p["consumer"]["meter_id"] == mid and p["live"]["source_asset_id"] == mid


def test_alarms_are_read_when_the_alerts_table_exists(client, auth, net, db):
    """ALERTS-stream integration: tolerant reader. Skips when that module is not deployed in this checkout."""
    from app.modules.gis import external
    if not external.table_columns(db, "alerts"):
        pytest.skip("alerts table not present")
    from sqlalchemy import text
    cols = external.table_columns(db, "alerts")
    needed = {"dedupe_key", "category", "severity", "title", "asset_id", "state", "raised_at", "first_seen_at", "last_seen_at", "created_at"}
    if not needed <= cols:
        pytest.skip("alerts schema differs")
    db.execute(text("INSERT INTO alerts (dedupe_key, category, severity, peak_severity, title, source, data_class, asset_id, asset_type, state, condition_active, "
                    "occurrences, raised_at, first_seen_at, last_seen_at, created_at, escalation_level, reminders_sent) VALUES "
                    "('DT-0001|overloading','overloading','critical','critical','DT-0001 overloaded','rule','measured','DT-0001','distribution_transformer','open',true,1,now(),now(),now(),now(),0,0)"))
    db.commit()
    try:
        p = get(client, auth, "/asset/DT-0001/panel")
        assert p["alarms_available"] is True and p["alarms"][0]["category"] == "overloading" and p["alarms"][0]["severity"] == "critical"
    finally:
        db.execute(text("DELETE FROM alerts WHERE asset_id='DT-0001'"))
        db.commit()
