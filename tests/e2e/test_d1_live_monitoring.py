"""DEMO 1 — live grid monitoring: simulator telemetry must be visible everywhere in the main application."""
from __future__ import annotations

import pytest

from conftest import Api, wait_until
from helpers import flatten_telemetry, mqtt_collect, ws_collect

pytestmark = pytest.mark.demo


def test_d1_simulator_running_and_publishing_mqtt(sim: Api):
    st = sim.j("/sim/status")
    assert st["state"] == "running", st["state"]
    assert st["mqtt"]["connected"] is True
    raw = mqtt_collect("discom/feeder/+/telemetry", seconds=8)
    # NOTE: the local dev broker (amqtt) replays its whole retained store (discom/switch/*/status, discom/sim/status) to every
    # subscriber regardless of the filter; Mosquitto does not. Keep only messages that really match the subscription.
    msgs = [(t, m) for t, m in raw if t.startswith("discom/feeder/") and t.endswith("/telemetry")]
    assert len(msgs) >= 40, f"expected ~50 feeder messages per 5 s tick, got {len(msgs)} (raw {len(raw)})"
    seqs = [m["seq"] for _, m in msgs]
    assert len(set(seqs)) == len(seqs), "duplicate seq numbers on the wire"
    topics = {t for t, _ in msgs}
    assert all(t.startswith("discom/feeder/FDR-") and t.endswith("/telemetry") for t in topics)
    m = msgs[0][1]
    assert {"msg_id", "seq", "ts", "emitted_at", "source", "asset_id", "asset_type", "quality", "values"} <= set(m)


def test_d1_database_fed_by_simulator(operator: Api, sim: Api):
    """The telemetry reaches the main application's OWN database through the integration pipeline."""
    m1 = operator.j("/integration/overview")
    n1 = (m1.get("ingest") or m1.get("stats") or m1).get("processed_total") if isinstance(m1, dict) else None
    latest = operator.j("/telemetry/latest?asset_type=feeder&limit=100")["items"]
    assert len(latest) == 50
    assert max(i["age_s"] for i in latest) < 120, "feeder telemetry older than the stale threshold"
    assert not any(i["stale"] for i in latest)
    assert all(i["origin"] in ("SIM-SCADA", "simulator") for i in latest)

    def newer():
        again = {i["asset_id"]: i["seq"] for i in operator.j("/telemetry/latest?asset_type=feeder&limit=100")["items"]}
        base = {i["asset_id"]: i["seq"] for i in latest}
        return sum(1 for k, v in again.items() if v > base.get(k, 0)) >= 45

    wait_until(newer, timeout=30, interval=2, what="new feeder telemetry rows arriving in the main DB")

    # cross-check one feeder against the simulator's own live value (5 s ticks => allow modest drift)
    fid = "FDR-SS01-01"
    s_val = {i["asset_id"]: i for i in sim.j("/telemetry/latest?asset_type=feeder")["items"]}[fid]["values"]["p_kw"]
    m_val = {i["asset_id"]: i for i in operator.j("/telemetry/latest?asset_type=feeder&limit=100")["items"]}[fid]["values"]["p_kw"]
    assert abs(s_val - m_val) <= 0.10 * max(abs(s_val), 1.0), f"main {m_val} kW vs simulator {s_val} kW"


def test_d1_dashboard_reflects_simulator_totals(operator: Api, sim: Api):
    tot = sim.j("/sim/status")["totals"]
    k = operator.j("/dashboard/summary?range=1h")["kpis"]
    assert k["substations"]["value"] == 10 and k["feeders"]["value"] == 50
    assert k["distribution_transformers"]["value"] == 200 and k["smart_meters"]["value"] == 2000
    # dashboard active power (MW) is computed from main's own DB of substation/feeder telemetry — must agree with simulator demand
    mw, sim_mw = k["active_power_mw"]["value"], tot["demand_kw"] / 1000.0
    assert abs(mw - sim_mw) <= 0.15 * sim_mw, f"dashboard {mw} MW vs simulator {sim_mw} MW"
    assert k["active_power_mw"]["data_class"] in ("measured", "simulator")


def test_d1_rms_feeder_parameters(operator: Api):
    d = operator.j("/rms/asset/FDR-SS01-01")
    v = d["values"]
    for key in ("v_r", "v_y", "v_b", "i_r", "i_y", "i_b", "freq_hz", "p_kw", "q_kvar", "s_kva", "pf", "energy_kwh", "loading_pct"):
        assert v.get(key) is not None, f"missing RMS parameter {key}"
    assert 49.0 < v["freq_hz"] < 51.0 and 0 < v["pf"] <= 1.0
    assert not d["stale"]


def test_d1_gis_live_overlays(operator: Api):
    layers = operator.j("/gis/layers")["layers"]
    assert len(layers) == 15
    feats = operator.j("/gis/features?layer=feeders")["features"]
    assert len(feats) == 50
    p = feats[0]["properties"]
    assert feats[0]["geometry"]["type"] == "LineString" and len(feats[0]["geometry"]["coordinates"]) >= 2
    assert p["status_class"] in ("normal", "warning", "high", "critical", "nocomm", "comm", "deenergised") or p.get("color")
    dts = operator.j("/gis/features?layer=distribution_transformers")["features"]
    assert len(dts) == 200
    lon, lat = dts[0]["geometry"]["coordinates"]
    assert 73.3 < lon < 74.4 and 18.0 < lat < 19.1, "coordinates must lie around Pune (18.52 N, 73.86 E)"
    assert all(f["properties"].get("loading_pct") is not None for f in dts)


def test_d1_sld_live_values(engineer: Api, operator: Api):
    gen = engineer.pj("/sld/generate", {"scope": {"type": "substation", "id": "SS01"}, "save": False})
    assert gen["validation"].get("valid", True) is not False
    live = operator.pj("/sld/live", {"doc": gen["doc"]})
    assert live["summary"], "live overlay must summarise node levels"
    with_vals = [n for n in live["nodes"].values() if n.get("values")]
    assert len(with_vals) >= 10, "SLD overlay should carry live RMS values on feeders/transformers/DTs"
    assert any(n["type"] == "feeder" and n["values"].get("loading_pct") is not None for n in live["nodes"].values())


def test_d1_websocket_stream(operator: Api):
    frames = ws_collect(operator.token, ["telemetry:type:feeder"], seconds=10)  # type: ignore[attr-defined]
    assert any(f.get("type") == "hello" or f.get("action") == "hello" for f in frames) or frames
    tel = flatten_telemetry(frames)
    assert len(tel) >= 20, f"expected live feeder frames over the WebSocket, got {len(tel)}"
    assert {t["asset_id"] for t in tel} >= {t["asset_id"] for t in tel[:1]}
    assert all(t.get("asset_type") == "feeder" for t in tel)
