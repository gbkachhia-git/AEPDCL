# 02 — Architecture & Engineering Conventions

## 1. Runtime topology

```
 ┌────────────────────────── DISCOM Simulator (independent app) ──────────────────────────┐
 │  Simulator Portal UI :3001  ──►  Simulator API :8001  (FastAPI)                          │
 │     physics engine + scenario engine + switching + history generator (own DB: discom_sim)│
 │     façades for external systems:  GIS · SCADA · AMI/MDMS · OMS · Billing · ERP · AssetMgmt│
 │     receivers (inbound):  POST /api/v1/integration/receive-insight  (+ per-system inboxes) │
 └──────┬───────────────┬──────────────────┬───────────────────────────────▲───────────────┘
        │ MQTT pub      │ REST (poll/      │ WebSocket /ws/telemetry        │ REST POST (ack'd) +
        │ discom/#      │ backfill/master) │                                │ MQTT discom/ai-insights
        ▼               ▼                  ▼                                │ + switching commands
 ┌─────────────────────────── DISCOM Grid Intelligence Platform (main app) ────────────────────────┐
 │  Main UI :3000 ──► Main API :8000 (FastAPI, /api/v1, WS /ws/live)        DB: discom_main        │
 │   Integration Hub (connectors: REST/MQTT/WS/CSV, mapping, validation, dedupe, retry, logs)       │
 │   Ingestion pipeline → telemetry/telemetry_latest → alert engine → WS hub                         │
 │   Engines: load flow (pandapower) · forecasting · anomaly · health · losses · SLD validation     │
 │   AI: LLM provider interface (optional) · RAG · Text-to-SQL · agents (10) + orchestrator + HITL   │
 │   Outbound publisher (insights/alerts/recommendations → receivers) with ack tracking              │
 └──────────────────────────────────────────────────────────────────────────────────────────────────┘
        Shared infra:  PostgreSQL (+PostGIS/TimescaleDB when present) · MQTT broker · Redis (optional) · Nginx
```

**Independence rule:** the two apps share *no code and no database*. The simulator never writes to `discom_main`. The main app talks to the simulator only through its public API/MQTT exactly as it would to real IT/OT systems (`SIM_*` env vars are just connector configuration stored in `integration_connectors`).

## 2. Technology decisions

| Concern | Choice | Notes |
|---|---|---|
| Backend | Python 3.12, FastAPI, SQLAlchemy 2.x, Pydantic v2, Alembic | sync SQLAlchemy sessions in thread pool is acceptable; use `psycopg` (v3) driver `postgresql+psycopg://` |
| DB | PostgreSQL 16. **PostGIS & TimescaleDB are optional accelerators** | Migrations/bootstrap do `CREATE EXTENSION IF NOT EXISTS …` inside try/except; app must run (and tests pass) on plain Postgres. Store `lat`,`lon`, `geojson` always; add `geom geometry(Geometry,4326)` + GIST index only if PostGIS present; call `create_hypertable` for `telemetry` only if Timescale present. Docker uses `timescale/timescaledb-ha:pg16` (has both). |
| Real-time | MQTT (paho-mqtt 2.x, `CallbackAPIVersion.VERSION2`), WebSocket (FastAPI) | Mosquitto in Docker, `amqtt` in local devstack |
| Cache | Redis **optional** (`REDIS_URL` empty ⇒ in-process fallback) | never required to start |
| Load flow | pandapower, NetworkX, NumPy, Pandas | |
| Reports | reportlab (PDF), openpyxl (XLSX), csv, matplotlib (chart PNGs for PDF) | |
| SQL safety | `sqlglot` parse + whitelist, plus read-only DB role + `SET TRANSACTION READ ONLY` + statement timeout | |
| Frontend | React 18, TypeScript, Vite, MUI v6 (primary), Tailwind (utilities only, `preflight:false`), ECharts (`echarts-for-react`), Leaflet (`react-leaflet`), React Flow (`@xyflow/react`), TanStack Query, Zustand, react-router | each frontend is its own project; no shared package |
| LLM | `LLM_PROVIDER=none|openai_compatible|ollama`; `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL` | default `none` ⇒ deterministic engines (rule intent router, template/grammar Text-to-SQL, rule-based agents, BM25 RAG). App MUST start and every demo MUST work with `none`. |
| Packaging | Docker + Compose + Nginx | **No Docker on the current dev machine → compose files validated statically only; flagged in delivery report.** |

## 3. Ports

| Service | Dev/devstack | Docker (host) |
|---|---|---|
| Main UI | 3000 | 3000 (nginx → static build; `/api` & `/ws` proxied) |
| Main API | 8000 | 8000 |
| Simulator UI | 3001 | 3001 |
| Simulator API | 8001 | 8001 |
| PostgreSQL | 55432 (devstack, user `postgres`, no pw) | 5433→5432 |
| MQTT | 1883 | 1883 |
| Redis | — | 6379 |

DB URLs: `postgresql+psycopg://postgres@127.0.0.1:55432/discom_main` and `…/discom_sim` (devstack). Test DBs: `discom_main_test`, `discom_sim_test` (fixtures create/drop them on demand).

## 4. Repository layout

```
setup/
  README.md  .env.example  docker-compose.yml
  scripts/        devstack.py, link-node-modules.ps1, helpers
  deploy/         nginx/ mosquitto/ postgres/
  docs/           01_TRACEABILITY_MATRIX 02_ARCHITECTURE 03_DATA_MODEL 04_SIMULATOR_API_CONTRACT 05_MAIN_API_CONVENTIONS …
  simulator/
    backend/      app/{core,db,models,network,physics,scenarios,switching,history,publishers,routers,receivers,security}/ tests/ requirements.txt Dockerfile alembic/
    frontend/     src/ package.json vite.config.ts Dockerfile nginx.conf
  main/
    backend/      app/{core,models,modules/<module>/{router,service,models,schemas},engines/{loadflow,forecast,anomaly,health,losses,sld,reports,faults,whatif}}/ tests/ requirements.txt Dockerfile alembic/
    frontend/     src/ package.json vite.config.ts Dockerfile nginx.conf
  tests/e2e/      cross-app tests (start both stacks, drive demos D1–D7)
```
Module rule (main backend): each module owns its tables (`modules/<m>/models.py`), router, schemas, service. Cross-module references use **string asset IDs**, not FKs, except to `assets.asset_id`/`users.id`. Routers are auto-discovered: every `modules/<m>/router.py` exports `router`; `app/main.py` includes all of them under `/api/v1`.

## 5. Dev environment rules (IMPORTANT — project lives in a Google Drive folder)

* **Never** create `.venv`, `node_modules`, DB files, caches or build output inside the project tree *except* via the junction helper below (Drive would try to sync tens of thousands of files and can corrupt a live DB).
* `DEV_HOME = %LOCALAPPDATA%\discom-dev`.
* Python envs: `python -m venv %DEV_HOME%\venv-<stream>` (e.g. `venv-sim-be`, `venv-main-be`), then `pip install -r requirements.txt`. Run with that interpreter explicitly. Pin versions in `requirements.txt` after a successful install (`pip freeze` subset).
* Node: run `python scripts\link_node_modules.py <frontend-dir>` once (the `.ps1` variant is blocked by PowerShell Constrained Language Mode on this machine). It creates `%DEV_HOME%\nm\<key>\node_modules` and a **junction** `<frontend-dir>\node_modules → that folder`. The target must itself be named `node_modules`, otherwise packages cannot resolve their own hoisted dependencies. Only the first install is done by the owner of the frontend; afterwards **do not run `npm install`/`npm ci` in a linked frontend** — npm has been observed replacing the junction with a real directory inside the synced tree. Ask the orchestrator to add a package. Build output goes to `<frontend-dir>\dist` — acceptable but add to `.gitignore`; delete after verification if large.
* Infra: `%DEV_HOME%\venv-devstack\Scripts\python.exe scripts\devstack.py up|down|status|psql <db>` (Postgres 16 on 55432, MQTT on 1883; already installed and verified). Do **not** touch the machine's own PostgreSQL 17 service on 5432.
* PowerShell 5/7 + Git Bash are available. Use forward-slash-safe paths; path contains a space (`D:\Google Drive\...`) — always quote.
* Processes you start in the background must be stopped when done (do not leave stray servers). Use the ports in §3 only for your own app.
* Do not `pip install` into the global interpreter.

## 6. Cross-cutting conventions

* **Time:** all timestamps ISO-8601 UTC (`2026-11-11T14:35:00Z`), stored `timestamptz`. Load profiles use local time **Asia/Kolkata**. The simulator has a virtual clock (speed factor); every message carries `ts` (sim time) and `emitted_at` (wall clock).
* **IDs:** human-readable strings, stable across apps:
  `DISCOM-01`, regions `R1..`, zones `Z1..`, circles `Z1-C1..`, divisions `Z1-C1-D1`, subdivisions `…-S1`, substations `SS01..SS10`, power transformers `PTR-SS01-1`, 11 kV bus sections `BUS-SS01-A`, 33 kV bus `BUS-SS01-33`, feeders `FDR-SS01-01`, DTs `DT-0001`, meters `MTR-000001`, consumers `CON-000001`, switches/breakers/isolators `CB-SS01-01`, `ISO-SS01-01`, `SW-FDR-SS01-01-01`, tie switches `SW-TIE-001`, capacitor banks `CAP-SS01-1`, solar `SOL-01`, BESS `BESS-01`.
* **Units:** V (phase–neutral for `v_r/v_y/v_b`), kV (line–line for `v_ll_kv`), A, kW, kVAr, kVA, Hz, kWh, kvarh, °C, %, per-unit for `v_pu`. Sign: load-side assets report **import positive**; DER reports **generation positive** (BESS discharge positive).
* **Data class label** on every analytic value/response: `measured | calculated | forecast | ai_inferred | simulator`. Telemetry received from the simulator is `measured` with `origin:"simulator"`.
* **Errors:** `{"error":{"code":"…","message":"…","details":{…}}}` with proper HTTP status. **Pagination:** `?page=&page_size=` → `{items,total,page,page_size}`. Never return unbounded lists.
* **Config:** every threshold/parameter in DB table `app_settings` (main) / `sim_config` (simulator) with defaults seeded; env only for infra/secrets. `.env.example` lists all env vars.
* **Logging:** structured JSON logs via stdlib `logging`; request id; no secrets in logs.
* **Idempotent bootstrap:** on startup, apps create schema (dev) / run Alembic (docker: `alembic upgrade head`), then seed *only if empty*. Seeding must never need manual DB steps. Alembic baseline revision is generated once models stabilise (integration phase).
* **Tests:** pytest per backend (`tests/`), API tests with `TestClient`, DB tests against `discom_*_test` on the devstack Postgres.

## 7. Security & governance model

* AuthN: JWT (HS256, secret from env, 8 h access + refresh), passwords hashed (argon2 or bcrypt). Simulator external API: `X-API-Key` with scopes `read|publish|control`.
* AuthZ: RBAC — roles `system_admin, discom_admin, control_room_operator, electrical_engineer, gis_engineer, asset_manager, management_viewer, ai_analyst`; permission strings `<domain>:<action>` checked by a FastAPI dependency `require("alerts:ack")`. Roles→permissions seeded in DB, editable by admin. Data-scope: users carry an org-unit scope (zone/circle/…); queries (incl. AI-generated SQL) are restricted to scope.
* Audit: append-only `audit_log` (who/when/what/entity/before/after/IP/outcome) for all mutations, logins, approvals, integration sends, AI tool calls.
* AI safety: AI tools are classed `read | analyse | propose | execute`. `execute` tools (switching, publishing to external systems) require a persisted approval by a user holding `ai:approve`; the orchestrator can only create `proposal` records. Switching executes **only on the simulator** through `/api/v1/switching/command` with `approval_ref`. All steps (inputs, outputs, evidence, confidence, tool, agent, duration) logged in `agent_runs/agent_steps`.
* Text-to-SQL: single statement, `SELECT`/`WITH` only, table/column allow-list, no functions outside allow-list, forced `LIMIT`, statement timeout, read-only role/transaction, org-scope predicate injection.

## 8. Graceful degradation matrix

| Missing | Behaviour |
|---|---|
| LLM provider/key | deterministic intent router + template Text-to-SQL + rule-based agents; UI shows "Deterministic mode" badge |
| PostGIS / Timescale | plain tables + bbox math; documented |
| Redis | in-process cache/queues |
| MQTT broker down | connector shows `error`, falls back to REST polling when configured; auto-reconnect |
| Simulator down | connectors `degraded`, retry with backoff; UI stale/grey indicators; dashboards show last-known with timestamps |
| Map tile server unreachable | blank grid background; assets/layers still render (`VITE_TILE_URL` configurable) |

## 9. Module ↔ route map (main UI)

`/login` · `/` Executive Dashboard · `/gis` · `/assets`, `/assets/:id` · `/topology` · `/sld`, `/sld/:id` · `/loadflow` · `/whatif` · `/rms` · `/losses` · `/energy` · `/forecast` · `/integration` · `/agents` · `/copilot` · `/nlq` · `/alerts` · `/outages` · `/reports` · `/knowledge` · `/admin/users` · `/admin/audit` · `/admin/config`.
Simulator UI: `/login` · `/` dashboard · `/network` · `/telemetry` · `/scenarios` · `/switching` · `/history` · `/integration` (published streams, API keys, received insights per target system) · `/events`.
