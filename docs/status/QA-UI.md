# QA-UI status (visual / functional walkthrough of both apps) — 2026-11-12

## 1. How this was done — and its limits (read first)
* Canonical stack from `scripts/run_local_stack.py`; own browser tab; seeded demo users (operator, viewer; simulator portal as `simadmin`).
* **Screenshots were unreliable**: the embedded browser pane changed size between calls (captures alternated between 800×501, cropped/zoomed and 322×201) and several timed out ("page did not finish rendering"); keyboard input also failed intermittently for the same reason. Only **6 clean screenshots** are saved (`docs/screenshots/`).
* Therefore most pages were verified **structurally through the DOM** (heading/text present, `role=alert` content, tables/rows/canvas counts, error words, horizontal overflow, `read_console_messages` errors) — real data present, no console errors — **not by eye**.
* **Not driven by me in the UI** (verified earlier by their own streams and, at API level, by the e2e suite): SLD edit → validate → save → compare flow; load-flow run + compare; agent run + approval; Copilot questions; NLQ D5 chain; report download; scenario start/stop from the simulator UI; live GIS colour change during a scenario. Treat those UI interactions as *not re-verified by QA-UI*.

## 2. Results
| Page | Result | Evidence |
|---|---|---|
| Main `/` dashboard | ✓ real data (10/50/200/2000/2000/12/178 MVA, 79 MW, 49.99 Hz, losses 4.99 %), role views, drill-down arrows | screenshots dark+light |
| `/gis` | ✓ map, 15 layers, legend, clusters; **Consumers layer fixed (0 → 2 000)** | screenshot; API: layer count 2000, 1 967 consumer features in bbox, consumer panel resolves to meter |
| `/assets`, `/topology`, `/sld`, `/loadflow`, `/whatif` | ✓ load, no console errors, no error text, no overflow (SLD/loadflow render their forms/empty states; what-if shows the Analysis-mode sandbox notice) | DOM checks |
| `/rms` | ✓ live table (47 rows, 5 charts) | screenshot |
| `/losses`, `/energy`, `/forecast` | ✓ real data; honest warnings ("only 23 h of 24 h covered", "training window 8.0 days") | DOM checks |
| `/alerts` | ✓ live table; see noise finding §4 | screenshot |
| `/outages` | ✓ empty state (no outages) | DOM |
| `/integration` | ✓ "8/10 enabled connectors", 92.3 msg/s, tabs | DOM + partial capture |
| `/agents`, `/copilot`, `/nlq`, `/knowledge`, `/reports` | ✓ load with real content, 0 console errors | DOM |
| `/admin/users` as operator | ✓ "You don't have access to this page" | DOM |
| Viewer role | ✓ nav hides SLD, Load Flow, What-If, Integration, Agents, Administration; `/admin/users` denied | DOM |
| Theme | ✓ light ↔ dark toggle changes body background (rgb 242,245,250 → 10,17,29), persisted in `discom.ui` | DOM + screenshots |
| Mobile 390 px (/, /assets, /gis, /alerts, /forecast, /copilot, /reports) | ✓ no page-level horizontal overflow (wide items are inside scrollable tab bars/grids); at the pane's narrow default width the Executive/Operational/Engineering switch clips | DOM |
| Simulator portal `/`, `/network`, `/telemetry`, `/scenarios`, `/switching`, `/history`, `/integration`, `/events`, `/users` | ✓ all load, 0 console errors, no overflow; disclaimer present | DOM + screenshot |

## 3. Fixes made (all in files owned by other streams; each listed here)
1. **GIS Consumers layer showed 0** — master sync stores consumers in `consumers`, not as `assets` rows. `modules/gis/features.py` (`load_consumer_rows`, `consumer_asset`; consumers classified like their meter), `modules/gis/panel.py` (consumer id → meter's panel + consumer record), `modules/gis/router.py` (layer count). Regression test `tests/gis/test_gis_api.py::test_consumers_layer_is_built_from_the_consumers_table_and_inherits_meter_status`. GIS suite: **37 passed**.
2. **Cold `/analytics/overloads` timed out (120 s)** — `modules/analytics/cache.py` new `heavy()` (single-flight background computation, stale-while-revalidate, never blocks > 6 s, returns `computing:true` otherwise); used by `/analytics/overloads`, `/anomalies`, `/health` in `router.py`; warm-up starts 8 s after boot (`hooks.py`); UI shows an info banner and polls (`frontend/.../forecast/PredictiveTabs.tsx`). New `tests/analytics/test_heavy_cache.py` (4 tests). Analytics suite: **43 passed**.
3. **"Low-voltage locations" card was unexplained** — counts were not double counted but mixed feeder heads, DT secondaries and customer meters. `modules/dashboard/service.py` now returns `by_type` and a `method` text ("a location = one reporting point…"); card caption shows the mix (`frontend/.../dashboard/helpers.ts`). Dashboard suite: **35 passed**.
4. **Alert noise from the analytics evaluator** — 38 "Load trend anomaly" alerts were CUSUM drift events of only 1–3.6 σ (median 2.2) i.e. the normal daily ramp. `modules/alerts/analytics.py` now requires `min_drift_sigma` (rule param, default 5.0). Alert analytics tests: **8 passed**.
*After these edits the stack was rebuilt/restarted (`run_local_stack.py down && up`); post-restart re-verification is recorded in §5.*

## 3b. Post-restart verification (stack rebuilt 08:37; checked via the live API)
* `/analytics/overloads` → answered in 3.4 s with a **stale cached result** (`stale:true, refreshing:true`) while one background run refreshed it; `/analytics/health` 0.1 s. ✓
* Dashboard `low_voltage_locations` → **6** (all `smart_meter`), with `detail.by_type` and the `method` text. (The count fell from 273 because the simulator process was restarted/retuned by another stream meanwhile — not by this stream.) ✓
* GIS consumers layer: 2 000 / 1 967 features in bbox / panel resolves (checked before the restart; GIS suite 37 passed). ✓
* **Alert noise gate — confirmed live (08:49)**: right after restart `/alerts/summary` still showed 38 open `load_trend` alerts (93 active); after the next 600 s evaluator pass the weak ones auto-cleared → **58 active; load_trend 38 → 6** (power_factor 25, load_imbalance 19, overloading 4, voltage_trend 4 remain — simulator PF/imbalance profile, see §4). ✓

## 4. Remaining issues (not fixed here)
* **Noisy baseline in normal operation**: ≈273 low-voltage points (mostly meters/DT secondaries at ≈0.95 pu), ≈23 power-factor alerts (feeders ≈0.90–0.93), ≈21 load-imbalance alerts. Root cause is the simulator's LT voltage/PF profile (no DT off-load tap compensation, PF target ≈0.90–0.93) — retune SIM-BE (DT taps +2.5 %, feeder PF ≈0.95) so a healthy network shows a handful of warnings, not ~100.
* Forecast screens report an 8-day training window: the stack DB was bootstrapped when the simulator held 7 days; a fresh `--reset-main` now backfills 14 days (INTEG default) — not re-run here.
* Simulator dashboard shows "Last ingest seen 3m 34s ago" while "Connected" (the main app ingests over MQTT; the portal metric probably counts only REST polls) — cosmetic/semantic, unverified.
* At the pane's narrow default width the dashboard role switch (Executive/Operational/Engineering) is clipped.
* Screenshots for the remaining pages should be taken by someone with a stable (non-resizing) browser window.
