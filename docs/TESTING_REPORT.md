# Testing Report

> **Addendum — final orchestrator verification (2026-11-12). Where it conflicts with older text below, this supersedes it.**
> * **2026-12-13 Region level / MSEDCL hierarchy (main platform), re-run on a stack rebuilt from empty databases:** `tests/e2e` **58 passed (197 s)**; backend/frontend suite counts in `status/HIERARCHY-MAIN.md` (earlier counts below are the 2026-11-12 baseline and are superseded where they differ).
> * **End-to-end re-run by the orchestrator:** `tests/e2e` on a stack rebuilt from an EMPTY main database against the final simulator (14-day history): **57 passed (254 s)**. Bootstrap timeline: backend healthy 9.7 s, 2 632 assets synced 41.9 s, live telemetry 42.3 s, 14-day backfill complete 925 s (469 873 rows, 17 chunks). A later restart resumed the backfill with 0 new rows.
> * **One real defect found by that run and fixed:** `GridMonitoringAgent.scan_issues` raised `KeyError: 'voltage:<feeder>'` for a voltage alert without a telemetry-derived issue, which failed the D6 executive-summary run. Fixed in `agents/agents.py`; regression tests `main/backend/tests/agents/test_scan_issues_regression.py` (3 pass; confirmed to reproduce the exact KeyError on the old code). One test-isolation weakness also fixed: D2, D6 and D7 all overloaded DT-0042 back to back, so D7 now uses its own transformer (DT-0077); D7 passes alone in 26 s.
> * **Simulator:** final full suite **126 passed in one clean run**; the energy-balance failure (F1) is resolved (DT HV power is derived from LV power plus modelled loss; tolerance ±1 % + 0.5 kWh). Steady-state SCADA alarms are now 0-2 (was about 83). The main app still shows roughly 56-58 low-severity alerts in steady state (about 25 power-factor and 19 load-imbalance) from DTs just past the 0.90 pf / 10 % unbalance thresholds — a simulator characteristic that was left as is.
> * **Visual verification (supersedes every "never visually inspected" statement):** the browser pane had simply been hidden. Once shown, the orchestrator inspected the login, dashboard and GIS map by screenshot (real data; 15-layer panel with counts; clustering; legend; live status chip), and QA-UI walked 23 main-app routes and 9 simulator pages (0 console errors, no horizontal overflow, viewer RBAC) with 6 clean screenshots in `docs/screenshots/`. Most other screens remain verified by DOM/API evidence, not by eye. The GIS Consumers layer now returns 2 000 consumers (QA-UI fix, GIS suite 37).
> * **Still unverified:** Docker/compose build and run (A20), Mosquitto, PostGIS/TimescaleDB, a real LLM (stub only), `alembic upgrade head` on the full canonical bootstrap path (verified on an empty DB only), opening the XLSX exports in Excel itself.

Date: 2026-11-12. Written from the status files of every stream (`docs/status/*.md`, esp. `E2E.md`) plus two independent re-runs (below). Companion documents: `docs/COMPLIANCE_MATRIX.md` (requirement → status), `docs/VERIFICATION_STATUS.md` (claimed vs re-run ledger).
**Reading rule:** the *Re-run* column says who last ran the suite other than its author. **[O]** = re-run by the orchestrator, **[E]** = re-run by the E2E stream on the canonical integration, **[R]** = re-run by the RELEASE stream, **[A]** = author-reported only (plausible and detailed, not independently confirmed). Counts overlap between suites (admin and analytics include platform tests; dashboard includes asset tests), so **no grand total is claimed**.

## 1. Environment
| Item | Value |
|---|---|
| Machine | Windows 11 Pro, 12 logical CPUs, ~24 GB RAM; project in a synced Google-Drive folder, all runtime state under `%LOCALAPPDATA%\discom-dev` |
| Python / key libs | 3.12.3 · pandas 2.3.3 · numpy 2.4.6 · scipy 1.18.1 · pandapower 3.5.6 · SQLAlchemy 2.1.8 · FastAPI 0.162.4 · scikit-learn 1.9.1 (pinned in `main/backend/requirements.txt`) |
| Node | 24.19 (builds with Vite 6.4, TypeScript 5.6) |
| Database | embedded **PostgreSQL 16.2** (pgserver binaries) on :55432 — plain PostgreSQL: **no PostGIS, no TimescaleDB** |
| MQTT | pure-Python **amqtt** dev broker on :1883 (not Mosquitto) |
| Not available | **Docker** (no image was ever built or run), nginx, Mosquitto, a real LLM, a real DISCOM system |
| Shared resources | one simulator (:8001) used live by the e2e and several suites; suites that start scenarios restore state afterwards |
| Canonical stack for e2e | `scripts/run_local_stack.py` — simulator :8001, main API :8000 (DB `discom_main`, bootstrapped from scratch by INTEG), UIs :3000/:3001 as production builds served by `vite preview` |

## 2. Backend / system suites
| Suite | Result (latest known) | How to run (from `main/backend` unless stated; one pytest process **per directory** — each sets its own test DB) | Re-run |
|---|---|---|---|
| End-to-end D1–D7 + A1–A20 + cold start (`tests/e2e`) | **58 passed** (197 s on 2026-12-13; was 57 / 246 s; **182 s** on the orchestrator's re-run) | `scripts\run_local_stack.py up --wait`, then `cd tests\e2e && python -m pytest . -q` (venv-e2e) | **[O]** + author |
| Simulator (`simulator/backend/tests`) | **121 passed, 1 FAILED** (3 min 39 s) | `cd simulator\backend && python -m pytest tests -q` (DB `discom_sim_test`) | **[E]** — see §5 failure F1 |
| Integration hub (`tests/integration`) | 97 passed (+1 regression test added by E2E; its first draft failed and was rewritten) | `pytest tests/integration -q` (needs the live simulator on :8001 + MQTT) | **[E]** |
| Alerts & outages (`tests/alerts`) | 62 passed (3 min 39 s) | `TEST_DB_NAME=discom_main_test_alerts pytest tests/alerts -q` | **[E]** |
| AI agents (`tests/agents`) | 51 passed (3 min 12 s) incl. 13 governance tests | `pytest tests/agents -q` | **[E]** |
| Copilot (`tests/copilot`) | 66 passed (5 min 23 s) | `pytest tests/copilot -q -p no:cacheprovider` | **[E]** |
| AI core — NLQ / RAG / LLM layer (`tests/ai`) | 157 passed (21 s) = 148 + 9 explicit-date tests | `pytest tests/ai -q` | **[E]** |
| GIS (`tests/gis`) | 36 passed (3 consecutive runs after a teardown-deadlock fix) = 31 + 5 de-energised tests | `pytest tests/gis -q` | **[E]** |
| What-if catalog regression (`tests/loadflow/test_whatif_catalog_robust.py`) | 3 passed | `pytest tests/loadflow/test_whatif_catalog_robust.py -q` | **[E]** |
| Alembic baseline (`tests/test_alembic_baseline.py`) | 1 passed (17 s): migrated schema = models (`alembic check` clean), audit trigger, downgrade→0 tables | `pytest tests/test_alembic_baseline.py -q` | **[R]**, **[E]** |
| Engines — load flow, faults, what-if, forecast, anomaly, health, losses, SLD, reports (`tests/engines`) | **157 passed** (ENGINES-A 76 + ENGINES-B 81) on the pinned pandas 2.3.3 | `pytest tests/engines -q` | **[O]**, **[R]** (fresh venv from the merged `requirements.txt`) |
| Platform core — auth, RBAC, audit, assets, telemetry, WS (`pytest tests --ignore=tests/engines` at the time) | 104 passed | see `status/MAIN-PLAT.md` | [A] (login/RBAC spot-checked live by the orchestrator, not the suite) |
| Reports (`tests/reports`) | 71 passed | `pytest tests/reports -q` | [A] |
| Dashboard + assets (`tests/dashboard`, `tests/test_assets.py`) | 50 passed (≈7 min; 35 dashboard + 15 asset) | `pytest tests/dashboard tests/test_assets.py -q` | [A] |
| Analytics (`tests/analytics` + `tests/test_settings.py`) | 53 passed (39 analytics + 14 settings) | `pytest tests/analytics tests/test_settings.py -q` | [A] |
| SLD (`tests/sld`) | 28 passed | `pytest tests/sld -q` (needs `INTEG_*=false ALERTS_WORKERS=false`, set by its conftest) | [A] |
| Load flow / what-if / RMS (`tests/loadflow`) | 27 passed (24 hermetic + 3 on the live simulator) | `pytest tests/loadflow -q` (own directory only) | [A] (the 3 catalog tests above are **[E]**) |
| Admin (`tests/admin` + audit/settings/auth) | 61 passed (8 new + regression files) | `TEST_DB_NAME=discom_main_admin_test pytest tests/admin -q` | [A] |
| Contract smoke vs real simulator (`simulator/frontend/tools/contract-smoke.mjs`) | 24/24 | `node tools/contract-smoke.mjs` | [A] |
| Cold-start sweep: every parameter-less GET on a brand-new empty DB | 121 endpoints, **none returns 5xx** (15 clean 422 "no data / missing selector") | `tests/e2e/test_empty_db_sweep.py`, `tests/e2e/sweep_get.py` | **[E]**; RELEASE's own boot on an Alembic-migrated empty schema gave 104×2xx, 15×4xx, 1×5xx *before* the what-if fix |

## 3. Frontend unit tests (Vitest, all author-reported [A])
Shell 135 (12 files) · simulator portal 28 · admin 61 · GIS/asset panel 27 · load flow/what-if/RMS 23 · SLD 23 · agents 24 · Copilot 21 · dashboard/assets 20 · reports 18 · NLQ/knowledge 17 · analytics 7 (≈ 400). **None** for the alerts, outages and integration UIs. Run with `npx vitest run <path>` in the frontend folder; `npm run build` / `tsc --noEmit` were reported clean per stream. **Never run `npm install`/`npm ci` in a linked frontend** (replaces the `node_modules` junction).

## 4. What the end-to-end suite proves (and how)
All against the live stack with the simulator as the *only* data source; `conftest.py` snapshots switch states/scenarios and restores them after each test (aborts if scenarios are active at start). Groups: **D1** live monitoring (7), **D2** transformer overload incl. approval and receiver-side checksum (8), **D3** feeder outage → restoration through a tie, 403 for an engineer without `ops:switch` (7), **D4** load flow incl. normal-vs-overloaded and exports (4), **D5** NLQ 3-step chain + security attacks + explicit-date regression (4), **D6** multi-agent executive summary with no execute-class step (4), **D7** bidirectional incl. retry and offline failure (3), **A1–A20** (19), cold start (1) = **57**. Independent cross-checks used: main P within 10 % of simulator P; load-flow power balance < 1e-4 MW; trafo loading = S/Sn within 3 %; feeder-head P within 8 % of the simulator's measured value; receiver checksum equals SHA-256 of the canonical stored body.
Measured by the E2E stream: clean bootstrap → API healthy 13 s, first assets 74.5 s, live telemetry for all 50 feeders 75 s; steady ingestion ≈123 msg/s with 0 failed/duplicate/gap and all 2 000 meters fresh (p95 age ≤50 s); 14-day backfill ≈25 min **(estimated, not clocked)**; resume skips all 17 chunks in 0.1 min.

## 5. Failures, skips, flakiness (all of them)
| # | Item | Status |
|---|---|---|
| F1 | **Simulator** `tests/test_energy_balance.py::test_dt_energy_balance_24h_and_feeder_balance`: DT-0081 stored loss 51.7 kWh vs iron+copper model 60.6 kWh (14.7 % off; tolerance 12 % + 1 kWh). Reproduces alone; 3 of the 4 tests in the file pass. | **OPEN — being fixed by SIM-BE** (tolerance looks marginal, physics not obviously broken; not widened by anyone else). SIM-BE had reported 118/118 earlier. |
| F2 | Integration: E2E's new regression test failed first run (shared `sim-scada-mqtt` connector key fed by other traffic) | fixed (unique keys); suite 97 + 1 passes |
| F3 | GIS: intermittent `DeadlockDetected` in teardown (other modules' background workers vs `TRUNCATE`) | fixed (workers off in `tests/gis/conftest.py`); 3 consecutive green runs |
| F4 | E2E: one intermittent failure across two full runs (55/56 then 57/57) | test race, fixed; final 57/57, orchestrator re-run 57/57 |
| F5 | Running several test directories in **one** pytest process → 30 spurious failures (mixed DB configuration) | by design: run per directory; each passes alone |
| F6 | Integration backfill test **skips with a reason** only if the simulator's history window is momentarily empty (seen once while it was being extended) | accepted |
| F7 | Any test that boots the full app must set `INTEG_AUTOSTART/AUTOSYNC/BACKFILL=false ALERTS_WORKERS=false` (their conftests do), otherwise live data floods the test DB | documented |
| F8 | First analytics/overload/anomaly calls took 93–120+ s right after a restart *under heavy machine load* (sweep timed out once); <0.2 s warm on an idle machine | risk noted, not fixed |
No other skips or xfails were reported by any stream.

## 6. Bugs that testing found (highlights, all fixed with regression tests)
Feeder outage not shown on the map/SLD (dead feeders reported V≈0 without `supply_ok`; fixed in `gis/status.py`, `assets/geo.py`) · `GET /whatif/catalog` 500 on empty DB · SCADA MQTT connector showed *connected* with `records_in=0` · NLQ answered "3 March 1999" as "today so far" · bulk telemetry insert exceeded psycopg's 65 535-parameter limit (crashed bulk history loads) · sequence tracker invented ~37 000 gaps after a retained message · simulator: tie of 37.7 km, ~0.59 pu after restoration, meters counting energy without supply, WebSocket never pushing event/alarm frames, history generation starving the API, meter register jumps at the history→live boundary · nginx 404 on SPA deep links (static review) · Mosquitto password-file ownership (static review) · restoration planned on zero loads, stale tie hiding stranded DTs (agents) · alert popup crashed the signed-out app.

## 7. Not tested / limits of the evidence (be explicit when presenting)
* **Docker:** `docker compose up -d --build` has **never been run**; images, nginx syntax, Mosquitto (incl. username/password) and the `timescale/timescaledb-ha` entrypoint are unverified. A20 is evidenced only by the compose file's static check and the equivalent native stack.
* **PostGIS / TimescaleDB** branches (migration and bootstrap) never executed.
* **LLM:** only deterministic mode and a scripted stub OpenAI-compatible server were tested; real-model quality unmeasured.
* **Visual verification:** the in-app browser pane could not produce screenshots for most streams; UI checks were page text/DOM, canvas-pixel sampling and API traces. **Nobody has visually inspected the GIS map, SLD canvas or charts**; the feeder polyline colour during an outage was not re-checked after the GIS fix.
* No automated tests for the WebSocket telemetry *transport* of the SCADA connector, alerts/outages/integration UI, multi-worker deployment, large-registry export (>50 000 rows capped), TLS, or security penetration/vulnerability scanning.
* Alembic was verified on an empty database and by drift check; the canonical stack was bootstrapped with `AUTO_CREATE_SCHEMA=true`, so **`alembic upgrade head` on the full backfill path was not exercised**.
* Performance: only the figures quoted by the streams (load flow of 490 buses 0.6 s warm; SLD of one substation 2.6 s, whole network ≈8 s vs the 4 s target; dashboard summary 15–30 ms warm; ingestion 284–529 msg/s on a loaded machine); no soak or load testing of the stack.
* Forecast validity: with 14 days of data the forecast engine runs `validated: true` on the canonical stack; accuracy figures come from synthetic tests (e.g. MAPE 3.55 % on a synthetic feeder), not from independent data.
