# DISCOM Grid Intelligence Platform + Grid Simulator

Two independent web applications built for the APEPDCL AI-enabled utility analytics evaluation:

| App | URL | What it is |
|---|---|---|
| **Main platform** | http://localhost:3000 (API `:8000/docs`) | Dashboard, GIS, assets, SLD editor, load flow & what-if, RMS, integration hub, alerts/outages, losses/energy/forecast, AI agents, Copilot, Text-to-SQL, reports, admin |
| **Grid simulator portal** | http://localhost:3001 (API `:8001/docs`) | Synthetic DISCOM network (10 substations, 50 feeders, 200 DTs, 2 000 meters, solar, BESS) generating physically consistent telemetry, scenarios, switching, history; also the "external systems" (SCADA/GIS/AMI/OMS/Billing/ERP/Asset-Mgmt) the platform integrates with, including receivers for its outbound AI insights |

The simulator never touches the platform's database: telemetry reaches the platform only through MQTT/REST/WebSocket, exactly as real IT/OT systems would deliver it, and AI insights flow back to receiver endpoints that store them.
All geography and assets are **synthetic** (around Pune by default) and do not represent real DISCOM assets.
The organisation follows the MSEDCL structure **DISCOM → Region → Zone → Circle → Division → Sub-division → Substation** with placeholder names (e.g. "Pune Region", "Pune Zone", "Baramati Zone"); the main platform ingests it through the master sync and understands both names and ordinals ("Zone 1") in the NLQ/Copilot.

## Start (Docker)

```bash
cp .env.example .env          # optional, every value has a default
docker compose up -d --build
```
First start generates the network and history (a few minutes); `docker compose ps` shows health.
**Docker status:** the compose files were written and statically checked on a machine without Docker; they have not been built or run. Report problems against `docs/status/DEVOPS.md` once verified.

## Start without Docker (what the code was actually run on)
On a Windows machine without Docker, with Python 3.12 and Node 22+:
```
%LOCALAPPDATA%\discom-dev\venv-devstack\Scripts\python.exe scripts\devstack.py up              # embedded PostgreSQL 16 :55432 + MQTT :1883
%LOCALAPPDATA%\discom-dev\venv-devstack\Scripts\python.exe scripts\run_local_stack.py up --wait  # simulator, main API, both UIs
```
All runtime state (virtual environments, `node_modules`, databases, builds, logs) lives under `%LOCALAPPDATA%\discom-dev`, **outside** the project folder, so it can sit in a synced drive. Details, rules and troubleshooting: `docs/ADMIN_MANUAL.md` §8 and `docs/02_ARCHITECTURE.md` §5. The backends install from the single pinned `main/backend/requirements.txt` / `simulator/backend/requirements.txt`; the main database schema is created by Alembic (`0001_baseline`, verified drift-free) — or by `AUTO_CREATE_SCHEMA=true` in development.

## Demo credentials (change before any real deployment)
Main platform (password `Demo@12345`): `sysadmin`, `discomadmin`, `operator`, `engineer`, `gisengineer`, `assetmgr`, `viewer`, `analyst`.
Simulator portal (password `Sim@12345` locally; set `SIM_SEED_PASSWORD` for any server — `deploy/linux/generate-env.sh` does): `simadmin`, `simoperator`, `simviewer`. Simulator API key for integrations: `sim-demo-key-change-me`.

## No LLM needed
The AI features work in deterministic mode out of the box (rule-based intent routing, template Text-to-SQL, rule-based agents, BM25 retrieval). An OpenAI-compatible or Ollama provider can be configured in Admin → Configuration; its output is always passed through the same SQL validator and approval gates.

## Safety model
AI never operates equipment. Agents create *proposals*; execute-class actions (switching, outbound publication) require a recorded approval by a user with `ai:approve` (and `ops:switch` for switching). Approved switching executes **only on the simulator**.

## Documentation
| Document | Purpose |
|---|---|
| `docs/USER_MANUAL.md` | module walkthroughs and the seven demonstration flows |
| `docs/ADMIN_MANUAL.md` | users/roles/RBAC, settings, audit, backups, monitoring, running without Docker, troubleshooting |
| `docs/JENKINS_DEPLOYMENT.md` | **Git + Jenkins deployment to a Linux server**: repository setup, server preparation, Jenkins configuration, pipeline stages, rollback/restore, security checklist |
| `docs/DEPLOYMENT_GUIDE.md` | Docker Compose, env reference, ports, volumes, upgrades, security hardening, sizing |
| `docs/INTEGRATION_GUIDE.md` | connectors, MQTT topics, mapping, CSV import, outbound publishing with verified acknowledgement |
| `docs/AI_CONFIGURATION.md` | LLM provider (optional), knowledge base, Text-to-SQL security model, agent governance |
| `docs/api/` | generated API reference (main platform + simulator) |
| `docs/01_TRACEABILITY_MATRIX.md` … `05_MAIN_API_CONVENTIONS.md` | requirements, architecture, data model, simulator contract, API conventions |
| `docs/VERIFICATION_STATUS.md` | what each stream claimed versus what was independently re-run, and known limitations (**read this before relying on any result**) |
| `docs/status/` | per-stream evidence (`HANDOFF.md`, `DEVOPS.md`, …) |
