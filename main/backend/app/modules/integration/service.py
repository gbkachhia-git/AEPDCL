"""Integration service layer: seeding, serialisation, dashboard overview."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.assets import Asset, AssetConnection
from app.modules.ingestion import backfill as bf
from app.modules.ingestion.mqtt_hub import mqtt_hub
from app.modules.ingestion.pipeline import pipeline
from app.modules.ingestion.stats import stats
from app.modules.integration.connectors.base import latency_percentiles
from app.modules.integration.models import (
    BillingRecord, ExternalAlarm, ExternalEvent, ExternalOutage, ExternalWorkOrder, IntegrationConnector, IntegrationDeadLetter,
    IntegrationMapping, IntegrationMessage, IntegrationRoute,
)

log = logging.getLogger("integ.service")

INBOX = {"scada": "/scada/inbox", "oms": "/oms/inbox", "gis": "/gis/inbox", "ami": "/ami/inbox", "erp": "/erp/inbox",
         "assetmgmt": "/assetmgmt/inbox", "billing": "/billing/inbox"}

CONNECTOR_SEEDS: list[dict[str, Any]] = [
    dict(key="sim-gis", name="GIS — network & asset master (REST / GeoJSON)", system="gis", protocol="rest", direction="bidirectional",
         description="Pulls org hierarchy, assets, feeder routes, switch states and topology; receives published insights.",
         config={"adapter": "sim_gis", "sync_interval_s": 3600, "inbox_path": INBOX["gis"]}),
    dict(key="sim-scada-mqtt", name="SCADA — live telemetry (MQTT)", system="scada", protocol="mqtt", direction="inbound",
         description="QoS-1 subscription to discom/+/+/telemetry, switch status, events and alarms.",
         config={"adapter": "sim_scada_mqtt", "topic_prefix": "discom"}),
    dict(key="sim-scada-rest", name="SCADA — REST poller / fail-over & publish endpoint", system="scada", protocol="rest", direction="bidirectional",
         description="Incremental /telemetry/stream polling (stand-by while MQTT is healthy), event/alarm pull, outbound publish to the SCADA inbox.",
         config={"adapter": "sim_scada", "poll_interval_s": 5, "mode": "fallback", "events_poll_interval_s": 10, "inbox_path": INBOX["scada"]}),
    dict(key="sim-scada-ws", name="SCADA — WebSocket stream (optional)", system="scada", protocol="ws", direction="inbound", enabled=False,
         description="Alternative streaming transport (/ws/telemetry). Disabled by default — duplicates are removed by the pipeline anyway.",
         config={"adapter": "sim_scada_ws", "ws_url": "ws://127.0.0.1:8001/ws/telemetry"}),
    dict(key="sim-ami", name="AMI / MDMS — smart meters & interval reads", system="ami", protocol="rest", direction="bidirectional",
         description="Meter master data and hourly interval readings; receives published insights as MDMS.",
         config={"adapter": "sim_ami", "sync_interval_s": 3600, "poll_interval_s": 300, "initial_hours": 48, "inbox_path": INBOX["ami"]}),
    dict(key="sim-oms", name="OMS — outage management", system="oms", protocol="rest", direction="bidirectional",
         description="Pulls outage records; receives fault detection, outage and restoration insights.",
         config={"adapter": "sim_oms", "poll_interval_s": 30, "inbox_path": INBOX["oms"]}),
    dict(key="sim-billing", name="Billing / CIS — consumers & bills", system="billing", protocol="rest", direction="bidirectional",
         description="Consumer master and monthly billed-vs-metered energy (basis for commercial-loss analytics).",
         config={"adapter": "sim_billing", "sync_interval_s": 21600, "poll_interval_s": 3600, "inbox_path": INBOX["billing"]}),
    dict(key="sim-erp", name="ERP — work orders", system="erp", protocol="rest", direction="bidirectional",
         description="Pulls maintenance work orders; receives asset-health and power-loss recommendations.",
         config={"adapter": "sim_erp", "poll_interval_s": 600, "inbox_path": INBOX["erp"]}),
    dict(key="sim-assetmgmt", name="Asset management — nameplate & maintenance history", system="assetmgmt", protocol="rest", direction="bidirectional",
         description="Nameplate data and maintenance history merged into the asset registry.",
         config={"adapter": "sim_assetmgmt", "sync_interval_s": 21600, "inbox_path": INBOX["assetmgmt"]}),
    dict(key="generic-ami", name="Generic JSON/REST push — vendor meter format", system="ami", protocol="rest", direction="inbound", builtin=True,
         description="Accepts vendor-format JSON posted to /integration/ingest/ami?connector=generic-ami; the field mappings below normalise it.",
         config={"adapter": "generic"}),
    dict(key="csv-import", name="CSV import (assets, consumers, connections, telemetry)", system="assetmgmt", protocol="csv", direction="inbound", builtin=True,
         description="Manual file import with column mapping, preview, per-row validation and quarantine.", config={"adapter": "csv"}),
]

# kind, min_severity, target system, protocol, enabled
ROUTE_SEEDS: list[tuple[str, str, str, str, bool]] = [
    ("alert", "medium", "SCADA", "rest", True), ("alert", "medium", "OMS", "rest", True),
    ("overload_prediction", "low", "SCADA", "rest", True), ("overload_prediction", "high", "OMS", "rest", True),
    ("fault_detection", "low", "OMS", "rest", True), ("fault_detection", "low", "SCADA", "rest", True),
    ("voltage_violation", "low", "SCADA", "rest", True), ("voltage_violation", "high", "OMS", "rest", True),
    ("power_loss", "low", "MDMS", "rest", True), ("power_loss", "low", "ERP", "rest", True),
    ("asset_health", "low", "ASSET", "rest", True), ("asset_health", "medium", "ERP", "rest", True),
    ("recommendation", "low", "SCADA", "rest", True), ("recommendation", "low", "OMS", "rest", True),
    ("agent_report", "info", "OMS", "rest", True), ("agent_report", "info", "GIS", "rest", True),
    ("restoration_plan", "low", "OMS", "rest", True), ("restoration_plan", "low", "SCADA", "rest", True), ("restoration_plan", "low", "GIS", "rest", True),
    ("*", "critical", "SCADA", "mqtt", False),
]

# demonstration mapping set for the generic vendor payload (entity telemetry, connector generic-ami)
MAPPING_SEEDS: list[dict[str, Any]] = [
    dict(name="Meter id → asset_id", source_field="meter_id", target_field="asset_id", transform="rename", required=True, position=1),
    dict(name="Read time → ts (ISO-8601 UTC)", source_field="read_time", target_field="ts", transform="cast", params={"to": "datetime"}, required=True, position=2),
    dict(name="Asset type default", source_field="asset_type", target_field="asset_type", transform="default", params={"value": "smart_meter"}, position=3),
    dict(name="Demand (W) → p_kw", source_field="demand_w", target_field="values.p_kw", transform="unit", params={"conversion": "w_to_kw"}, position=4),
    dict(name="Line voltage (V) → v_ll_kv", source_field="volts_ll", target_field="values.v_ll_kv", transform="unit", params={"conversion": "v_to_kv"}, position=5),
    dict(name="Register (Wh) → energy_kwh", source_field="register_wh", target_field="values.energy_kwh", transform="unit", params={"conversion": "wh_to_kwh"}, position=6),
    dict(name="Power factor", source_field="pf", target_field="values.pf", transform="clamp", params={"min": 0, "max": 1}, position=7),
]


def seed_defaults(db: Session) -> dict[str, int]:
    added = {"connectors": 0, "routes": 0, "mappings": 0}
    have = set(db.scalars(select(IntegrationConnector.key)))
    for s in CONNECTOR_SEEDS:
        if s["key"] in have:
            continue
        db.add(IntegrationConnector(key=s["key"], name=s["name"], system=s["system"], protocol=s["protocol"], direction=s.get("direction", "inbound"),
                                    description=s.get("description"), config=s.get("config"), enabled=s.get("enabled", True),
                                    builtin=s.get("builtin", True), status="never" if s.get("enabled", True) else "disabled"))
        added["connectors"] += 1
    if db.scalar(select(func.count()).select_from(IntegrationRoute)) == 0:
        for kind, sev, system, proto, en in ROUTE_SEEDS:
            db.add(IntegrationRoute(name=f"{kind} → {system}", kind=kind, min_severity=sev, target_system=system, protocol=proto, enabled=en))
            added["routes"] += 1
    if db.scalar(select(func.count()).select_from(IntegrationMapping)) == 0:
        for m in MAPPING_SEEDS:
            db.add(IntegrationMapping(connector_key="generic-ami", entity="telemetry", enabled=True, **m))
            added["mappings"] += 1
    db.commit()
    return added


# ---------------------------------------------------------------- serialisers
def connector_out(c: IntegrationConnector, with_config: bool = True) -> dict[str, Any]:
    cfg = dict(c.config or {})
    if "api_key" in cfg:
        cfg["api_key"] = "********"
    if "password" in cfg:
        cfg["password"] = "********"
    d = {"key": c.key, "name": c.name, "system": c.system, "protocol": c.protocol, "direction": c.direction, "description": c.description,
         "enabled": c.enabled, "builtin": c.builtin, "status": c.status, "status_detail": c.status_detail, "last_attempt_at": c.last_attempt_at,
         "last_success_at": c.last_success_at, "last_error": c.last_error, "last_error_at": c.last_error_at, "records_in": c.records_in,
         "records_failed": c.records_failed, "records_out": c.records_out, "avg_latency_ms": c.avg_latency_ms, "updated_at": c.updated_at}
    if with_config:
        d["config"] = cfg
    d["supports"] = sorted(_supports(c))
    return d


def _supports(c: IntegrationConnector) -> set[str]:
    from app.modules.integration.connectors import sim as adapters

    cls = adapters.ADAPTERS.get((c.config or {}).get("adapter"))
    return set(cls.supports) if cls else set()


def message_out(m: IntegrationMessage, full: bool = False) -> dict[str, Any]:
    d = {"id": m.id, "direction": m.direction, "system": m.system, "connector_key": m.connector_key, "protocol": m.protocol, "endpoint": m.endpoint,
         "message_id": m.message_id, "correlation_id": m.correlation_id, "kind": m.kind, "severity": m.severity, "asset_id": m.asset_id, "title": m.title,
         "status": m.status, "attempts": m.attempts, "latency_ms": m.latency_ms, "http_status": m.http_status, "verified": m.verified,
         "receipt_id": m.receipt_id, "error": m.error, "created_by": m.created_by, "created_at": m.created_at, "acked_at": m.acked_at}
    if full:
        d.update(request_body=m.request_body, response_body=m.response_body, request_checksum=m.request_checksum, ack_checksum=m.ack_checksum,
                 attempt_log=m.attempt_log or [], checksum_match=(m.request_checksum is not None and m.request_checksum == m.ack_checksum))
    return d


# ---------------------------------------------------------------- overview
def overview(db: Session) -> dict[str, Any]:
    conns = list(db.scalars(select(IntegrationConnector).order_by(IntegrationConnector.id)))
    by_status: dict[str, int] = {}
    for c in conns:
        by_status[c.status] = by_status.get(c.status, 0) + 1
    since = datetime.now(timezone.utc) - timedelta(hours=24)
    out_rows = dict(db.execute(select(IntegrationMessage.status, func.count()).where(IntegrationMessage.direction == "outbound")
                               .group_by(IntegrationMessage.status)).all())
    out24 = dict(db.execute(select(IntegrationMessage.status, func.count()).where(IntegrationMessage.direction == "outbound", IntegrationMessage.created_at >= since)
                            .group_by(IntegrationMessage.status)).all())
    verified = db.scalar(select(func.count()).select_from(IntegrationMessage).where(IntegrationMessage.direction == "outbound", IntegrationMessage.verified.is_(True))) or 0
    inbound = db.scalar(select(func.count()).select_from(IntegrationMessage).where(IntegrationMessage.direction == "inbound")) or 0
    snap = stats.snapshot()
    pending_out = (out_rows.get("sending", 0) + out_rows.get("retrying", 0) + out_rows.get("queued", 0))
    open_dl = db.scalar(select(func.count()).select_from(IntegrationDeadLetter).where(IntegrationDeadLetter.status == "open")) or 0
    return {
        "connectors": {"total": len(conns), "enabled": sum(1 for c in conns if c.enabled), "by_status": by_status,
                       "items": [connector_out(c, with_config=False) for c in conns]},
        "ingestion": {**snap, "samples": [{"ts": datetime.fromtimestamp(s["ts"], tz=timezone.utc).isoformat(), **{k: v for k, v in s.items() if k != "ts"}}
                                          for s in list(stats.samples)[-90:]]},
        "api_latency_ms": latency_percentiles(300),
        "outbound": {"total": sum(out_rows.values()), "acked": out_rows.get("acked", 0), "failed": out_rows.get("failed", 0), "pending": pending_out,
                     "verified": verified, "last_24h": out24},
        "inbound_messages": inbound,
        "records": {"processed": snap["received"] - snap["failed"], "failed": snap["failed"] + 0, "pending": snap["queue_depth"] + pending_out,
                    "dead_letters_open": open_dl, "stored_rows": snap["stored_rows"]},
        "external_data": {"events": db.scalar(select(func.count()).select_from(ExternalEvent)) or 0,
                          "alarms": db.scalar(select(func.count()).select_from(ExternalAlarm)) or 0,
                          "outages": db.scalar(select(func.count()).select_from(ExternalOutage)) or 0,
                          "work_orders": db.scalar(select(func.count()).select_from(ExternalWorkOrder)) or 0,
                          "billing_records": db.scalar(select(func.count()).select_from(BillingRecord)) or 0},
        "registry": {
            "removed_at_source": db.scalar(select(func.count()).select_from(Asset).where(Asset.deleted_at.is_(None), Asset.attrs["removed_at_source"].as_boolean().is_(True))) or 0,
            "connections_removed_at_source": sum(1 for a in db.scalars(select(AssetConnection.attrs)) if (a or {}).get("removed_at_source")),
        },
        "backfill": dict(bf.state),
        "mqtt": {"connected": mqtt_hub.connected, "healthy": mqtt_hub.healthy, "host": mqtt_hub.host, "port": mqtt_hub.port, "prefix": mqtt_hub.prefix},
        "sequence": {"max_seq": pipeline.seq.max_seq, "gaps": pipeline.seq.gaps, "restarts": pipeline.seq.restarts},
    }
