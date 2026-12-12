# GIS — status (M2 GIS visualisation · M15 topology · asset detail panel/page)

Owner scope: backend `main/backend/app/modules/gis/**` + `tests/gis/**`; frontend `src/modules/gis/**`, `src/modules/topology/**`, `src/modules/asset-detail/**`, `src/components/asset/AssetDetailPanel.tsx`.
RTM: X2.1 (5 pts), X2.2c (RMS overlays, clickable asset details), X1.1, A2.  _Work in progress — sections 3/4 list only what has actually been run._

## 1. How to run (dev, no Docker)
```powershell
$dev = "$env:LOCALAPPDATA\discom-dev"
# backend (own DB discom_main_gis, workers off) — a clone of the real simulator network (see §3 "Data")
$env:DATABASE_URL='postgresql+psycopg://postgres@127.0.0.1:55432/discom_main_gis'; $env:INTEG_AUTOSTART='false'; $env:ALERTS_WORKERS='false'
cd main\backend; & "$dev\venv-main-gis\Scripts\python.exe" -m uvicorn app.main:app --port 8040
# frontend (proxy to :8040)
cd main\frontend; $env:VITE_PROXY_TARGET='http://127.0.0.1:8040'; node node_modules\vite\bin\vite.js --port 3040
# tests
$env:TEST_DB_NAME='discom_main_test_gis'; & "$dev\venv-main-gis\Scripts\python.exe" -m pytest tests/gis -q      # real Postgres
npx vitest run src/modules/gis                                                                                   # unit tests (pure helpers)
```
Pages: `/gis` (also `/gis?select=<ASSET_ID>`), `/topology` (`?substation=&feeder=`), `/assets/:assetId` (`?tab=overview|rms|history|connectivity|maintenance|audit`). `AssetDetailPanel` is exported from `@/components/asset/AssetDetailPanel`.

## 2. Built
### Backend `/api/v1/gis/*` (permission `gis:read` or `assets:read`; org-scope applied through `asset_filters`)
| Endpoint | Purpose |
|---|---|
| `GET /gis/layers` | catalog of the **15 BRIEF layers** (Substations, Feeders, Distribution Transformers, Switches, Circuit Breakers, Smart Meters, Consumers, Solar, Other DERs, Voltage Profile, Loading %, Power Losses, Outages, Communication Status, Fault Locations) with group, geometry, min-zoom, cluster zoom, live feature count, **legends generated from the configured thresholds**, colour-by options |
| `GET /gis/features?layer&bbox&zoom&metric&limit` | GeoJSON per layer: bbox filter, zoom level-of-detail (min zoom, substation detail types), **server-side grid clustering** (worst-member colour, class histogram, bbox to zoom into), hard cap + `truncated`, per-feature live `cls/color/value/comm/de/loading_pct/v_pu/p_kw/position` |
| `GET /gis/status?metric&types&bbox` | compact live status map for in-place style refresh |
| `GET /gis/attention` | assets that are overloaded / out-of-band voltage / silent / de-energised, worst first, with reason + coordinates, and class counts (drives the status chips) |
| `GET /gis/search?q` | ranked search over asset id/name/feeder/substation, **org-unit localities** (returns bbox) and consumers; focus zoom per type |
| `GET /gis/extent` | bbox + counts of the whole scoped network |
| `GET /gis/trace/{id}` · `/gis/feeder/{id}/path` | upstream/downstream network with coordinates; feeder route, DTs ordered by distance along the line, **alternate supply (tie) options** with the other feeder's loading |
| `GET /gis/asset/{id}/panel` | everything the asset panel shows in one call (identity, substation/feeder, upstream/downstream, live values, comms, alarms (guarded), outage, links); consumers resolve to their meter's telemetry |
| `GET /gis/topology?scope=<substation|feeder>&include_meters` | connectivity graph with live node status, deterministic tidy-tree layout, tie "ghost" neighbours (2 hops) |
| `GET /gis/outages` · `/gis/faults` · `/gis/losses` | derived outages (+ OMS `external_outages` / ALERTS `outages` when present), fault markers (SCADA alarms/events, alerts, inferred breaker trips), calculated feeder/substation losses |

Status semantics (`modules/gis/status.py`): composite class = de-energised (supply_ok false / out of service) > no-comms (stale or never reported) > worst(loading class, voltage class); switchgear is judged by **position** (closed = normal, open normally-open tie = normal, closed tie = warning "transfer in effect", abnormally open = high); non-telemetry assets (busbars, grid sources) are `static`, never painted as alarms. All limits come from `app_settings` (`/settings/thresholds`).
Honesty rules implemented: voltage-profile = *measured* DT secondary voltage per feeder segment; losses = *calculated* feeder input − Σ downstream DT demand, **left unclassified (`partial`) unless every DT is reporting and readings are coherent** (negative loss beyond −2 % ⇒ unknown); fault markers without a measured location sit at the breaker/feeder head and say so in `basis`.

### Frontend
* **/gis** — Leaflet (canvas) map; layer panel with per-group toggles, opacity, colour-by (status / loading / voltage / comms / losses / outage), feature-count badges, "zoom ≥ N" hints; colour-coded assets with legend (follows thresholds); feeders as polylines; DT/meters/consumers clustered with LOD; symbols for substations, switchgear (open = hollow), solar, BESS; **in-place live updates** (status poll every 8 s + WebSocket `telemetry` frames classified client-side with the same limits, no redraw); search typeahead (fly-to + select + auto-enables the layer); status chips with drill-down lists; supply-path highlight (upstream blue / downstream violet); asset drawer; scale bar, coordinates, fit-to-network, deep links.
* **AssetDetailPanel** (reusable) — identity & connectivity, loading bar with limit ticks, live RMS grouped (voltage/current/power/energy/equipment) with threshold colouring, communication status + last timestamp, active alarms (guarded), outage banner, trend chart with range + measurement selector and threshold markLines, DataClass badges, links to SLD / load flow / RMS **only when those modules are registered**.
* **/assets/:assetId** — Overview, Live RMS (15-min seed + WS), History (small multiples over the top-bar range), Connectivity (upstream chain, downstream tree, open points, outage impact), Maintenance (list + add form for `assets:write`), Audit trail.
* **/topology** — substation / feeder scope, React Flow graph with status-coloured nodes, open/closed/tie edges, meters toggle, asset drawer.

## 3. Verified (what was actually run — 2026-11-12)
**Data.** Real simulator network cloned (`pg_dump`) from another stream's DB into `discom_main_gis`: 4 632 assets (10 substations, 30 PTR, 50 feeders, 200 DT, 2 000 meters, 2 000 consumers, 10 solar, 2 BESS, 280 switchgear…), 637 connections. Telemetry kept live by a **dev-only** script (`scratchpad/gis_feed.py`, not shipped) that polls the running simulator and writes through `TelemetryRepository` — it stands in for INTEG's pipeline, which was not finished. WebSocket frames therefore did **not** flow in my instance (the hub lives in the backend process); the UI ran on its polling path (status 8 s, features 15 s, panel 10 s).

| Evidence | Result |
|---|---|
| Backend `pytest tests/gis` (real Postgres 16) | **31 passed** (157 s). Covers: auth, 15-layer catalog + threshold-driven legends, status classes (loading 80/90/100, voltage bands, stale→no_comms, supply lost→de-energised, switch positions), thresholds read from `app_settings` and effect of editing them, min-zoom / bbox / clustering / hard cap, compact status map, attention list ordering + reasons, voltage-profile segment→DT assignment, losses (input − Σ DT; partial and incoherent readings stay unclassified), outage root/affected consumers, comms overlay, inferred fault markers (+ fallback when breaker has no coordinates), search ranking (id / locality / consumer), extent, trace, feeder path + tie options, panel contents (incl. consumer→meter, ALERTS `alerts` table when present), topology layout/ties/ghosts/scope validation |
| Frontend `vitest` (`modules/gis`, `components/asset`) | **27 passed** — 17 pure style/classification helpers (incl. WebSocket-frame classification with the configured limits), 10 `AssetDetailPanel` rendering tests (identity, live groups, never-invent-numbers when no telemetry, outage banner, alarms/unavailable feed, switch position, trend request params, `onNavigate`, link gating by registered modules, 404) |
| `tsc -b --noEmit` (whole frontend) | 0 errors at last run |
| API on the real network (timings, loaded machine) | layers 571 ms · substations 37 ms · feeders 39 ms · DT 98–110 ms (127 KB) · meters clustered 447 ms / street-zoom 2 000 features 1.3 s (1.2 MB, bbox-limited in practice) · voltage profile 92 ms · loading 145 ms · losses 99 ms · status(all) 831 ms (UI requests only visible types) · topology SS01 57 ms · panel 167 ms |
| **Live scenario → GIS API** (simulator `transformer_overload` on DT-0050, then stopped) | normal 23 % → high 98.6 % (#f08a24) → critical 142.3 % (#d64545) within ~30 s; attention list = `DT-0050 · Loading 142 %`; panel + loading-overlay label (`142%`) agree |
| **Live scenario → browser DOM** | with the page open: status chip → "1 Critical"; drawer status "Critical", loading 140.8 %, bar `rgb(214,69,69)`; one DT cluster badge ("19") turned red, 21 stayed green; after stopping the scenario the chip and the cluster returned to normal **without reload** (this exposed and fixed a stale-cluster bug) |
| Browser DOM checks on the real data | `/gis`: Leaflet container, 3 canvas panes, 15 layer switches with correct defaults, 22 symbols (= 10 substations + 10 solar + 2 BESS), 22 clusters, zoom/scale/coordinate controls, legend; `/gis?select=DT-0050` (deep link survives) → drawer with every BRIEF M2 section; `/assets/DT-0050?tab=connectivity` → 9-step upstream path to `GRID-SS03`, downstream counts, outage-impact note; `/topology?substation=SS03&feeder=FDR-SS03-03` → scope selectors, counts, 16 nodes (2 dashed tie ghosts), legend |

Bugs found by this verification and fixed: scenario-less breaker→feeder link for inferred faults; faults overlay had no default metric (422); ghost tie neighbours needed a 2nd hop; `?select=` was stripped before the deep link ran; asset panel read `response.status` instead of the shell's `ApiError.status` (404 text never showed); stale cluster badge on refresh.

## 4. NOT verified / known gaps (be blunt)
* **No screenshots and no pointer/keyboard interaction through the UI.** The Browser pane could not be displayed in this session, so clicks/typing/screenshots were impossible and canvas drawing (Leaflet uses `requestAnimationFrame`, paused for hidden pages) could not be sampled. Verified instead through DOM state, API/network traces and the module registry. *Not* observed: colours painted on the canvas (feeder lines, DT dots, rings, halos), React Flow **edges** and node text on `/topology` (React Flow needs a rendered layout; 16 nodes + 2 ghosts were present), search typeahead typing, popovers, fly-to animation, mobile width, light theme, the "< 3 s initial render" and "smooth pan/zoom" targets (machine was at ~85 % CPU from other streams; API calls were fast but I did not time paint).
* **Live data came from a dev feed script, not the Integration Hub**, and no WebSocket frames reached the page — the WS patch path (`useLive('telemetry')` → `liveClass` → in-place restyle) is unit-tested (`mapStyle.test.ts`) but was **not** exercised end-to-end. Re-verify once INTEG's pipeline publishes to `/ws/live`.
* Not unit-tested: `layerManager.ts` (imperative Leaflet), `MapParts`, `GisPage`, `TopologyPage`, the asset-page tabs other than via DOM spot checks. Maintenance add-form and the audit grid were not exercised.
* Voltage-profile / loading / losses / comms / outages / faults **overlays** were exercised through the API and tests, not visually.
* Fault layer shows SCADA/alert-sourced faults only when INTEG/ALERTS tables exist; with the cloned data it was empty (no faults). Outage layer: derived from telemetry supply state; the OMS/alerts outage tables were present but empty.
* Hidden-tab behaviour: React Query pauses interval refetch while the window is hidden — expected; I emulated "visible" for verification.
* PostGIS spatial queries are not used (portable bbox columns only).
* Map tiles come from `VITE_TILE_URL` (OpenStreetMap by default); offline → plain grid fallback.

## 5. Hand-off notes
* Other modules open assets with `AssetLink` (`/assets/:id`), the map with `/gis?select=<ID>`, topology with `/topology?substation=&feeder=`. `AssetDetailPanel` props: `assetId, variant, onClose, onLocate, onNavigate, showTrace, onToggleTrace, hideHeader` — SLD/dashboard can embed it directly.
* Backend helpers other streams can import: `app.modules.gis.status.derive()` (composite asset status from registry + telemetry), `app.modules.gis.analysis.feeder_losses()` (calculated losses with coverage rules).
* Shell hazards seen while verifying (not mine): a stream's half-written `module.ts` (missing page file) or an unstable zustand selector (`?? []`) blanks the whole app because the registry globs every module; ALERTS fixed theirs after I reported it.
* PostGIS spatial queries are not used (portable bbox columns only) — nothing here depends on PostGIS.
* `Fault Locations` shows SCADA/alert-sourced faults only when INTEG/ALERTS tables exist; otherwise only inferred breaker trips.
* Map tiles come from `VITE_TILE_URL` (OpenStreetMap by default); with no internet the map falls back to a plain grid and assets still render.
