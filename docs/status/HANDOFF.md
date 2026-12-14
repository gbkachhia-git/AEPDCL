# HANDOFF — final state (2026-11-12)

The build is feature-complete against the BRIEF/Excel and verified end to end on a no-Docker local stack. Read `docs/VERIFICATION_STATUS.md` (claimed vs independently re-run, with the final addendum), `docs/COMPLIANCE_MATRIX.md` (every Excel point/RFP item/module/demo/acceptance item with status) and `docs/TESTING_REPORT.md` before relying on any result.

## Run it (Windows, no Docker — what the code was actually run on)
```
%LOCALAPPDATA%\discom-dev\venv-devstack\Scripts\python.exe scripts\devstack.py up                       # Postgres 16 :55432 + MQTT :1883
%LOCALAPPDATA%\discom-dev\venv-devstack\Scripts\python.exe scripts\run_local_stack.py up --wait         # simulator :8001, main API :8000, UIs :3001 / :3000
%LOCALAPPDATA%\discom-dev\venv-devstack\Scripts\python.exe scripts\run_local_stack.py up --reset-main --wait   # clean bootstrap (~15 min incl. 14-day backfill)
%LOCALAPPDATA%\discom-dev\venv-e2e\Scripts\python.exe -m pytest tests/e2e -q                            # 58 tests, ~4 min, stack must be up
```
Runtime state (venvs, node_modules junctions, databases, builds, logs) lives under `%LOCALAPPDATA%\discom-dev`, never in this Drive folder. Rules: never `devstack down` while anything runs; never `npm install/ci` in a linked frontend (npm replaces the node_modules junction with a real directory inside the synced tree) — see `docs/02_ARCHITECTURE.md` §5.
Docker: `docker compose up -d --build` (see `docker-compose.yml`, `.env.example`, `docs/DEPLOYMENT_GUIDE.md`). **Never built or run — no Docker on the dev machine.**
Logins: README. Simulator API key: `sim-demo-key-change-me`.

## Verified (orchestrator re-ran): `tests/e2e` 57 passed (58 after the 2026-12-13 Region change, see HIERARCHY-MAIN.md) on a stack rebuilt from an empty DB; engines 157 passed. Everything else: stream-reported, see VERIFICATION_STATUS.md.

## Known gaps / next steps (honest list)
1. Docker/compose runtime, Mosquitto auth, PostGIS & TimescaleDB paths — unverified.
2. `alembic upgrade head` was verified on an empty DB (67 tables, no drift) but not on the full canonical bootstrap path (the local stack uses `AUTO_CREATE_SCHEMA=true`).
3. LLM provider path tested only against a stub; forecasts need ≥14 days history (simulator now seeds 14); health-index weights uncalibrated; commercial-loss/AT&C rest on stated assumptions; what-if cost figures are placeholders.
4. Not built (mobile app is explicitly NOT required): `must_change_password`, per-phase unbalanced load flow, Capacitor/tap actuation in the simulator (agent proposals for those are advice + SCADA publish).
5. Visual verification is partial: dashboard and GIS were inspected by screenshot, 23 main + 9 simulator pages were walked by QA-UI (6 clean screenshots in `docs/screenshots/`); most screens are DOM/API-verified.
6. Steady state still shows ~56-58 low-severity alerts (power factor, load imbalance) from a few DTs just past thresholds — a simulator characteristic; retune `simulator/backend/app/physics` PF/unbalance profile if a quieter demo is wanted (requires history regeneration + main re-sync).
7. Cleanup of stray stores in `%LOCALAPPDATA%\discom-dev\nm` (`node_modules`, `admin-sandbox`, content of `main_frontend` other than `node_modules`).
8. Shared dev tree caveat: the main UI auto-discovers `src/modules/*/module.ts`; a module importing a missing page blanks the whole app in dev (fine in production builds).
