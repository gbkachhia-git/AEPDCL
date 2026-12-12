# DASH — status (M1 Executive Dashboard · M3 Asset Management UI)

Owner scope: backend `main/backend/app/modules/dashboard/**` + `tests/dashboard/**`; frontend `main/frontend/src/modules/dashboard/**` (route `/`) and `src/modules/assets/**` (route `/assets`; `/assets/:id` belongs to GIS).

## 1. How to run
```powershell
$dev = "$env:LOCALAPPDATA\discom-dev"                       # devstack Postgres :55432 + MQTT already up (devstack.py up)
# own DB + backend (never :8000)
$env:DATABASE_URL='postgresql+psycopg://postgres@127.0.0.1:55432/discom_main_dash'; $env:INTEG_AUTOSTART='false'
cd main\backend ; & "$dev\venv-main-dash\Scripts\python.exe" -m uvicorn app.main:app --port 8080
# dev data = the REAL simulator network (10 substations … 7 days history). Test/dev tool, not product code:
& "$dev\venv-main-dash\Scripts\python.exe" tests\dash\dev_seed.py load     # master data + consumers + maintenance + history (≈13 min)
& "$dev\venv-main-dash\Scripts\python.exe" tests\dash\dev_seed.py follow   # keeps telemetry_latest fresh (stand-in for the ingestion pipeline)
# UI
cd main\frontend ; $env:VITE_PROXY_TARGET='http://127.0.0.1:8080' ; npx vite --port 3080
# tests (own test DB name is REQUIRED because the shared conftest reads it at import time)
$env:TEST_DB_NAME='discom_main_test_dash'; $env:INTEG_AUTOSTART='false'; $env:ALERTS_WORKERS='false'; $env:DASHBOARD_INSIGHTS_BG='false'
& "$dev\venv-main-dash\Scripts\python.exe" -m pytest tests/dashboard -q          # ≈7 min (fixture rebuilds the network per test)
npx vitest run src/modules/dashboard src/modules/assets
```
Login: seeded users (`Demo@12345`). Default dashboard view by role: operator → operational; engineer/gis/asset/analyst → engineering; viewer/admins → executive.

## 2. Built (RTM mapping)
| RTM | Capability | Where |
|---|---|---|
| M1 / X1.4 | Executive dashboard: 3 role-based views (Executive / Operational / Engineering, switchable, choice remembered), infrastructure strip, **26 KPI cards** (infrastructure 7, live electrical 10, operational 9), every card a drill-down, time filter 15 m–30 d + custom, charts (demand+generation, energy by source, loading + voltage distributions, alarms over time), top-N lists, AI-insights panel, snapshot export PDF/XLSX/CSV, stale/partial-coverage banners | `modules/dashboard/*`, FE `modules/dashboard/*` |
| M1 AI insights | predicted overloads (forecast), abnormal consumption (anomaly), equipment failure risk (health), voltage-violation prediction (regression, R²), loss hotspots (energy balance), rule-based corrective actions — each labelled `data_class`, `method`, `evidence`, confidence **only** where statistically justified; producers isolated; background compute + cache | `insights.py` |
| M3 / X1.1 | Asset registry with **live state** (loading/voltage classes, comms, health), filters incl. drill-down filters (`loading_gt/lt`, `voltage_lt/gt`, `de_energised`, `comm`, `health`), server paging/sorting, CSV export; hierarchy tree (lazy, rolled-up counts); consumers; maintenance (CRUD, overdue); asset drawer: details, **connectivity management** (rule check → connect, disconnect, switch open/close with audit note, outage impact), history, maintenance; create/edit with type-specific fields + validation; delete with type-the-id confirm and dependency/force handling | `assets_view.py`, FE `modules/assets/*` |

Methods are documented in `service.py`'s docstring, returned in the payload (`definitions`) and shown in the UI (hover on the cards). Key choices: demand = Σ substation net import; generation = DER + BESS discharge; **energy = per-interval validated register increment, else integrated power (VEE-style), with the % estimated disclosed**; **losses = (import + DER + BESS discharge) − (meters + BESS charge) on a common window, withheld when meter data does not cover the range**; peak on ≤15-min demand intervals (independent of chart zoom); overloaded > `threshold.loading.high_max`; stale assets excluded from live statistics and counted as communication failures.

## 3. Verified (evidence)
**Backend — `pytest tests/dashboard`: 35 tests, all independent-oracle (numpy/pandas arrays in the fixture, never the service's SQL).** **Final run (after all code changes): `pytest tests/dashboard tests/test_assets.py` → 50 passed in 7 min** (35 dashboard + 15 core asset tests, which cover my maintenance-filter change); after registering the 9 `dashboard.*` settings: `tests/test_settings.py` + dashboard threshold/role tests → 23 passed. Covered: every infrastructure/live/range/operational KPI recomputed (energy, peak, load factor, losses incl. **register-jump rejection**, **common-window truncation**, **withheld when coverage mismatched**, partial-range disclosure); operational counts + sorted lists + stale/comm/never-reported; **drill-down count == card count for every `/assets` drill-down**; thresholds read from `/settings` (changing `high_loaded_max` changes the count); alert/outage module integration + org scope; scope filtering of every figure; role default views (8 roles); 401/422; chart data (bucket means, distributions, alarms); exports parsed back (PDF text incl. the exact live figure, XLSX sheets, CSV) + audit rows; asset view filters vs pandas, sorting, live classes, CSV == listing, scope; insights: regression-forecast path (probability, metrics, history ≥ 14 d), labelled seasonal projection on short history, voltage prediction (R², margin), health producer assesses all 9 transformers and persists scores, loss hotspots follow the HV chain (20 % feeder flagged, others info-only, no DT-level noise), **a failing producer does not break the others**, background compute + scope on the API.
**Frontend:** `tsc --noEmit` clean for my paths; Vitest 20/20 (`helpers.test.ts` 13, `assetFields.test.ts` 7).
**Real network, browser (built-in pane, own tab), real simulator data (10 SS/50 feeders/200 DTs/2 000 meters, 7 d history):**
* Executive/Operational views render live figures; demand curve peaks ~86 MW at ≈19:30 IST; **network losses 3.0 % (24 h)**, energy 1 650 MWh.
* **Live scenario:** started `transformer_overload` on DT-0010 in the simulator → within seconds **Overloaded transformers = 1** (red), "above 90 % = 1"; clicking the card opened `/assets?type=…&loading_gt=100` with the active-filter chip and listed exactly **DT-0010**. Scenario stopped afterwards (simulator verified clean: 0 active scenarios).
* As `assetmgr`: empty-form validation errors; created `TEST-DT-9001` → drawer opened; rule check "All connectivity rules pass" → connected to FDR-SS01-01 (upstream list updated) → disconnected via confirm dialog → deleted via type-the-id confirm; asset history shows `create, connect, disconnect`; audit log `asset.create`, `asset.delete` by `assetmgr`; asset 404 afterwards.
* Hierarchy tab: rolled-up counts (10/50/30/200/2 000/12/2 000) and lazy expansion; phone-width (321 px) layout usable (drawer full-width, tables scroll inside).
* API latency on the full network (this machine, Postgres embedded): summary 24 h **first 0.9 s, warm 27 ms (p95 0.18 s)**, 7 d warm 15 ms, timeseries warm 116 ms, assets view 53 ms, insights (cached) 14 ms. Insight computation ≈ 16–21 s in the background (anomaly engine dominates).
### 3a. Final results
* Backend: 50 passed (above). Frontend: `tsc --noEmit` 0 errors in dashboard/assets; Vitest 20/20.
* Browser-verified: Executive, Operational and Engineering views; card→drill-down (live scenario); /assets registry filters, create/validate/connect/disconnect/delete, history, hierarchy lazy expansion, Maintenance tab (21 pending, new multi-status filter), phone-width layout.
* **Not browser-verified:** the Export-snapshot button download (the three formats are verified through the API, parsed back in tests); maintenance create/edit/delete dialogs (only API/unit level); asset *edit* dialog and switch open/close buttons; viewer/operator/engineer logins for the asset pages (RBAC verified by API tests, UI checked only as `viewer` and `assetmgr`).

## 4. Changes made outside my own files (all additive, please keep)
1. `app/modules/telemetry/repository.py` — `_INSERT_CHUNK` 2000 → **1000**: 2000 rows × ~42 bound parameters exceeded psycopg3's 65 535-parameter limit and **crashed every bulk history load** (INTEG's backfill hit it too). One-line fix.
2. `app/modules/assets/service.py::maintenance_list` — `status` accepts a comma-separated list; pending-only lists sort by due date (needed by the "Pending maintenance" drill-down).
3. `app/core/settings_service.py::default_settings` — 9 `dashboard.*` tunables registered (cache TTLs, insight horizon/top-N/lookback/margin/assumed age) so they are editable in `/admin/config` (seeded on next start; code defaults identical).
Everything else is inside `modules/dashboard`, `tests/dashboard`, `tests/dash/dev_seed.py`, FE `modules/dashboard|assets`.

## 5. Findings for other streams (important)
* **SIM-BE:** meter `energy_kwh` is **not continuous between the generated history and the live register** (≈ +15.6 MWh per meter jump at the boundary; HT assets show the same at 2 % of intervals). Raw register deltas therefore give a 6× loss figure; the dashboard now detects and replaces implausible intervals, but the simulator should continue the register from the history baseline. Also: meter history exists for only ~24 h.
* **Forecasting needs history:** `forecast_load` needs ≈ 10–14 days (5 days of pure training after calibration/test blocks); the seeded 7 days cannot train it, so the dashboard shows a clearly-labelled seasonal projection (no probability). **Recommend INTEG backfill / SIM history default of 30 days** — the regression path is implemented and tested.
* **INTEG:** `INTEG_AUTOSTART` default `true` means any backend started on a dev DB begins syncing/ingesting immediately (it populated my DB with 4 632 assets within seconds — good, but surprising); the dashboard's loss/energy figures assume meters are stored at ≤ 15-min resolution (ingest default 900 s).
* **ALERTS:** the dashboard reads `alerts` (`state`, `condition_active`, `severity`, `org_unit_id`) and `outages` (`state`, `root_asset_*`, `customers_affected`, `org_unit_id`) directly with column introspection; keep those column names or tell me.
* **GIS:** drill-downs and `AssetLink` target `/assets/:assetId` (your route); `/assets?asset=<id>` opens my drawer.
* **Routes referenced by drill-down fallbacks that may not exist yet:** `/energy`, `/losses`, `/whatif`, `/loadflow`, `/copilot`. Cards/buttons only become links when the route is registered (`isRegistered`), otherwise they stay plain — never a dead link.

## 6. Known gaps (blunt)
* Dashboard and lists refresh by polling (`dashboard.refresh_s`, default 5 s; lists 15 s), not by WebSocket frames.
* Health scores shown in the asset list are those written by the insight run (and by ALERTS' health evaluator if it writes them); until a run completes assets show "—".
* AI items are computed on simulator data with uncalibrated heuristics (health weights) — labelled as such; the anomaly engine takes ≈ 8 s per run on 60 series.
* Energy/peak/losses for ranges longer than the stored history are shown for the available data with `coverage_pct` (never extrapolated); losses are withheld if meter data covers less time than substation data.
* `loading_gt` etc. filters treat de-energised/stale assets as "not loaded" by design.
* Not tested: multi-worker deployment of the in-process caches; PostGIS/Timescale; Docker image; export of very large registries (> 50 000 rows is capped).
* The create/edit dialog sends `attrs` merged with existing attrs because the core API replaces `attrs`; there is no optimistic-concurrency check on edits (last write wins; history/audit records both).
