# Deployment Guide

> **Deploying from Git with Jenkins to a Linux server?** See `docs/JENKINS_DEPLOYMENT.md` (pipeline, server preparation, rollback). Note: `VITE_DEMO_HINTS` now defaults to `false` and `VITE_DEMO_PASSWORD` to empty — they are baked into the public UI bundle at build time.


**Status of this guide:** the Docker artefacts (`docker-compose.yml`, four Dockerfiles, nginx configs, Mosquitto config, Postgres init script) were written and **statically reviewed** on a machine without Docker. They have **never been built or run**. The applications themselves were run natively against the equivalent services (PostgreSQL 16 + an MQTT broker). Read `docs/status/DEVOPS.md` before relying on this guide.

## 1. Topology and ports
| Service | Image / build | Host port | Notes |
|---|---|---|---|
| `postgres` | `timescale/timescaledb-ha:pg16` (PostgreSQL 16 + PostGIS + TimescaleDB) | **5433**→5432 | two databases: `discom_main`, `discom_sim`; read-only role `discom_ro` |
| `mosquitto` | `eclipse-mosquitto:2` | 1883 (MQTT), 9001 (WebSocket) | password file generated at start from `MQTT_USERNAME/PASSWORD` |
| `redis` | `redis:7-alpine` | 6379 | **optional** (`--profile redis`); the apps do not need it |
| `simulator-backend` | `./simulator/backend` | 8001 | seeds network + 14 days history on first start; `SIM_AUTOSTART=true` |
| `simulator-frontend` | `./simulator/frontend` (nginx) | 3001 | proxies `/api`, `/ws` to the simulator backend |
| `main-backend` | `./main/backend` | 8000 | runs `alembic upgrade head`, then uvicorn (single worker!) |
| `main-frontend` | `./main/frontend` (nginx) | 3000 | proxies `/api`, `/ws`, `/health`, `/docs` to the main backend |

Start order is enforced with health checks: postgres + mosquitto → simulator-backend → main-backend → frontends.

## 2. Quick start
```bash
cp .env.example .env        # optional; every value has a default — CHANGE the secrets
docker compose up -d --build
docker compose ps           # wait until simulator-backend and main-backend are "healthy"
```
Open http://localhost:3000 (main) and http://localhost:3001 (simulator). Login: `operator` / `Demo@12345`, simulator `simoperator` / `Sim@12345`.

**First-start timeline (estimates from native runs; not measured under Docker):** images build (several minutes, first time) → simulator creates the network and 14 days of history (≈1 min) → main backend migrates the schema, seeds users/roles/settings, syncs ~630 network assets + 2 000 meters + 2 000 consumers, then backfills history newest-day-first (usable within seconds, complete in a few minutes) → live ingestion. The `main-backend` healthcheck allows 90 s start period; the simulator 180 s.

## 3. Environment reference (`.env`)
| Variable | Default | Purpose |
|---|---|---|
| `POSTGRES_USER` / `POSTGRES_PASSWORD` | postgres / postgres | superuser (**change**) |
| `POSTGRES_HOST_PORT` | 5433 | host port (avoids clashing with a local PostgreSQL) |
| `MAIN_DB_NAME`, `SIM_DB_NAME` | discom_main, discom_sim | database names |
| `MAIN_DB_RO_USER` / `MAIN_DB_RO_PASSWORD` | discom_ro / discom_ro_change_me | read-only role for AI SQL (**change**); passed to the backend as `NLQ_RO_USER/PASSWORD` |
| `MQTT_USERNAME` / `MQTT_PASSWORD` | discom / discom_mqtt_change_me | broker account used by both apps (**change**) |
| `MQTT_HOST_PORT`, `MQTT_WS_HOST_PORT` | 1883, 9001 | host ports |
| `SIM_API_KEY` | sim-demo-key-change-me | key the platform uses against the simulator (**change**; must match on both sides — compose does) |
| `SIM_JWT_SECRET` | (placeholder) | simulator portal JWT secret (**change**) |
| `SIM_AUTOSTART` / `SIM_SEED_HISTORY_DAYS` / `SIM_SEED` | true / 14 / 20261111 | simulator behaviour |
| `JWT_SECRET` | (placeholder) | main API JWT secret, ≥32 bytes (**change**) |
| `CORS_ORIGINS` | http://localhost:3000 | allowed browser origins |
| `ENV`, `LOG_LEVEL` | production, INFO | |
| `SEED_DEFAULT_PASSWORD` | Demo@12345 | password of the 8 seeded users (applies only to an empty user table) |
| `VITE_DEMO_HINTS` | true | login-page hints; set `false` outside demos |
| `LLM_API_KEY` | (empty) | optional LLM key; provider/base URL/model are set in the UI |
| `VITE_TILE_URL` | OpenStreetMap | map tile server (build-time); point to a local tile server for air-gapped use |
| `SMTP_*`, `SMS_WEBHOOK_URL` | (empty) | optional escalation channels; otherwise notifications are only recorded |
Fixed by compose (not in `.env`): `AUTO_CREATE_SCHEMA=false` (schema comes from Alembic), `INTEG_AUTOSTART/AUTOSYNC/BACKFILL=true`, `ALERTS_WORKERS=true`, `REPORTS_DIR=/data/reports`.

## 4. Volumes
`pgdata` (PostgreSQL), `mosquitto-data` (retained messages), `reports` (generated report files). Back up `pgdata` via `pg_dump` (see `ADMIN_MANUAL.md` §6) rather than by copying the volume.

## 5. Upgrades
Pull/rebuild images and `docker compose up -d`. The main backend runs `python -m alembic upgrade head` on every start; revision `0001_baseline` creates the full schema (guarded PostGIS/TimescaleDB steps; verified on plain PostgreSQL 16 — the extension branches are **unverified**). New releases add revisions; take a `pg_dump` first. The simulator has its own Alembic baseline.

## 6. Security hardening checklist
- [ ] Replace **every** placeholder secret: `POSTGRES_PASSWORD`, `MAIN_DB_RO_PASSWORD`, `MQTT_PASSWORD`, `SIM_API_KEY`, `SIM_JWT_SECRET`, `JWT_SECRET`; change the seeded users' passwords; set `VITE_DEMO_HINTS=false`.
- [ ] Put TLS in front: terminate HTTPS at a reverse proxy/ingress for ports 3000/3001 (the nginx containers speak plain HTTP; `proxy_set_header X-Forwarded-Proto` is set and uvicorn runs with `--proxy-headers`); set `CORS_ORIGINS` to the real https origin(s). The RFP asks for TLS 1.3/mutual TLS between components — not configured in this release.
- [ ] Do not publish internal ports in production: remove the host mappings for `postgres` (5433), `mosquitto` (1883/9001), `simulator-backend` (8001) and `main-backend` (8000) unless needed; keep the MQTT broker on an internal network, enable TLS listeners (8883) if clients are external.
- [ ] Mosquitto: `allow_anonymous false` is already set; add per-topic ACLs for real publishers (a file ACL, one user per system) — not provided.
- [ ] The simulator is a **demo/test tool**: do not expose its portal or API-key endpoints to untrusted networks.
- [ ] Run **one** `main-backend` replica (in-process ingestion state, WebSocket hub, schedulers). Horizontal scaling would need a shared bus/queue (not implemented).
- [ ] Review the audit log retention and back-ups; restrict `admin:*` and `ai:approve`/`ops:switch` to trained users.
- [ ] Penetration testing / vulnerability scanning (RFP §security) was **not** performed.

## 7. Sizing (estimates — not measured under Docker)
Observed natively with the default network (≈2 300 monitored assets): telemetry ≈ **93 messages/s** (the platform sustained 280–530 msg/s in tests, measured on a loaded machine); persisted history ≈ 0.6 M rows/day with decimation (≈ 417 k HT + 192 k meter rows). Plan roughly **4 vCPU / 8 GB RAM / 50 GB disk** for a demo with a few days of data, and more disk for long history; PostgreSQL with TimescaleDB compression/retention is recommended beyond 30 days. A 12-core/24 GB laptop ran the whole stack plus many parallel development tools.

## 8. Air-gapped / offline use
No paid or external service is required. Without internet: map tiles (set a local tile URL or accept the blank grid), LLM (deterministic mode), fonts (bundled), package installs (build images where internet is available).
