# E2E stream — canonical stack + demos D1–D7 + acceptance A1–A20

Date: 2026-11-12. Everything below was **run** (commands and results given); anything not run is listed under "Not verified".

## 1. How to run

```
# once per machine: devstack (Postgres :55432 + MQTT :1883) and venvs live under %LOCALAPPDATA%\discom-dev (outside the Drive folder)
%LOCALAPPDATA%\discom-dev\venv-devstack\Scripts\python.exe scripts\devstack.py up
%LOCALAPPDATA%\discom-dev\venv-devstack\Scripts\python.exe scripts\run_local_stack.py up --reset-main --wait   # clean bootstrap (drops discom_main)
%LOCALAPPDATA%\discom-dev\venv-devstack\Scripts\python.exe scripts\run_local_stack.py up --no-build           # warm (re)start, keeps data
%LOCALAPPDATA%\discom-dev\venv-devstack\Scripts\python.exe scripts\run_local_stack.py status | logs main | down

# tests (fresh venv built from main/backend/requirements-all.txt; websocket-client, requests, pytest-timeout added)
cd tests\e2e && %LOCALAPPDATA%\discom-dev\venv-e2e\Scripts\python.exe -m pytest . -q
%LOCALAPPDATA%\discom-dev\venv-e2e\Scripts\python.exe tests\e2e\sweep_get.py http://127.0.0.1:8000   # every parameter-less GET; exit 1 on any 5xx
```
Stack: simulator :8001 · main API :8000 · main UI :3000 and simulator UI :3001 (production builds in `%LOCALAPPDATA%\discom-dev\dist\{main,sim}` served by `vite preview`, proxying `/api` `/ws` `/health`). Logs: `%LOCALAPPDATA%\discom-dev\logs`.
`conftest.py` snapshots the simulator's switch states and active scenarios at the start, restores them after every test that touches the shared simulator (`restore` fixture) and at session end; the run aborts if scenarios are active at the start.

## 2. Fresh-install proof and time-to-ready (measured)

* `venv-e2e` created fresh from `requirements-all.txt` + test deps: installed cleanly, `pip check` → "No broken requirements"; pandas 2.3.3 + pandapower 3.5.6 import together.
* Clean bootstrap (`--reset-main`: stale :8000 process killed, DB `discom_main` dropped and recreated, start with `AUTO_CREATE_SCHEMA=true`):

| Milestone (from main start) | Seconds |
|---|---|
| main API healthy (schema create + seed users/roles/settings) | 13 |
| first assets synced from the simulator (GIS/AMI/Billing/AssetMgmt/OMS/ERP master sync) | 74.5 |
| live telemetry for all 50 feeders flowing | 75 |
| 14-day backfill (17 day-chunks, 469 873 rows) | ≈ 25 min — **estimated** from the measured chunk rate (4 of 17 chunks in ~6 min); the original run's wall clock was not captured because my restart interrupted the waiting script. A later restart skipped all 17 chunks in 0.1 min (resume works). |
| UI production builds (main / simulator) | 34 s / 25 s |
| warm restart of the main API (data kept) | 6.5 s to healthy |

* Steady-state ingestion on the idle stack: ≈ **123 msg/s**, queue depth 34, 0 failed / 0 duplicates / 0 gaps. All **2 000 meters fresh** (age tracks the 60 s publish cycle: p50 28 s, p95 ≤ 50 s, 0 stale at `telemetry.stale_after_s=120`). The earlier "~600 of 2 000 meters stale" was **not reproducible** on an idle stack; it was contention from many parallel streams/test runs.
* Registry after sync: 632 network assets + 2 000 meters = 2 632 rows, 2 000 consumers; 25 tie switches identical to the simulator's current 25 (SW-TIE-001…008, 026…042 era) — INTEG's reconciliation holds, no removed tie remains. Forecast engine now runs `validated: true` (14 days available) instead of the limited-history fallback.

## 3. Results — automated e2e suite (`tests/e2e`, 57 tests; final run: **57 passed in 246 s**)

| Item | Tests | What is asserted (all against the live stack, simulator as the only data source) |
|---|---|---|
| **D1** live monitoring | 7 | simulator running + publishing over MQTT (≥40 feeder msgs / 8 s, unique `seq`, contract envelope); main DB receives rows (50/50 feeders fresh < 120 s, new seq arriving, main P within 10 % of simulator P); dashboard totals vs simulator demand (±15 %); RMS V/I/f/P/Q/S/PF/energy/loading present; GIS 15 layers, 50 feeders / 200 DTs with coordinates around Ahmedabad; SLD live overlay with values; WebSocket ≥20 feeder frames in 10 s |
| **D2** transformer overload | 8 | scenario on DT-0042 → simulator loading >100 % → main telemetry → **overload alert** (critical/high) → GIS colour `#d64545` → SLD overlay critical → **load flow flags it** (trafo loading >100 %, power balance closes <1e-4 MW) → agent investigation (≥8 steps, no execute-class step, proposal pending) → operator approval → executed → main log `acked` + `checksum_match` → **simulator receiver detail holds the body with `approved_by="operator"` and the `APR-…` ref; receiver checksum == SHA-256 of the canonical stored body** |
| **D3** feeder outage | 7 | outage detected; affected assets; **40 consumers / 4 DTs** (10 per DT); GIS marks the DTs de-energised; SLD overlay shows them de-energised; Scenario-4 plan uses a tie switch (all tie paths ≤5 km); **engineer without `ops:switch` gets 403 on approve**; operator approval executes on the simulator (every real switching preceded by a dry-run, all carry the approval ref and `requested_by=operator`, none rejected, a tie is closed); all four DTs energised again (V>0.8 pu) and the outage disappears from main |
| **D4** load flow | 4 | substation (SS03, 49 buses) / feeder / whole network (≥400 buses, converged, no de-energised bus, < 30 s); ΣGen−ΣLoad−Losses = 0 (P and Q); per-trafo loading = S/Sn within 3 %; feeder-head P within 8 % of the simulator's measured value; time series (6 hourly steps, all converged, balance at every step, daily shape visible); **normal vs overloaded** studies + compare; CSV / XLSX / PDF exports parsed back and contain the asset |
| **D5** NLQ | 4 | 3-step chain (top-10 overloaded feeders + bar chart → "Filter only Zone 1." → "Compare their loading with yesterday.") with context kept; rows cross-checked against independent telemetry (≥8/10 same feeders, values within 5 %), Zone-1 membership from the registry, `now − yesterday = change`; 7 BRIEF example questions answered; DROP/DELETE/multi-statement/UPDATE/`pg_sleep`/`users` attempts all blocked + audited, data untouched; explicit date "3 March 1999" answers `empty` and states the real data range (regression) |
| **D6** multi-agent | 4 | with a live critical overload: ≥4 specialised agents collaborate (alerts + load-flow tools), delegation graph present, **only proposals, no execute-class step, simulator switching log unchanged**, executive PDF report names the asset and recommendations; pending proposals rejected in cleanup |
| **D7** bidirectional | 3 | approved recommendation reaches **≥2 external systems**, one stored message per system at the simulator, checksums == SHA-256 of canonical body, `approved_by`/`approval_ref` present, main log verified; **retry through receiver `reject_next_n=2` ends `acked` with ≥2 attempts**; **offline receiver ⇒ `failed`, nothing stored**, then retry succeeds and is stored exactly once (idempotent); operator is refused `integration:publish` (RBAC) |
| **A1–A20** | 19 | hierarchy/connectivity counts equal the simulator's; 15 GIS layers + bbox; asset CRUD + history + audit + RBAC; SLD generate→edit→version→compare→submit (+approve when topology changes, auto-publish when none); load flow real; RMS; ≥3 connectors connected with records in; outbound to SCADA+OMS stored; 10 agents; Copilot answers, follows up and refuses to invent an unknown asset; Text-to-SQL table/bar/pie/line; 7-day history; alert ack→assign→comment→resolve; **simulator and platform DBs share no tables, platform code never references the simulator DB**; `low_voltage` on SS04 sags feeder voltage ≥0.05 pu, raises an under-voltage alert, restores; WebSocket + MQTT live; 401/403/audit; 3 reports × PDF/XLSX/CSV parsed back; stack status + compose structure |
| Cold start | 1 | brand-new empty DB, no sync: every one of the 121 parameter-less GETs answers < 500 (15 clean 422 "no data/missing selector") |

**A20 caveat:** `docker compose up` itself cannot run on this machine (no Docker). The compose file is parsed and its services/paths checked; the equivalent local stack (`run_local_stack.py`) is what was actually run.

## 4. Bugs found by this stream and fixed (each with a regression test)

| # | Defect | Fix | Regression test |
|---|---|---|---|
| 1 | `GET /whatif/catalog` → **HTTP 500** on an empty DB (and for any call without `scope_id`): `ValueError: unknown substation 'None'` (coordinator's item; the sweep found this one 500 of 121 on an empty DB and the same one on the populated stack) | `whatif/router.py`: `ValueError`→422 `whatif_error`; missing `scope_id` → 422 `scope_id_required` | `tests/loadflow/test_whatif_catalog_robust.py` (3) + `tests/e2e/test_empty_db_sweep.py` |
| 2 | **Feeder outage invisible on the map**: GIS outages layer empty and DTs/feeders not flagged de-energised during an active outage (the simulator reports dead feeders/DTs as V≈0 **without** a `supply_ok` flag — that field exists only on meters; GIS and the SLD overlay used the flag alone, while alerts and the dashboard use V<0.2 pu) | `assets/geo.py::status_class` and `gis/status.py::derive`: fresh V<0.2 pu on load-side assets (substation/PTR/feeder/DT/meter) ⇒ de-energised; a stale reading stays "no comms"; DER exempt | `tests/gis/test_dead_voltage_is_deenergised.py` (5) + e2e D3 |
| 3 | SCADA **MQTT connector shows `connected` with `records_in = 0`** while the live feed ingests ~120 msg/s (only the REST backfill row counted) | `ingestion/pipeline.py` counts MQTT messages per connector; the integration scheduler drains them into the connector row every 10 s (records_in, last_success, "live MQTT stream · N msg/s") | `tests/integration/test_pipeline.py::test_streaming_mqtt_messages_are_counted_per_connector_and_drained` + e2e A7 |
| 4 | NLQ answered an explicit date ("3 March 1999") as "today so far" | `ai/nlq/timeparse.py`: explicit dates (ISO, `3 March 1999`, `March 3rd, 1999`, day-first `03/03/1999`) → a date window; `ai/nlq/service.py`: an empty dated answer states the real data range | `tests/ai/test_explicit_dates.py` (9) + e2e D5 |
| 5 | Flaky `DeadlockDetected` in the GIS suite's `clean_network` teardown (other modules' background workers query the test DB while it is TRUNCATEd) | `tests/gis/conftest.py` switches off the analytics/dashboard/reports/INTEG workers | GIS suite 36 passed ×3 consecutive runs |
| 6 | `run_local_stack.py --wait` expected 4 500 registry rows and never saw the backfill finish (default network is 2 632 rows) | readiness now keyed on 2 600 assets + the real `/integration/backfill` state | — |

Test-only corrections made on the way (not product bugs): the dev MQTT broker (amqtt) replays its whole retained store to every subscriber regardless of the topic filter (tests filter by topic; Mosquitto does not do this); receiver *list* view intentionally omits body fields — `approved_by`/`approval_ref` live in the detail record (this answers Copilot's "null" observation: **not a defect**); the overload workflow's proposal type is `capacity_upgrade` (not `publish`); the operator role legitimately lacks `integration:publish`; D6/D7 now wait for the *real* overload (a lingering alert from an earlier scenario had satisfied the old wait) and use a 150 % target for margin (an intermittent "no proposal" at ~109 % was the correct "not overloaded" outcome).

## 5. Suite re-runs on the canonical integration (fresh `venv-e2e`, simulator :8001 live, each suite in its own process/DB)

| Suite | Result | Notes |
|---|---|---|
| simulator backend (`simulator/backend`, venv-sim-be) | **121 passed, 1 FAILED** (3 min 39 s) | `tests/test_energy_balance.py::test_dt_energy_balance_24h_and_feeder_balance`: DT-0081 stored loss 51.7 kWh vs iron+copper model 60.6 kWh = 14.7 % off, tolerance 12 % + 1 kWh. Reproduces alone (3 of 4 tests in the file pass). The test regenerates its own 3-day history in the test DB, so it is not caused by my live scenarios; the tolerance looks marginal rather than the physics being broken — **left open for SIM-BE** (I did not widen a tolerance that is theirs to justify). SIM-BE had reported 118 passing before adding these 4 tests; its own last full run also had 2 test-only failures. |
| main: integration | 97 passed, **1 failed → fixed** | the failure was my new regression test (shared `sim-scada-mqtt` key fed by other tests/live traffic); rewritten with unique connector keys; pipeline + live-ingest files together: 18 passed |
| main: alerts | 62 passed (3 min 39 s) | |
| main: agents | 51 passed (3 min 12 s) | incl. 13 governance tests |
| main: copilot | 66 passed (5 min 23 s) | |
| main: ai (NLQ/RAG) | 157 passed (21 s) | 148 earlier + 9 new explicit-date tests |
| main: gis | 36 passed (×3 consecutive runs after the deadlock fix) | |
| main: whatif catalog regression | 3 passed | |
| main: Alembic baseline drift (RELEASE) | 1 passed | |
| engines | 157 passed on pinned pandas 2.3.3 (orchestrator run, earlier) | not re-run here |

Run-hygiene note: each test directory sets its own test database in its conftest — **run suites per directory** (running `tests/gis` + `tests/test_alembic_baseline.py` + `tests/loadflow/…` in ONE pytest process gave 30 spurious failures from mixed DB configuration; separately all pass).

### Files changed by this stream
New: `scripts/run_local_stack.py`, `tests/e2e/**` (conftest, helpers, sweep_get, 9 test files, pytest.ini), `docs/status/E2E.md`, `main/backend/tests/loadflow/test_whatif_catalog_robust.py`, `main/backend/tests/gis/test_dead_voltage_is_deenergised.py`, `main/backend/tests/ai/test_explicit_dates.py`.
Modified (minimal, each with a regression test): `main/backend/app/modules/whatif/router.py`, `…/assets/geo.py`, `…/gis/status.py`, `…/ingestion/pipeline.py`, `…/integration/runtime.py`, `…/ai/nlq/timeparse.py`, `…/ai/nlq/service.py`, `main/backend/tests/gis/conftest.py` (worker flags), `main/backend/tests/integration/test_pipeline.py` (+1 test).

## 6. Not verified / open
* **Docker / Mosquitto / PostGIS / TimescaleDB**: not run (none available here). Local MQTT is the pure-Python `amqtt` dev broker (replays retained messages to all subscribers; crashed once under load).
* **Alembic on the real bootstrap path**: the canonical stack was bootstrapped with `AUTO_CREATE_SCHEMA=true` (RELEASE's `alembic upgrade head` baseline was NOT exercised on the full backfill path — only by RELEASE's own drift test). Recommended once before delivery.
* **No browser / visual check** was done by this stream (API level only). The GIS map colours, SLD rendering, charts and screenshots remain for a visual QA pass; the feeder polyline colour during an outage (earlier observed green while `status_class` was critical) was not re-checked after fix #2.
* **Cold analytics window**: `/analytics/overloads` and `/analytics/anomalies` took 93–120+ s on the first call after a restart while the e2e suite was loading the machine (HTTP read timeout in the sweep). On an idle machine after the ~30 s warm-up every analytics/dashboard call answers in <0.2 s (measured). Risk: a user hitting those pages in the first minutes after boot under load.
* The 14-day backfill duration is estimated, not clocked (see §2).
* LLM provider path not exercised here (deterministic mode only).
* Heavy parallel use of the shared simulator by other streams during this run was avoided; two runs of the full suite (55/56 then 57/57) show one intermittent failure that was a test race, fixed as described.
