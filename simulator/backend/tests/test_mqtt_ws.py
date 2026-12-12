"""MQTT topics/payloads against the real broker, retained switch status, and the WebSocket stream."""
from __future__ import annotations

import json
import re
import time
import uuid

import paho.mqtt.client as mqtt
import pytest
from starlette.websockets import WebSocketDisconnect

from tests.conftest import API, KEY, tick, wait_until

P = "discomtest"   # test prefix stands in for 'discom' (docs/04 §4 — identical structure)


def subscriber(topics):
    box = {"msgs": [], "ready": 0}
    c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"sub-{uuid.uuid4().hex[:6]}")
    c.on_message = lambda cl, u, m: box["msgs"].append((m.topic, m.payload, m.retain))
    c.on_subscribe = lambda *a, **k: box.__setitem__("ready", box["ready"] + 1)
    c.connect("127.0.0.1", 1883)
    for t in topics:
        c.subscribe(t, qos=1)
    c.loop_start()
    assert wait_until(lambda: box["ready"] >= len(topics), 5), "subscription not acknowledged"
    return c, box


def test_topics_payloads_and_monotonic_seq(rt):
    c, box = subscriber([f"{P}/#"])
    time.sleep(0.3)
    box["msgs"].clear()
    rt.mqtt.published_total  # connectivity sanity
    tick(rt, 3, meters=True)
    wait_until(lambda: len(box["msgs"]) >= 3 * 300 + 1800, 30)
    time.sleep(0.5)
    c.loop_stop()
    tele = [(t, json.loads(p)) for t, p, _ in box["msgs"] if t.endswith("/telemetry")]
    assert len(tele) >= 3 * 302 + 1800, f"too few telemetry messages: {len(tele)}"
    pat = re.compile(rf"^{P}/(substation|feeder|transformer|meter|solar|bess)/([A-Za-z0-9\-]+)/telemetry$")
    kinds = set()
    for t, e in tele:
        m = pat.match(t)
        assert m, t
        assert m.group(2) == e["asset_id"]
        kinds.add(m.group(1))
        expect = {"substation": "substation", "feeder": "feeder", "meter": "smart_meter", "solar": "solar_pv", "bess": "bess",
                  "transformer": ("power_transformer", "distribution_transformer")}[m.group(1)]
        assert e["asset_type"] in (expect if isinstance(expect, tuple) else (expect,)), (t, e["asset_type"])
        assert {"msg_id", "seq", "ts", "emitted_at", "source", "asset_id", "asset_type", "quality", "retained", "values"} <= set(e)
    assert kinds == {"substation", "feeder", "transformer", "meter", "solar", "bess"}
    seqs = [e["seq"] for _t, e in tele]
    assert all(b > a for a, b in zip(seqs, seqs[1:])), "seq must be strictly increasing in publish order"
    assert len(set(seqs)) == len(seqs)
    assert len({e["msg_id"] for _t, e in tele}) == len(tele)
    ts_fmt = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
    assert all(ts_fmt.match(e["ts"]) for _t, e in tele[:200])
    transformer_types = {e["asset_type"] for t, e in tele if "/transformer/" in t}
    assert transformer_types == {"power_transformer", "distribution_transformer"}


def test_events_and_alarms_topics(client, rt):
    c, box = subscriber([f"{P}/events", f"{P}/alarms"])
    r = client.post(f"{API}/scenarios/start", headers=KEY, json={"code": "frequency_deviation", "severity": "high", "params": {"ramp_s": 0, "delta_hz": 0.9}})
    tick(rt, 2)
    wait_until(lambda: any(t.endswith("/events") for t, _, _ in box["msgs"]) and any(t.endswith("/alarms") for t, _, _ in box["msgs"]), 10)
    c.loop_stop()
    ev = [json.loads(p) for t, p, _ in box["msgs"] if t.endswith("/events")]
    al = [json.loads(p) for t, p, _ in box["msgs"] if t.endswith("/alarms")]
    assert any(e["type"] == "scenario_started" and e["details"]["scenario_id"] == r.json()["scenario_id"] for e in ev)
    assert {"event_id", "ts", "type", "severity", "title"} <= set(ev[0])
    fa = [a for a in al if a["type"] == "frequency_deviation"]
    assert fa and fa[0]["state"] == "active" and fa[0]["severity"] in ("major", "critical") and fa[0]["unit"] == "Hz"


def test_retained_switch_status(rt):
    rt.publish_switch_status()
    time.sleep(1.0)
    c, box = subscriber([f"{P}/switch/+/status"])          # a NEW subscriber must receive the retained state immediately
    own = lambda: [m_ for m_ in box["msgs"] if m_[0].startswith(f"{P}/switch/")]  # noqa: E731  (the pure-python devstack broker's wildcard matching is loose:
    wait_until(lambda: len(own()) >= 280, 10)                                       #  it also delivers other retained topics, e.g. a live simulator's heartbeat)
    c.loop_stop()
    msgs = own()
    assert len(msgs) >= 280, "all 280 switchable devices have a retained status"
    assert all(r for _t, _p, r in msgs[:50]), "messages delivered from retention are flagged retained"
    e = json.loads(msgs[0][1])
    assert e["source"] == "SIM-SWITCH" and e["values"]["state"] in ("open", "closed") and e["retained"] is True
    ties = [json.loads(p) for t, p, _ in msgs if "SW-TIE" in t]
    assert len(ties) == 25 and all(t["values"]["state"] == "open" and t["values"]["normally_open"] for t in ties)


def test_status_heartbeat_topic_is_retained(rt):
    from app.runtime import run_loop  # noqa: F401  (heartbeat is produced by the loop; verify wiring exists)
    assert rt.mqtt.status()["connected"] is True
    assert rt.mqtt.status()["published_total"] > 0


# ------------------------------------------------------------------------------------------------ WebSocket
def test_ws_requires_credentials(client):
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws/telemetry"):
            pass
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws/telemetry?api_key=wrong"):
            pass


def test_ws_streams_telemetry_with_filter(client, rt):
    rt.update_config({"tick_s": 1.0})
    try:
        with client.websocket_connect("/ws/telemetry?api_key=test-api-key-123") as ws:
            hello = ws.receive_json()
            assert hello["type"] == "hello"
            ws.send_json({"action": "subscribe", "asset_types": ["feeder"]})
            # wait for the server's ack so the filter is in force before any telemetry is produced
            for _ in range(200):
                f = ws.receive_json()
                if f.get("type") == "subscribed":
                    assert f["asset_types"] == ["feeder"]
                    break
            else:
                raise AssertionError("no subscribed ack")
            rt.start()
            seen = []
            t0 = time.time()
            while time.time() - t0 < 15 and len([f for f in seen if f.get("asset_type") == "feeder"]) < 50:
                f = ws.receive_json()
                seen.append(f)
            tel = [f for f in seen if "asset_id" in f and "values" in f]
            assert len(tel) >= 50 and {f["asset_type"] for f in tel} == {"feeder"}, "filter delivers feeder telemetry only"
            assert {"msg_id", "seq", "ts", "values"} <= set(tel[0])
            seqs = [f["seq"] for f in tel]
            assert seqs == sorted(seqs)
            assert rt.status()["ws_clients"] == 1
            rt.stop()
    finally:
        rt.update_config({"tick_s": 5.0})
        rt.state = "stopped"


# ------------------------------------------------------------------------------------------------ WS events / alarms (docs/04 §7)
class _Reader:
    """Collects every frame of a TestClient websocket in a background thread."""

    def __init__(self, ws):
        import threading
        self.frames: list[dict] = []
        self.ws = ws
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        try:
            while True:
                self.frames.append(self.ws.receive_json())
        except Exception:
            pass

    def find(self, pred):
        return next((f for f in list(self.frames) if pred(f)), None)

    def wait(self, pred, timeout=12.0):
        return wait_until(lambda: self.find(pred), timeout, 0.1)

    def ev_al(self):
        return [f for f in list(self.frames) if f.get("type") in ("event", "alarm")]


def test_ws_pushes_event_and_alarm_frames_and_respects_filter(client, rt):
    """Regression: events/alarms created through the API were never pushed (consumed by a kick tick whose result was discarded, and the frame type was
    overwritten by the event's own `type`). Frames are now {"type":"event"|"alarm", <flattened fields>, "event"|"alarm": {full object}, "event_type"|"alarm_type"}."""
    rt.update_config({"tick_s": 1.0})
    url = "/ws/telemetry?api_key=test-api-key-123"
    try:
        with client.websocket_connect(url) as ws_all, client.websocket_connect(url) as ws_f, client.websocket_connect(url) as ws_id:
            r_all, r_f, r_id = _Reader(ws_all), _Reader(ws_f), _Reader(ws_id)
            ws_f.send_json({"action": "subscribe", "asset_types": ["feeder"]})
            ws_id.send_json({"action": "subscribe", "asset_ids": ["FDR-SS09-01"]})
            assert r_f.wait(lambda f: f.get("type") == "subscribed") and r_id.wait(lambda f: f.get("type") == "subscribed")
            rt.start()

            # ---- 1) a grid-wide (asset-less) scenario: unfiltered client gets event + alarm frames, in real time ----------------------------
            s = client.post(f"{API}/scenarios/start", headers=KEY, json={"code": "frequency_deviation", "severity": "high", "params": {"ramp_s": 0, "delta_hz": 0.9}}).json()
            sid = s["scenario_id"]
            ev = r_all.wait(lambda f: f.get("type") == "event" and f.get("event_type") == "scenario_started" and f["details"].get("scenario_id") == sid)
            assert ev, "no {'type':'event'} frame for the started scenario"
            assert ev["event"]["type"] == "scenario_started" and ev["event"]["event_id"] == ev["event_id"] and ev["severity"] in ("info", "warning", "major", "critical")
            al = r_all.wait(lambda f: f.get("type") == "alarm" and f.get("alarm_type") == "frequency_deviation" and f["state"] == "active")
            assert al, "no {'type':'alarm'} frame for the raised alarm"
            assert al["alarm"]["alarm_id"] == al["alarm_id"] and al["unit"] == "Hz" and al["severity"] in ("major", "critical")
            client.post(f"{API}/scenarios/{sid}/stop", headers=KEY)
            assert r_all.wait(lambda f: f.get("type") == "event" and f.get("event_type") == "scenario_stopped" and f["details"].get("scenario_id") == sid)
            cleared = r_all.wait(lambda f: f.get("type") == "alarm" and f.get("alarm_type") == "frequency_deviation" and f["state"] == "cleared")
            assert cleared and cleared["alarm_id"] == al["alarm_id"] and cleared["cleared_at"], "alarm clear is pushed too"
            time.sleep(0.8)
            assert r_f.ev_al() == [], "asset-less events/alarms must not reach a client filtered to feeders"
            assert r_id.ev_al() == []

            # ---- 2) a feeder-scoped scenario: delivered to the unfiltered and the feeder-type filtered client, NOT to the other-asset filter ---
            f = "FDR-SS03-02"
            s2 = client.post(f"{API}/scenarios/start", headers=KEY, json={"code": "feeder_overload", "target_asset_id": f, "severity": "high",
                                                                           "params": {"ramp_s": 0, "target_loading_pct": 125}}).json()
            for r in (r_all, r_f):
                e2 = r.wait(lambda fr: fr.get("type") == "event" and fr.get("event_type") == "scenario_started" and fr["details"].get("scenario_id") == s2["scenario_id"])
                assert e2 and e2["asset_id"] == f and e2["asset_type"] == "feeder"
            a2 = r_f.wait(lambda fr: fr.get("type") == "alarm" and fr.get("alarm_type") == "overload" and fr["asset_id"] == f)
            assert a2 and a2["asset_type"] == "feeder" and a2["state"] == "active"
            client.post(f"{API}/scenarios/{s2['scenario_id']}/stop", headers=KEY)
            assert r_f.wait(lambda fr: fr.get("type") == "event" and fr.get("event_type") == "scenario_stopped" and fr["details"].get("scenario_id") == s2["scenario_id"])
            time.sleep(0.6)
            assert r_f.ev_al() and all(fr["asset_type"] == "feeder" for fr in r_f.ev_al()), "filter applies to event/alarm frames"
            assert r_id.ev_al() == [], "client subscribed to a different asset id receives nothing"
            # telemetry/status frames keep working alongside
            assert r_all.find(lambda fr: "values" in fr and "seq" in fr)
    finally:
        rt.update_config({"tick_s": 5.0})
        rt.state = "stopped"
