# DISCOM Grid Simulator — backend (SIM-BE)

Independent simulator of a DISCOM's IT/OT landscape. It owns its own database (`discom_sim`) and exposes the data the way real systems would:
REST façades (GIS, SCADA, AMI/MDMS, OMS, Billing, ERP, Asset-Mgmt), MQTT topics, a WebSocket stream, and **receivers** that persist AI insights
sent back by the main platform. Contract: [`docs/04_SIMULATOR_API_CONTRACT.md`](../../docs/04_SIMULATOR_API_CONTRACT.md). All data is **synthetic**.

## Run (no Docker — devstack)
```powershell
# 1) infra: Postgres 16 on :55432 and an MQTT broker on :1883
%LOCALAPPDATA%\discom-dev\venv-devstack\Scripts\python.exe scripts\devstack.py up
# 2) app  (venv outside the Google-Drive tree)
cd simulator\backend
python -m venv %LOCALAPPDATA%\discom-dev\venv-sim-be ; %LOCALAPPDATA%\discom-dev\venv-sim-be\Scripts\pip install -r requirements-dev.txt
$env:SIM_AUTOSTART="true"; %LOCALAPPDATA%\discom-dev\venv-sim-be\Scripts\python -m uvicorn app.main:app --port 8001
```
First boot seeds: default network (≈6 s) → users/API key → 7 days of history (≈13 s, ≈540 k rows) → starts publishing. OpenAPI: <http://localhost:8001/docs>.
Docker: `simulator/backend/Dockerfile` (runs `alembic upgrade head` then the server); the compose file at the repo root wires Postgres/Mosquitto.

CLI: `python -m app.cli generate --config '{"feeders":60}' --history-days 7 | history --days 30 | serve | reset`.

## Hierarchy and names
Org hierarchy (MSEDCL style): **DISCOM → Region → Zone → Circle → Division → Sub-division → Substation** (defaults 1/2/4/8/16/10; keys `regions`, `zones`, `circles`, `divisions`, `subdivisions_per_division`, `substations` in `/network/config`). Unit IDs are structural (`R1`, `Z1`, `Z1-C1`, `Z1-C1-D1`, `Z1-C1-D1-S1`, `SS01`) and never depend on names.
Names are placeholders read from `app/network/names/msedcl_pune.json` (see `app/network/names/README.md`); point `SIM_NAMES_FILE` at another JSON file to use your own. In Docker mount it read-only and set the variable, e.g. under `simulator-backend` in your compose override:
`volumes: ["./my_names.json:/srv/sim/names/my_names.json:ro"]` and `environment: SIM_NAMES_FILE: /srv/sim/names/my_names.json`. Names are applied when the network is (re)generated. Default geography: Pune (18.5204 N, 73.8567 E, radius 25 km), synthetic.

## Credentials (demo)
Portal users `simadmin | simoperator | simviewer` / `Sim@12345` (JWT). External systems: header `X-API-Key: sim-demo-key-change-me` (scopes read/publish/control).

## curl cheat-sheet
```bash
K='X-API-Key: sim-demo-key-change-me'; B=http://localhost:8001/api/v1
curl -s $B/health
curl -s -H "$K" $B/sim/status
curl -s -H "$K" "$B/telemetry/latest?asset_type=feeder"                       # latest per asset
curl -s -H "$K" "$B/telemetry/stream?after_seq=0&limit=500"                   # incremental polling (global seq)
curl -s -H "$K" "$B/telemetry/history?asset_id=FDR-SS01-01&resolution=1h&fields=p_kw,loading_pct"
curl -s -H "$K" "$B/telemetry/history/export?asset_types=feeder,transformer,substation&resolution=15m" > backfill.ndjson
curl -s -H "$K" $B/scenarios/catalog                                          # forms are built from this
curl -s -H "$K" -H 'Content-Type: application/json' -X POST $B/scenarios/start \
     -d '{"code":"transformer_overload","target_asset_id":"DT-0042","severity":"high","duration_s":600,"params":{"target_loading_pct":130}}'
curl -s -H "$K" -H 'Content-Type: application/json' -X POST $B/scenarios/stop -d '{"all":true}'
curl -s -H "$K" "$B/switching/alternate-paths?feeder_id=FDR-SS01-01"
curl -s -H "$K" -H 'Content-Type: application/json' -X POST $B/switching/command \
     -d '{"asset_id":"CB-SS01-01","action":"open","requested_by":"operator1","reason":"planned","approval_ref":"APR-1","dry_run":true}'
# AI insight back to an "external SCADA" (stored by the receiver; ack contains a SHA-256 of the canonical body)
curl -s -H "$K" -H 'Content-Type: application/json' -X POST $B/integration/receive-insight \
     -d '{"message_id":"11111111-2222-3333-4444-555555555555","target_system":"SCADA","kind":"alert","severity":"high","title":"Overload predicted","asset_id":"DT-0042"}'
curl -s -H "$K" "$B/integration/received?target_system=SCADA"
curl -s -H "$K" -H 'Content-Type: application/json' -X PUT $B/integration/receiver-config -d '{"mode":"reject_next_n","n":2}'   # fault injection
```
MQTT (`mosquitto_sub -t 'discom/#' -v`): `discom/{substation|feeder|transformer|meter|solar|bess}/{id}/telemetry`, `discom/switch/{id}/status` (retained),
`discom/events`, `discom/alarms`, `discom/sim/status` (retained), `discom/ai-insights` (inbound) → ack on `discom/ai-insights/ack`.
WebSocket: `ws://localhost:8001/ws/telemetry?api_key=...` (optional filter `{"action":"subscribe","asset_types":["feeder"]}`).

## Design notes
* **Physics** (`app/physics/engine.py`): vectorised over time. meters → DT (ZIP voltage dependence, rooftop PV, copper/iron losses) → radial backward/forward
  sweep with R/X per segment → PTR section (+BESS, capacitor) → OLTC-regulated 11 kV bus → substation; first-order top-oil thermal model; clear-sky solar
  geometry; frequency follows demand-vs-forecast imbalance. Reported S, pf and I are *derived* from the reported V, P, Q so I = S/(√3·V) holds exactly.
  The same code serves live ticks (T=1) and history generation (T = thousands).
* **Scenarios** act inside the physics model (`Modifiers`): load floors, voltage sag with OLTC blocked, conductor degradation, trips, comm loss, etc.
  `duration_s` is **wall-clock** seconds.
* **Switching** validates by *simulating* the tentative topology (isolator rule, no closing onto faults, radial/no-loop rule, source availability, capacity warning).
* **History** drops/rebuilds PK + index around COPY (skipped when TimescaleDB owns the table). `include_meters` = hourly | daily | none.
* **Optional extensions**: PostGIS/TimescaleDB are *not* required (plain lat/lon + GeoJSON are stored); `create_hypertable` is attempted when available.
* `SIM_MQTT_PREFIX` (default `discom`) exists only so parallel test runs can be isolated from a running simulator.

## Tests
`pytest tests -q` (needs the devstack Postgres + MQTT). Uses DB `discom_sim_test` and topic prefix `discomtest`. Timings are written to `tests/perf_report.json`.
