"""MQTT publisher/subscriber (paho 2.x). Non-blocking, auto-reconnecting; the simulator keeps running without a broker."""
from __future__ import annotations

import logging
import threading
import time
import uuid
from typing import Callable

import paho.mqtt.client as mqtt

from .ring import dumps, loads

log = logging.getLogger("sim.mqtt")

class MqttPublisher:
    def __init__(self, host: str, port: int, username: str = "", password: str = "", enabled: bool = True,
                 on_insight: Callable[[dict], dict] | None = None, prefix: str = "discom"):
        self.host, self.port, self.enabled = host, port, enabled
        self.insight_topic = f"{prefix}/ai-insights"
        self.insight_ack_topic = f"{prefix}/ai-insights/ack"
        self.on_insight = on_insight
        self.connected = False
        self.published_total = 0
        self.dropped_total = 0
        self.last_publish_at: float | None = None
        self.last_error: str | None = None
        self.insights_received = 0
        self._client: mqtt.Client | None = None
        self._username, self._password = username, password
        self._lock = threading.Lock()

    def start(self) -> None:
        if not self.enabled:
            return
        c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"discom-sim-{uuid.uuid4().hex[:8]}", clean_session=True)
        if self._username:
            c.username_pw_set(self._username, self._password)
        c.max_inflight_messages_set(1000)
        c.max_queued_messages_set(60000)
        c.reconnect_delay_set(min_delay=1, max_delay=15)
        c.on_connect = self._on_connect
        c.on_disconnect = self._on_disconnect
        c.on_message = self._on_message
        self._client = c
        try:
            c.connect_async(self.host, self.port, keepalive=30)
            c.loop_start()
        except Exception as e:  # pragma: no cover
            self.last_error = str(e)
            log.warning("mqtt start failed: %s", e)

    def stop(self) -> None:
        if self._client:
            try:
                self._client.loop_stop()
                self._client.disconnect()
            except Exception:
                pass

    # callbacks ---------------------------------------------------------------------------------
    def _on_connect(self, client, userdata, flags, reason_code, properties=None):
        ok = not getattr(reason_code, "is_failure", False)
        self.connected = ok
        if ok:
            log.info("mqtt connected to %s:%s", self.host, self.port)
            client.subscribe(self.insight_topic, qos=1)
        else:
            self.last_error = str(reason_code)

    def _on_disconnect(self, client, userdata, disconnect_flags, reason_code, properties=None):
        self.connected = False

    def _on_message(self, client, userdata, msg):
        if msg.topic != self.insight_topic or not self.on_insight:
            return
        try:
            body = loads(msg.payload)
        except Exception:
            ack = {"ack": False, "error": "invalid_json", "message_id": None}
            self.publish(self.insight_ack_topic, ack)
            return
        self.insights_received += 1
        try:
            ack = self.on_insight(body)
        except Exception as e:  # pragma: no cover
            log.exception("insight handler failed")
            ack = {"ack": False, "error": str(e), "message_id": body.get("message_id") if isinstance(body, dict) else None}
        self.publish(self.insight_ack_topic, ack)

    # publish -----------------------------------------------------------------------------------
    def publish(self, topic: str, payload, qos: int = 1, retain: bool = False) -> bool:
        if not self._client or not self.enabled:
            return False
        data = payload if isinstance(payload, (str, bytes)) else dumps(payload)
        try:
            info = self._client.publish(topic, data, qos=qos, retain=retain)
            if info.rc == mqtt.MQTT_ERR_SUCCESS:
                self.published_total += 1
                self.last_publish_at = time.time()
                return True
            self.dropped_total += 1
        except Exception as e:  # pragma: no cover
            self.dropped_total += 1
            self.last_error = str(e)
        return False

    def publish_raw_many(self, items: list[tuple[str, str]], qos: int = 1) -> None:
        for topic, js in items:
            self.publish(topic, js, qos=qos)

    def status(self) -> dict:
        return {"enabled": self.enabled, "connected": self.connected, "host": self.host, "port": self.port,
                "published_total": self.published_total, "dropped_total": self.dropped_total,
                "last_publish_at": self.last_publish_at, "last_error": self.last_error}
