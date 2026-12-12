"""Shared helpers for e2e tests: WebSocket / MQTT collectors."""
from __future__ import annotations

import json
import threading
import time
from typing import Any

import websocket  # websocket-client

from conftest import MAIN


def ws_collect(token: str, channels: list[str], seconds: float = 8.0, max_frames: int = 2000) -> list[dict]:
    """Connect to /ws/live, subscribe, collect JSON frames for `seconds`. Returns the frames (incl. control frames)."""
    url = MAIN.replace("http", "ws") + "/ws/live?token=" + token
    ws = websocket.create_connection(url, timeout=5)
    frames: list[dict] = []
    try:
        ws.send(json.dumps({"action": "subscribe", "channels": channels}))
        end = time.time() + seconds
        while time.time() < end and len(frames) < max_frames:
            ws.settimeout(max(0.2, end - time.time()))
            try:
                msg = ws.recv()
            except websocket.WebSocketTimeoutException:
                break
            if msg:
                try:
                    frames.append(json.loads(msg))
                except ValueError:
                    pass
    finally:
        try:
            ws.close()
        except Exception:  # noqa: BLE001
            pass
    return frames


def flatten_telemetry(frames: list[dict]) -> list[dict]:
    out: list[dict] = []
    for f in frames:
        if f.get("type") == "telemetry_batch":
            out.extend(f.get("items", []))
        elif f.get("type") == "telemetry":
            out.append(f)
    return out


def mqtt_collect(topic_filter: str, seconds: float = 8.0, host: str = "127.0.0.1", port: int = 1883) -> list[tuple[str, dict]]:
    """Subscribe to the broker and collect (topic, json) for `seconds` — proves the simulator really publishes over MQTT."""
    import paho.mqtt.client as mqtt

    got: list[tuple[str, dict]] = []
    lock = threading.Lock()

    def on_message(_c: Any, _u: Any, m: Any) -> None:
        try:
            with lock:
                got.append((m.topic, json.loads(m.payload.decode())))
        except ValueError:
            pass

    c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"e2e-{int(time.time()*1000)}")
    c.on_message = on_message
    c.connect(host, port)
    c.subscribe(topic_filter, qos=1)
    c.loop_start()
    time.sleep(seconds)
    c.loop_stop()
    c.disconnect()
    with lock:
        return list(got)
