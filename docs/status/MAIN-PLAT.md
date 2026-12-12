# MAIN-PLAT — status (main platform backend core)

Owner scope: `main/backend/**` except `app/engines/**`, `tests/engines/**`, `requirements-engines*.txt`.
API tables: `docs/05_MAIN_API_CONVENTIONS.md` §7 · table notes: `docs/03_DATA_MODEL.md` §4 · developer README: `main/backend/README.md`.

## 1. How to run
```powershell
$dev = "$env:LOCALAPPDATA\discom-dev"
& "$dev\venv-devstack\Scripts\python.exe" scripts\devstack.py up           # Postgres 16 :55432 + MQTT :1883 (idempotent, already running)
cd main\backend
& "$dev\venv-main-be\Scripts\python.exe" -m uvicorn app.main:app --host 0.0.0.0 --port 8000
& "$dev\venv-main-be\Scripts\python.exe" -m pytest tests --ignore=tests/engines -q      # real Postgres, creates/drops discom_main_test
```
* Server currently running on **:8000** (PID in `%LOCALAPPDATA%\discom-dev\main-be.pid`; logs `main-be.out.log` / `main-be.err.log`). Swagger `/docs`.
* Env (see `.env.example`): `DATABASE_URL`, `JWT_SECRET`, `AUTO_CREATE_SCHEMA`, `SEED_ON_START`, `SEED_DEFAULT_PASSWORD`, `CORS_ORIGINS`, `SIM_BASE_URL`, `SIM_API_KEY`, `MQTT_*`.
* Seeded users (password `Demo@12345`): `sysadmin, discomadmin, operator, engineer, gisengineer, assetmgr, viewer, analyst`.

## 2. Built (RTM mapping)
| Capability | RTM | Where |
|---|---|---|
| App factory, config, JSON logging + request-id, error envelope, CORS, module auto-discovery (+ `hooks.py` start/stop), guarded bootstrap (schema, optional PostGIS/Timescale, audit trigger, seeds, advisory lock), Alembic scaffolding | A18, A20 | `app/main.py`, `app/core/*`, `alembic/` |
| JWT access + rotating refresh, argon2, lockout, change-password, token revocation by `token_version` | A18 | `modules/auth` |
| RBAC: 38 permissions, 8 seeded roles (exact docs/05 §2 matrix), `require()/require_any()`, org-unit data scoping, privilege-escalation + last-admin guards, custom roles | A18, M18 | `core/permissions.py`, `core/deps.py`, `modules/admin` |
| Append-only audit trail (DB trigger), query API, CSV/XLSX/JSON export, denied-access auditing | A18, M19 | `core/audit.py`, `modules/admin` |
| DB-backed settings (all thresholds, typed validation, ordering rules, secret masking, audit, cache), classification helpers | M20, rule 8 | `core/settings_service.py`, `modules/settings` |
| WebSocket hub `/ws/live` (JWT, close 4401, per-channel permissions, subscribe/unsubscribe/ping, per-asset coalescing at `ingest.ws_throttle_hz`, bounded queues, thread-safe `hub.publish`) | A17 | `core/ws_hub.py`, `modules/ws` |
| Org hierarchy + asset registry (CRUD, history, soft delete + dependency rules, revive, health status, search incl. consumers/locality, bbox, summary, maintenance CRUD, consumers, org-unit CRUD) | X1.1, A1, A3 | `modules/assets` |
| Connectivity in DB: rule matrix (type pairs, voltage compatibility, duplicates, single-parent radial, no supply loops), upstream/downstream traversal, impact (assets + consumers), energised-source check, switch operations with radial/tie rule | X1.1, A1, A3 | `modules/assets/connectivity.py` |
| Hierarchy tree with rolled-up counts, lazy expansion | X1.1 | `modules/assets/hierarchy.py` |
| GeoJSON for GIS (+ live `status_class`/colour from thresholds, stale→no_comms, supply lost→de_energised) | X2.1, A2 | `modules/assets/geo.py` |
| Idempotent bulk upsert for the Integration Hub (org units, assets, connections, consumers; dry-run; per-record errors) | X1.2 | `modules/assets/bulk.py` |
| Telemetry storage: wide `telemetry`, `telemetry_latest` (merge + out-of-order safe), hourly/daily rollups; repository + read APIs (latest/series/compare/coverage), `range` filters | X1.4, A6, A13 | `modules/telemetry` |

## 3. Verified (automated, real PostgreSQL 16 — `pytest`, 104 tests)
**104 passed, 0 failed** (209 s) — `tests/test_auth.py` (26: login/refresh/lockout/password, 8-role matrix, endpoint RBAC matrix, denied-audit), `test_admin_audit.py` (11), `test_settings.py` (16), `test_ws.py` (7), `test_assets.py` (15), `test_connectivity.py` (19), `test_telemetry_repo.py` (10). Run on 2026-11-11 against embedded PostgreSQL 16 (no PostGIS/Timescale).
Bugs found & fixed by the tests during development: rollup first-bucket energy delta (`GREATEST(NULL,0)`), unreliable driver `rowcount` for multi-row inserts (now `RETURNING`), fixture teardown deadlock (session held locks during TRUNCATE).

Highlights of what the tests prove: RBAC matrix for all 8 roles on representative endpoints + `/auth/me` permission sets equal the documented matrix; lockout/refresh-rotation/token-version invalidation; audit rows for every mutation and DB-level UPDATE/DELETE rejection; threshold validation incl. ordering and effect on classification; WS 4401, permission-filtered channels, coalescing and cross-thread publish; asset CRUD + history + soft delete + revive; bulk-upsert idempotency (second run = all `skipped`); connectivity rules (valid + invalid), traversal, tie/radial rule + restoration through a tie; hierarchy counts; telemetry idempotent insert, partial-message merge, bucket math (AVG vs MAX for cumulative registers), hourly/daily rollups incl. cross-bucket energy deltas; GeoJSON status colouring.

Live smoke (manual): login → `/auth/me` → `/settings/thresholds` → 403 on `PUT /settings` as operator, against the running :8000 server.

## 4. Known gaps / deviations (be blunt)
* **PostGIS / TimescaleDB paths are untested** — neither exists on the dev machine (local PG17 has only pg_trgm; embedded PG16 only `vector`). The code creates `geom` + GIST + trigger / calls `create_hypertable` only when `CREATE EXTENSION` succeeds, and all spatial queries use the portable bbox columns, so behaviour is identical without them. Verify on the `timescale/timescaledb-ha:pg16` image during DEVOPS.
* **No Alembic baseline revision yet** (by design, generated during integration once all modules' models exist); until then `AUTO_CREATE_SCHEMA=true` (create_all under an advisory lock) is the schema mechanism — also in the Dockerfile. `create_all` does not alter existing tables, so schema changes between runs on a persistent DB need a drop/recreate until migrations exist.
* `requirements.txt` holds core deps only (engines have their own files); the final Docker install must merge them. Dockerfile is **not built** (no Docker on the machine).
* Telemetry rollups are a function (`repository.rollup`) — nothing schedules them yet (INTEG worker should call hourly/daily + `mark_stale`).
* `/telemetry/series` always reads raw `telemetry` (rollup tables are for reports/NLQ); fine for the demo volumes, needs the rollups switch-over for 90-day/meter-level ranges.
* Org scope is applied to assets/telemetry/consumers; module-owned tables (alerts, outages…) must apply `scoped_filter` themselves.
* WebSocket delivery is in-process (single worker). Multi-worker deployment would need Redis pub/sub in `Hub` (not implemented; run uvicorn with one worker).
* Rate limiting beyond account lockout is not implemented.

## 5. Hand-off notes
* **INTEG**: ingestion = `repository.normalize_message(envelope)` → `bulk_insert(db, rows)` + `upsert_latest(db, rows)` → `hub.publish("telemetry", {...})`; honour `ingest.store_interval_s.*` yourself (repository stores whatever you pass). Master-data sync = `POST /assets/bulk-upsert` (or `bulk.bulk_upsert(db, principal, payload)` in-process with a service principal; `Principal` is a plain dataclass). Schedule `rollup('hourly'|'daily')` and `mark_stale()`. Module start/stop hooks: create `app/modules/<m>/hooks.py`.
* **GRID**: `connectivity.traverse/impact/upstream_roots` + `asset_connections` (`length_km`, `r/x/c_ohm_per_km`, `rated_a`, `conductor_type`) give the topology for pandapower; switch states live on assets (`switch_state`) and edges (`state`). `hub.publish("topology", …)` is already emitted on connect/disconnect/switch.
* **GISDASH**: `GET /assets/geojson?include_telemetry=true` returns colours/classes; `GET /assets/summary`; `GET /hierarchy/tree`; thresholds via `GET /settings/thresholds`.
* **AI**: allow-list tables/columns from `app/models` (telemetry wide columns in `models/telemetry.py::VALUE_COLUMNS`); apply `scope_unit_ids()` to generated SQL; use `audit.record` for every tool call.
