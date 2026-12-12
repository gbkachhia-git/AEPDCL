# ANALYTICS — status (M13 losses `/losses`, M14 source-wise energy `/energy`, M17 forecast / anomaly / health `/forecast`)

Owner scope: `main/backend/app/modules/analytics/**`, `main/backend/tests/analytics/**`, `main/frontend/src/modules/{losses,energy,forecast}/**`.
One additive edit outside that scope: `app/core/settings_service.py` (new settings, §4). No npm dependency added; no backend module touched.

## 1. How to run
```powershell
$dev="$env:LOCALAPPDATA\discom-dev"; $env:DATABASE_URL='postgresql+psycopg://postgres@127.0.0.1:55432/discom_main_ana'
$env:INTEG_AUTOSTART='false'; $env:ANALYTICS_AUTOSTART='false'      # no simulator ingestion, no scheduler thread
cd main\backend; & "$dev\venv-main-ana\Scripts\python.exe" -m uvicorn app.main:app --port 8100
cd main\frontend; $env:VITE_PROXY_TARGET='http://127.0.0.1:8100'; node node_modules/vite/bin/vite.js --port 3100     # http://localhost:3100/losses  (discomadmin / Demo@12345)
$env:TEST_DB_NAME='discom_main_test_ana'; & "$dev\venv-main-ana\Scripts\python.exe" -m pytest tests/analytics -q
```
`discom_main_ana` = `pg_dump` clone of INTEG's populated DB (2 632 assets, ~200 k telemetry rows over 3 days, 2 000 billing rows). Production wiring: the router/hooks are auto-discovered; `ANALYTICS_AUTOSTART` (default true) controls the scheduler.

## 2. Method — what every number is
* **Energy** = cumulative `energy_kwh` register **interpolated to whole-hour boundaries inside SQL** (`windows.py`). The platform's hourly rollup deltas were deliberately NOT used: HT is stored at 15 min and meters hourly, so rollup deltas cover intervals shifted by up to 15 min and any cross-level balance built on them is noisy by several percent.
* **Tree** network > substation > feeder > DT > meters, evaluated with ENGINES-B `losses.analyze_energy_balance` (engine enforces total = technical + commercial). Zone/circle/division reports aggregate substations.
* **Technical estimate**: PTR/DT iron + copper from **nameplate** `pfe_kw`/`pcu_kw` and hourly mean S²; feeder I²R **section by section** (flow = Σ downstream DT P,Q per hour; R = r/km × length from `asset_connections`; section voltage = mean of measured end voltages). LT conductor losses are not modelled.
* **Billed** = AMI window energy × (billed/metered) ratio of the consumer's billing month — a **pro-rated assumption** (billing is monthly). **Commercial** = (input − billed) − technical, a **residual** (absorbs all estimation/metering error). **AT&C** assumes 100 % collection (no collection data).
* Incomplete branches degrade to leaves (flagged). DTs whose meters registered more than the DT supplied have billed energy **capped at supply** and are flagged / excluded from the theft ranking.
* **Forecast**: validated engine only with ≥ 14 days of history; otherwise a labelled seasonal-profile projection (median hour-of-day profile × recent-level scale; interval and accuracy from leave-one-day-out residuals, benchmarked against a naive same-hour-yesterday forecast). **Anomalies**: ENGINES-B presets; drift/ROC events must also pass the materiality threshold; low-confidence label under 7 days. **Health**: ENGINES-B IEEE C57.91 index with ambient from solar telemetry, tap operations, outage count, criticality = 1 + consumers/200.

## 3. Built (RTM)
| RTM | Delivered |
|---|---|
| M13 (RFP network-analysis items 8–13) | `/losses`: KPIs; feeder/DT/substation ranking (server paging, sort, severity/zone/search filters, CSV+Excel export); region loss (zone/circle/division); engine hotspots with evidence + recommended checks; **Sankey energy balance** (flow-conservation checked); hourly/daily trend by stage; theft & metering screens (billing shortfall, DT unexplained/negative balance, low/outlier consumption, flat/dead meters, outage-excluded DTs); load factor & loss-load factor + load-duration curve; GeoJSON loss map; **estimator-vs-measured validation panel** |
| M14 | `/energy`: grid/solar/battery mix, renewable share, blended cost (assumed tariffs, configurable), timeline + IST hourly profile, 24 h/7 d/MTD/YTD table **with coverage**, DER performance + capacity factor + reverse flow, billing month by category, AC-load-flow source tracing (guarded, labelled calculated), exports |
| M17 / X1.4 | `/forecast`: forecast chart with interval band, metrics vs naive baseline, contributing factors; predicted overloads (+ closest-to-limit); anomaly scans (loading / voltage / consumption / feeder losses) with explanation drawer; transformer health ranking with per-component explanation, recommendations and **indicative** remaining life; data-coverage/status tab; scheduled refresh + persisted cache |
Endpoints → docs/05 §7 "ANALYTICS"; tables → docs/03 §4 "ANALYTICS".

## 4. Settings added (Admin → Config; additive in `settings_service.py`)
`threshold.loss.{dt,substation,network}_{warn,critical}_pct` (+ordering rules), `energy.tariff.{grid,solar,bess}_rs_per_kwh` (**ASSUMPTIONS**), `analytics.theft.{billing_ratio_min,low_utilisation_pct,dt_unexplained_pp,peer_z}`, `analytics.refresh_min`, `analytics.forecast.{history_days,limit_fraction,min_loading_pct}`.

## 5. Verified
**Automated — `pytest tests/analytics tests/test_settings.py` (real PostgreSQL 16, deterministic mini-network): final run 2026-11-12 = 53 passed, 0 failed (39 analytics: 12 losses, 8 energy, 8 forecast, 11 API; + 14 platform settings tests unaffected by the new settings), 168 s.** Bugs the tests caught and I fixed: window coverage was measured to the raw last sample (a fully covered 24 h window reported 98.6 %); an aggregate network node showed severity "normal" when billing was unknown. Expected values are computed by hand in the tests from the fixture constants, not from the code under test:
* register interpolation exact between samples; window is whole hours and clamped to the data (a 7-day request over ~28 h reports coverage < 25 %, never extends);
* full balance by hand: window energies, billed = Σ metered × ratio, DT iron/copper, section-wise line loss with measured voltages, PTR loss, total/technical/commercial/AT&C, engine identity, measured stage losses;
* vectorised line loss equals the ENGINES-B `line_loss_kwh` to 1e-12; Sankey conserves energy (5 scopes/depths); per-hour trend balances; load factor/LLF on constant load = 1;
* degradation: missing billing → billed/commercial/AT&C `None` and severity `unknown` (nothing invented); a meter counter reset → DT/billed unknown; supply interruption → 6 dead hours detected, billed capped at supply, DT listed under "interrupted" and not under theft;
* theft screens: shortfall consumer and low-utilisation meter flagged with exact unbilled kWh; hotspot ranking picks the feeder with the 30 % billing gap;
* energy mix: grid/solar/battery sums, shares = 100 %, cost with default and overridden tariffs, feeder/zone/substation scopes, unknown scope → 422, 7 d/MTD/YTD coverage honest, DER capacity factor, billing-month totals;
* forecast: limited-history fallback is labelled (`validated:false`, `confidence:low`, "Limited history" warning); hold-out MAPE < 4 % and ≥ 80 % interval coverage on seasonal data; < 48 h refused (422); ≥ 14 days uses the validated engine; overload screen flags a 112 %-peak DT (`high`, first-crossing time) and ignores a 55 % one; anomaly scan flags a 0.09 pu sag and not the stable feeder; health ranks a hot overloaded DT worse and discloses assumed age;
* API: 401 without token, read roles 200, refresh needs `admin:config`/`alerts:configure`; every endpoint returns strict JSON (NaN/Infinity rejected by the test parser); pagination/sort/filter/search; CSV and XLSX exports parsed back and equal to the API; exports audited; org-scope restricts the network index; results cached + persisted; new settings present and ordering rule enforced.
**Frontend:** `tsc --noEmit` 0 errors (whole project); Vitest 7 tests for the pure helpers (formatters, status mapping, Sankey/interval builders).
**Manual, real data (browser pane, DOM + canvas pixel checks; screenshots are not possible in this pane because it is not composited):** signed in as `discomadmin`; `/losses` all 6 tabs (KPIs, Sankey + trend canvases painted, ranking → node drawer with children, hotspot cards, screens tables, load factor, map canvas painted with severity colours for 50 real feeder routes); `/energy` 5 tabs; `/forecast` 5 tabs incl. anomaly drawer (found DT-0135's 6 h outage: "0.000 % vs expected 59.8 %, 94.9 robust sigma"), health drawer, status tab. Window 2026-11-10 20:00Z → 11-11 20:00Z.

Real-network results (24 h): input 1 622 244 kWh · billed 1 529 587 kWh · **total loss 5.71 %** (technical est. 3.13 %, commercial residual 2.59 %) · Z1 6.03 % / Z2 5.35 % · 1 critical + 2 warning feeders, 7 + 9 DTs.
**Estimator vs measured stage loss** (shown in the UI): power transformers est. 8 849 vs 8 729 kWh (**+1.4 %**); DT transformers est. 15 631 vs 17 136 kWh (**−8.8 %**, over the 178 DTs with consistent registers; 22 excluded); HT lines est. 24 098 vs 28 642 kWh (**−15.9 %**, conservative: no harmonic/unbalance heating, hourly-mean flows).
**Latency** (full 2 632-asset network): first loss computation 2–4 s; warm 0.06–0.4 s (summary 0.3, ranking 0.15–0.3, sankey 0.15, trend 0.2, screens 0.4, energy 0.06–0.4, forecast 0.05–0.1); overload screen 8 s, anomaly scans 3–17 s, health 3 s — computed by the scheduler and cached 10 min (UI shows a loading state on a cold cache).
**Forecast quality (network, 3.1 days):** leave-one-day-out MAPE 1.27 % vs 1.40 % naive; interval coverage 89.2 % (nominal 90 %); labelled not validated.

## 6. Known gaps / limitations (blunt)
* **Forecast is NOT validated on this data**: the platform holds ~3 days of HT history (INTEG backfill default 3 d; meters 2 d); the engine needs 14. Everything shown is a labelled low-confidence projection. Raise `integration.backfill.days` (and the simulator's seeded history) to ≥ 14 d to engage the engine; the engine path is covered by a synthetic test only.
* **Commercial loss and AT&C are residual/assumption-based**: billing is monthly and pro-rated to the window; collection efficiency is assumed 100 %; the technical estimate omits LT conductor losses; the HT-line estimate is ~16 % below measured. Treat as indicators.
* Health weights are uncalibrated heuristics; installation date is missing for some assets (10 years assumed, disclosed); the simulator's DTs run at >100 % loading with low health risk — the index weights thermal ageing heavily.
* The load-flow source tracing view depends on GRID-LF at runtime (guarded); tested only manually (returns 22 sources on the real network).
* Not covered by automated UI tests beyond the pure helpers (verified manually); no screenshots (pane not composited).
* In-process caches/scheduler: single uvicorn worker.

## 7. Findings for other streams (blunt)
* **SIM-BE: DT energy registers carry far less loss than the simulator's own nameplate** (all-DT measured stage loss 0.28 % vs ~1.0 % from `pfe_kw`/`pcu_kw`; only after excluding inconsistent DTs does it reconcile to −8.8 %).
* **SIM-BE: smart-meter registers keep counting while their DT is de-energised** (DT-0135: DT register flat for 6 h, meters +~110 kWh/h each). 22 of 200 DTs show meters > supply over 24 h. Analytics caps billed energy at supply and flags them; the root cause is the data source.
* INTEG/DEVOPS: history < 14 days keeps the forecast engine off (see §6). `telemetry_hourly.energy_kwh_delta` is unsuitable for cross-level energy balances (shifted bucket edges) — use register interpolation (`analytics.windows`).
* REPORTS: reuse `losses.get_bundle`, `energy.source_mix`, `forecasting.*` (docs/05 §7).
