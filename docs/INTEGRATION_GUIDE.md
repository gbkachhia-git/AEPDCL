# Integration Guide — connecting DISCOM IT/OT systems (and the bundled simulator)

Audience: integration engineers. Source of truth: `docs/04_SIMULATOR_API_CONTRACT.md` (wire contract), `docs/status/INTEG.md` (evidence), `docs/api/*.md` (endpoint lists).
In this release the "existing DISCOM systems" are the **Grid Simulator's façades**; the same adapters and endpoints are what a real SCADA/GIS/AMI/OMS/ERP/billing system would be wired to.

## 1. Architecture in one picture
```
 external systems ──MQTT (QoS1) / REST poll / WebSocket / CSV / JSON push──►  Integration Hub (main-backend)
   SCADA · GIS · AMI/MDMS · OMS · Billing/CIS · ERP · Asset-Mgmt              connectors → mapping → validation →
                                                                              duplicate/gap detection → telemetry store →
 external systems ◄──REST (per-system inbox, ack'd) / MQTT discom/ai-insights── outbound publisher ◄── alerts · agents · operators
```
The simulator is a separate application with its own database; it never writes to the platform database.

## 2. Connectors
Seven connector types are implemented (`BaseConnector`: `test_connection`, `sync_master`, `pull`, `subscribe`, `push`). Each has its own enable switch, polling/sync interval, status (`connected / degraded / error / disabled / never`), last-success time, counters and API latency (Admin → Integration).

| System | Transports | What is ingested |
|---|---|---|
| **GIS** | REST (`/gis/features` GeoJSON, `/network/topology`) | assets, feeder routes, connectivity (incl. conductor r/x/length), switch states, org hierarchy |
| **SCADA** | MQTT (`discom/…/telemetry`, events, alarms), REST fail-over (`/telemetry/stream?after_seq`), optional WebSocket | RMS telemetry, events, alarms, switch status |
| **AMI/MDMS** | REST + MQTT (`discom/meter/{id}/telemetry`) | meters, interval readings |
| **OMS** | REST (`/oms/outages`) | outage records (`external_outages`) |
| **Billing/CIS** | REST (`/billing/consumers`, `/billing/bills`) | consumers, billed vs metered kWh (`billing_records`, used by loss analytics) |
| **ERP** | REST (`/erp/work-orders`) | work orders |
| **Asset-Mgmt** | REST (`/assetmgmt/*`) | nameplate data, maintenance history |
| CSV, generic JSON | file upload / `POST /api/v1/integration/ingest/{system}` | any system that can push |

Configuration lives in Admin → Configuration, category *integration*: `integration.sim.base_url`, `integration.sim.api_key`, `integration.mqtt.host|port|user|password`, `integration.outbound.max_attempts|backoff_s|mqtt_ack_timeout_s`, `integration.backfill_days` (default 14), `integration.backfill_meter_hours` (72). Docker/compose passes the first-start defaults through `SIM_BASE_URL`, `SIM_API_KEY`, `MQTT_*`.

**First start:** the hub runs a master-data sync automatically when the asset table is empty (retrying until the source answers — the platform starts even if the simulator is down), then backfills history newest-day-first (chunked, resumable). Switches: `INTEG_AUTOSTART`, `INTEG_AUTOSYNC`, `INTEG_BACKFILL` (all default on). Assets that disappear at the source are marked `out_of_service` with `attrs.removed_at_source=true` (never hard-deleted; reinstated if they return; skipped if the source answers with <50 % of known assets).

## 3. Message envelope and MQTT topics
Every telemetry message (MQTT, REST, WebSocket) uses the same envelope: `msg_id, seq (global, strictly increasing), ts (sim/measurement time), emitted_at, source, asset_id, asset_type, quality, values{…}`. Field names/units per asset type are in contract §3. Topics (contract §4):

`discom/substation/{id}/telemetry` · `discom/feeder/{id}/telemetry` · `discom/transformer/{id}/telemetry` (power and distribution transformers) · `discom/meter/{id}/telemetry` · `discom/solar/{id}/telemetry` · `discom/bess/{id}/telemetry` · `discom/switch/{id}/status` · `discom/events` · `discom/alarms` · `discom/ai-insights` (platform → external, ack on `discom/ai-insights/ack`).

Communication failure is modelled by silence: the platform marks an asset stale after `telemetry.stale_after_s` (default 120 s) and shows it grey.

## 4. Data quality pipeline
Inbound message → **field mapping** (14 transforms, 19 unit conversions; no `eval`) → **validation** (range/unit sanity; quality flags) → **duplicate detection** (`msg_id`, `seq`, `(asset_id, ts)`) and **gap detection** by `seq` → persistence policy (`telemetry_latest` updated on every message; history stored at `ingest.store_interval_s.ht` = 60 s / `.meter` = 900 s) → event bus (`telemetry.batch`) → WebSocket to the UI. Rejected records go to **dead letters** (view, replay, discard). The Integration page shows connected systems, last sync, ingest rate, processed/failed/pending counts, API response time p50/p95, message log with request/response evidence.

## 5. Mapping and CSV import
* **Mappings** (Integration → Mappings & routing): source field → target column with transforms (rename, scale, unit convert, default, enum map, type cast); a **tester** runs a sample payload through the mapping before saving.
* **CSV import** (assets, consumers/meters, telemetry): upload → auto-suggested column mapping → preview → row-level validation report (bad rows quarantined with reasons) → dry-run → import. Idempotent by `asset_id`/`external_id`.
* **Generic JSON push:** `POST /api/v1/integration/ingest/{system}` (permission `integration:manage`) runs the same pipeline.

## 6. Outbound publishing (bidirectional) and acknowledgement
`publish_insight(...)` builds the contract §9 body (insight kinds: `alert, overload_prediction, fault_detection, voltage_violation, power_loss, asset_health, recommendation, agent_report, restoration_plan`), picks target systems from the editable **routing table** (kind/severity → systems), and delivers per system:

1. REST `POST` to the receiver (`/integration/receive-insight` or the system inbox) with an idempotent `message_id`; MQTT variant on `discom/ai-insights` with the ack on `discom/ai-insights/ack`.
2. **Success means all of:** `ack:true`, `stored:true`, and `checksum` equal to the SHA-256 of the canonical JSON body the platform sent. Anything else — timeout, 5xx, bad checksum, receiver offline — is **failed**, never shown as success.
3. Retries with exponential back-off (`integration.outbound.max_attempts`, `backoff_s`); a retried message keeps its `message_id` so the receiver deduplicates.
4. Every attempt is logged (request, response, latency, attempts, checksum verification) and visible under Integration → Message log; failed messages can be retried from the UI.
Who triggers it: operators (Integration → Publish test), the alert engine (setting-controlled), and **approved agent proposals only**. Demo evidence: the simulator stores each received message and shows it under Integration → Received insights per target system; its fault-injection control (`normal / reject_next_n / offline / slow`) demonstrates retries and failure handling.

## 7. Adding a new external system
1. **Pull/stream data:** create a connector (Integration → Connectors): choose system type and protocol, set base URL/credentials/topics and interval; *Test connection*.
2. **Map fields:** add a mapping from the system's field names to platform columns; test with a real sample.
3. **Push-only systems:** have them call `POST /api/v1/integration/ingest/{system}` (JWT with `integration:manage`) or drop CSV files.
4. **Receive insights:** implement an endpoint that accepts the contract §9 body, persists it, and returns `{ack, stored, checksum, receipt_id, received_at}` where `checksum = sha256(canonical_json(body))`; add a route (kind/severity → system) in *Mappings & routing*.
5. Verify with *Publish test*; the message must show **ACKED · VERIFIED**.

## 8. Verification status (honest)
Automated: `pytest tests/integration` — 97 passed against the real simulator, a real MQTT broker and real PostgreSQL (stream-reported; the orchestrator did not re-run it). The dev MQTT broker (amqtt) is fragile and replays retained messages twice (duplicates are dropped by `msg_id`); **Mosquitto in Docker has not been run here**, nor has broker username/password authentication. The WebSocket transport is implemented but has no automated test. Ingestion state is in-process: run a single backend worker.
