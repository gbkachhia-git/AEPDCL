# Administrator Manual

For system administrators (`sysadmin`, `discomadmin`). Deployment itself is in `docs/DEPLOYMENT_GUIDE.md`. Facts below come from the code and status files; items marked **(unverified)** were not run on the development machine.

## 1. Users, roles and permissions (Admin → Users)
* Create/edit users (username, name, e-mail, organisation-unit **scope**, active flag, roles), reset password (also revokes the user's sessions), unlock a locked account (5 failed logins lock for 15 min — `LOGIN_MAX_FAILURES`, `LOGIN_LOCK_MINUTES`), deactivate/delete. Only a `system_admin` may deactivate a `system_admin`. *"Force password change at next login" is not implemented* (no column/flow) — reset the password and tell the user instead.
* **Scope:** a user bound to a region/zone/circle/division/sub-division only sees (and queries — including Text-to-SQL) assets inside it.
* **Roles → permissions** (seeded; editable in the Roles tab with a mandatory audit note; `system_admin` is locked):

| Role | Permissions |
|---|---|
| system_admin | all |
| discom_admin | all except `admin:roles` |
| control_room_operator | dashboard, gis, assets:read, sld:read, loadflow:read, telemetry:read, alerts:read/ack/assign/resolve, outages:read/manage, integration:read, ai:copilot, ai:nlq, ai:agents:read/run, **ai:approve**, **ops:switch**, reports:read/generate, knowledge:read |
| electrical_engineer | operator set minus `ops:switch`, plus sld:edit, loadflow:run, whatif:run, assets:write, alerts:configure, ai:agents:manage |
| gis_engineer | dashboard, gis, assets:read/write/connectivity, sld:read/edit, telemetry:read, integration:read, reports:read, ai:copilot |
| asset_manager | dashboard, gis, assets:read/write/delete/connectivity, sld:read/approve, outages:read, reports:read/generate, ai:copilot, ai:nlq |
| management_viewer | dashboard, gis, assets:read, alerts:read, outages:read, reports:read/generate, ai:copilot, ai:nlq, knowledge:read |
| ai_analyst | dashboard, gis, assets:read, loadflow:read, telemetry:read, ai:copilot, ai:nlq, ai:agents:read/run/manage, reports:read/generate, knowledge:read/manage |
The live matrix (38 permissions) is the one in the database; this table is the seeded default. Per-endpoint requirements: `docs/api/main-api.md`.
* **Change the demo password** (`SEED_DEFAULT_PASSWORD` applies only when the user table is empty) and set `VITE_DEMO_HINTS=false` before any non-demo use.

## 2. Settings and thresholds (Admin → Configuration)
Typed, validated, with per-field reset-to-default, review-before-save and change history. Categories: thresholds (voltage 0.95/1.05 normal, 0.90/1.10 warning; loading 80/90/100 %; frequency 49.5/50.5; PF 0.90; loss, temperature), telemetry & ingestion (`telemetry.stale_after_s` 120, `ingest.store_interval_s.ht` 60 / `.meter` 900), alerts (`alerts.reminder_after_min` 5, `alerts.escalate_after_min` 15, dedupe window), load flow, AI (see `docs/AI_CONFIGURATION.md`), integration, dashboard, analytics (**tariffs are assumptions**, `energy.tariff.*`). Secrets are write-only and shown masked. Threshold changes take effect everywhere (map, SLD, alerts, dashboard) within seconds (cache TTL 5 s).

## 3. Audit trail (Admin → Audit)
Append-only: a database trigger rejects UPDATE/DELETE on `audit_log`. Filter by actor, action, entity, outcome, time; before/after JSON diff; export CSV/XLSX/JSON. Logged: logins, user/role/setting changes, asset and topology changes, SLD approvals, alert actions, integration sends, AI tool calls, proposals, approvals, executions.

## 4. Integration administration
Connectors, mappings, routes, dead letters, CSV import and the publisher are described in `docs/INTEGRATION_GUIDE.md`. Admin tasks: set the simulator/real-system base URL and API key; enable/disable connectors; check last-sync and failed counts after each change; replay or discard dead letters; edit the routing table (which insight kinds go to which systems). Run **one backend worker** (ingestion state is in-process).

## 5. Simulator administration (`:3001`, users `simadmin` / `simoperator` / `simviewer`, password `Sim@12345`)
Network configuration and regeneration (destructive: clears history — confirmation required), history generation (1/7/30/90 days; runs in a worker process so the API stays responsive), scenarios, switching, API keys (shown once; scopes read/publish/control), receiver fault injection (`normal / reject_next_n / offline / slow`). Change `SIM_API_KEY` and `SIM_JWT_SECRET` for anything beyond a demo. After regenerating the network, the main platform re-syncs; assets that vanished at the source are marked out-of-service (not deleted).

## 6. Backup, restore, retention
* **Backup (Docker):** `docker compose exec postgres pg_dump -U postgres -Fc discom_main > discom_main.dump` (and `discom_sim`); also back up the `reports` volume (generated report files). **Restore:** create the database, `pg_restore -d discom_main discom_main.dump`, then `alembic upgrade head` (inside `main-backend`: `docker compose exec main-backend python -m alembic upgrade head`). **(unverified — Docker not available here; the same `pg_dump`/`pg_restore` commands work against any PostgreSQL 16.)**
* **Retention:** there is **no automated purge job** in this release. Raw telemetry is decimated at ingest (60 s HT / 900 s meters) and rolled up hourly/daily; plan your own retention (e.g. drop `telemetry` partitions/rows older than N days, or enable TimescaleDB retention policies). Report files accumulate under `REPORTS_DIR`.
* Alembic: the main database is created by migration `0001_baseline`; verified no drift against the models (`alembic check`). Upgrades: pull the new image, the container runs `alembic upgrade head` on start.

## 7. Monitoring and logs
* Health: main `GET :8000/health` (db, PostGIS/Timescale flags, WebSocket stats); simulator `GET :8001/health`; the UI "System Status" page shows backend health and live WebSocket state. Integration page: connector status, ingest rate, queue depth, API latency. Logs are JSON on stdout (request id, durations); `docker compose logs -f main-backend`.
* Typical signs: many grey (stale) assets ⇒ ingestion lag or broker down (check Integration → connectors and the MQTT broker); alerts not appearing ⇒ `ALERTS_WORKERS`; forecasts labelled "limited history" ⇒ <14 days loaded (`integration.backfill_days`).

## 8. Running without Docker (Windows development/demo machines)
All runtime state is kept **outside** the project folder (it may sit in a synced Google Drive folder) under `%LOCALAPPDATA%\discom-dev`.
```
%LOCALAPPDATA%\discom-dev\venv-devstack\Scripts\python.exe scripts\devstack.py up          # PostgreSQL 16 :55432 + MQTT :1883
%LOCALAPPDATA%\discom-dev\venv-devstack\Scripts\python.exe scripts\run_local_stack.py up --wait   # simulator, main API, both UIs
%LOCALAPPDATA%\discom-dev\venv-devstack\Scripts\python.exe scripts\run_local_stack.py status | logs main | down
```
(`run_local_stack.py --reset-main` rebuilds the main database from scratch: schema → seed → master sync → backfill. See its docstring.) Rules that avoid known problems: never `devstack.py down` while the stack is in use; never run `npm install`/`npm ci` in a frontend that uses the `node_modules` junction (it replaces the junction with a real folder inside the synced tree); keep Python 3.12 and the pinned `requirements.txt` (pandapower needs pandas 2.3.x).

## 9. Troubleshooting
| Symptom | Check |
|---|---|
| Login works but pages are empty | first sync/backfill still running (Integration → Overview); simulator reachable? |
| "Provider unavailable" in AI pages | harmless — deterministic mode answers; verify `ai.*` settings / key |
| Map blank | tile server unreachable (set `VITE_TILE_URL` to a reachable/local tile server) |
| Port already in use | 3000/3001/8000/8001/1883; PostgreSQL maps to host 5433 in compose |
| `docker compose up` fails | **(unverified here)** see `docs/status/DEVOPS.md` for what was and wasn't checked |
| Simulator values frozen | Simulator → Dashboard state must be *running* (not paused/stopped); speed factor |
| Embedded dev MQTT broker (amqtt) stalls | `devstack.py up` restarts it; REST fail-over keeps ingesting. Mosquitto (Docker) is the production broker |
| What-if catalog says a scope is required (HTTP 422) on a brand-new database | expected until the first master sync has loaded the network (the former HTTP 500 was fixed) |
