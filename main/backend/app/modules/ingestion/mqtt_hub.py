"""Shared MQTT client (paho 2.x, VERSION2 callbacks): subscribes to the simulator's telemetry/event/alarm topics for
ingestion and publishes AI insights (`discom/ai-insights`, ack on `discom/ai-insights/ack`) for the outbound publisher.

Auto-reconnect (paho `reconnect_delay_set`), QoS 1, status mirrored to the connector row + ingestion stats."""
from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from typing import Any, Callable

import paho.mqtt.client as mqtt

from app.modules.ingestion.pipeline import pipeline
from app.modules.ingestion.stats import stats
from app.modules.integration.connectors.base import touch_connector

log = logging.getLogger("integ.mqtt")
Handler = Callable[[str, dict[str, Any]], None]


class MqttHub:
    def __init__(self) -> None:
        self.client: mqtt.Client | None = None
        self.connector_key = "sim-scada-mqtt"
        self.prefix = "discom"
        self.host, self.port, self.user, self.password = "127.0.0.1", 1883, None, None
        self.ingest_enabled = True
        self._handlers: list[tuple[str, Handler]] = []  # (exact topic or prefix ending with '#'), fn
        self._lock = threading.Lock()
        self.connected = False
        self._last_msg_at = 0.0
        self.sim_status: dict[str, Any] | None = None

    # ---- config / lifecycle
    def configure(self, *, host: str, port: int, user: str | None, password: str | None, prefix: str = "discom",
                  connector_key: str = "sim-scada-mqtt", ingest: bool = True) -> None:
        self.host, self.port, self.user, self.password = host, port, user, password
        self.prefix, self.connector_key, self.ingest_enabled = prefix, connector_key, ingest

    def add_handler(self, topic: str, fn: Handler) -> None:
        with self._lock:
            self._handlers.append((topic, fn))
        if self.client is not None and self.connected:
            self.client.subscribe(topic, qos=1)

    def start(self) -> None:
        if self.client is not None:
            return
        c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"discom-main-{uuid.uuid4().hex[:8]}", clean_session=True)
        if self.user:
            c.username_pw_set(self.user, self.password or "")
        c.on_connect, c.on_disconnect, c.on_message = self._on_connect, self._on_disconnect, self._on_message
        c.reconnect_delay_set(min_delay=1, max_delay=30)
        c.max_inflight_messages_set(200)
        c.max_queued_messages_set(0)
        self.client = c
        try:
            c.connect_async(self.host, self.port, keepalive=30)
            c.loop_start()
        except Exception as e:  # noqa: BLE001
            log.warning("mqtt connect failed: %s", e)
            stats.mqtt["last_error"] = str(e)
            touch_connector(self.connector_key, ok=False, error=str(e))

    def stop(self) -> None:
        c, self.client = self.client, None
        if c is not None:
            try:
                c.disconnect()
                c.loop_stop()
            except Exception:  # noqa: BLE001
                pass
        self.connected = False
        stats.mqtt["connected"] = False

    @property
    def healthy(self) -> bool:
        return self.connected and (time.time() - self._last_msg_at) < 30

    # ---- publish (outbound)
    def publish(self, topic: str, payload: dict[str, Any], qos: int = 1, retain: bool = False) -> bool:
        if self.client is None or not self.connected:
            return False
        info = self.client.publish(topic, json.dumps(payload, default=str), qos=qos, retain=retain)
        return info.rc == mqtt.MQTT_ERR_SUCCESS

    # ---- callbacks
    def _topics(self) -> list[str]:
        p = self.prefix
        t = []
        if self.ingest_enabled:
            t += [f"{p}/+/+/telemetry", f"{p}/switch/+/status", f"{p}/events", f"{p}/alarms", f"{p}/sim/status"]
        t += [f"{p}/ai-insights/ack"]
        with self._lock:
            t += [h[0] for h in self._handlers]
        return list(dict.fromkeys(t))

    def _on_connect(self, client, userdata, flags, reason_code, properties=None):  # noqa: ANN001
        if getattr(reason_code, "is_failure", False):
            stats.mqtt.update(connected=False, last_error=f"connect refused: {reason_code}")
            touch_connector(self.connector_key, ok=False, error=f"MQTT connect refused: {reason_code}")
            return
        self.connected = True
        stats.mqtt.update(connected=True, connects=stats.mqtt["connects"] + 1, last_connect_at=time.time(), last_error=None)
        for t in self._topics():
            client.subscribe(t, qos=1)
        touch_connector(self.connector_key, ok=True, detail=f"subscribed to {self.prefix}/# telemetry on {self.host}:{self.port}")
        log.info("mqtt connected %s:%s", self.host, self.port)

    def _on_disconnect(self, client, userdata, flags, reason_code, properties=None):  # noqa: ANN001
        self.connected = False
        stats.mqtt.update(connected=False, disconnects=stats.mqtt["disconnects"] + 1)
        if self.client is not None:  # unexpected (not our own stop())
            stats.mqtt["last_error"] = f"disconnected: {reason_code}"
            touch_connector(self.connector_key, ok=False, error=f"MQTT disconnected ({reason_code}); reconnecting", status="error")

    def _on_message(self, client, userdata, msg):  # noqa: ANN001
        self._last_msg_at = time.time()
        topic = msg.topic
        try:
            body = json.loads(msg.payload)
        except Exception:  # noqa: BLE001
            stats.inc("received", 1, "mqtt")
            stats.inc("failed", 1, "mqtt")
            return
        with self._lock:
            handlers = [fn for t, fn in self._handlers if t == topic or (t.endswith("#") and topic.startswith(t[:-1]))]
        for fn in handlers:
            try:
                fn(topic, body)
            except Exception:  # noqa: BLE001
                log.exception("mqtt handler failed for %s", topic)
        if not self.ingest_enabled:
            return
        p = self.prefix
        if topic == f"{p}/events":
            pipeline.submit(body, "mqtt", self.connector_key, kind="event") if isinstance(body, dict) else None
        elif topic == f"{p}/alarms":
            pipeline.submit(body, "mqtt", self.connector_key, kind="alarm") if isinstance(body, dict) else None
        elif topic == f"{p}/sim/status":
            self.sim_status = body
        elif topic.endswith("/telemetry") or topic.endswith("/status"):
            if isinstance(body, dict) and msg.retain:
                body.setdefault("retained", True)
            pipeline.submit(body, "mqtt", self.connector_key)


mqtt_hub = MqttHub()
