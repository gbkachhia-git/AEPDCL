# SIM-FE — Simulator Portal UI (`simulator/frontend`)

Last updated: 2026-11-12 · Owner stream: SIM-FE · RTM: S1–S8 (UI side), A15, A16, A17, A18
Status: **VERIFIED against the real simulator (SIM-BE, :8001)** in the built-in browser + smoke script. Earlier (2026-11-11) evidence was mock-only and is superseded.

## 1. How to run

```powershell
cd simulator\frontend
npm run dev                      # http://localhost:3001  → proxies /api, /ws to http://localhost:8001 (SIM-BE)
npm run build                    # tsc --noEmit + vite build (0 errors)
npm test                         # vitest, 28 tests
node tools/contract-smoke.mjs    # 24 checks against :8001 (BASE=... to override); prints PASS / MISMATCH
# dev-only mock (NOT the simulator, kept for UI work without a backend; shapes follow the ORIGINAL contract, not every real-backend detail):
npm run mock                     # :8011  → $env:SIM_API_TARGET="http://localhost:8011"; npm run dev
```
Env: `SIM_API_TARGET` (dev proxy), `VITE_TILE_URL` (map tiles; blank-grid fallback). Docker: `Dockerfile` + `nginx.conf` (not built — no Docker here).

**Environment finding (affects every Node frontend):** `docs/02 §5` / `scripts/link-node-modules.ps1` link `node_modules` to `%DEV_HOME%\nm\<key>`. Node resolves a junction to its real path, and hoisted packages (e.g. `std-env`, `@vitest/utils`) are then not found because no ancestor directory is named `node_modules` ("Cannot find package … imported from …\nm\simulator_frontend\vitest\…"). It worked earlier and broke when the junction was recreated. Fixed for this project by renaming the target to `%DEV_HOME%\nm\simulator_frontend_root\node_modules` and re-linking. **Recommendation: change the helper/docs so the junction target is `nm\<key>\node_modules`.** Also: `scripts\link-node-modules.ps1` cannot run here (PowerShell constrained language mode: "DotSourceNotSupported" / method invocation blocked) — create junctions inline with `New-Item -ItemType Junction`.

## 2. Built — all screens functional, no dead buttons

Dashboard · Network (map / hierarchy / config + regenerate) · Telemetry (+ per-asset detail) · Scenarios · Switching · History · Integration (publishing / received insights / API keys / receiver control) · Events & Alarms · Users (admin) · Login. Dark/light theme, phone layout, RBAC (UI mirrors backend), WebSocket live layer, bundled fonts.

Changes made after meeting the real backend (all UI-side): `/network/config` unwrap (`{config,defaults,counts}`) + "Load defaults" + counts + consumers locked to meters + history option on regenerate · hierarchy tree reads `substations[]` and numeric count props · alternate paths read `paths[]` with feasibility/overload assessment · severity presets from the catalogue (`severity_presets`, `from_severity`, `help`) and **only user-edited params are sent** so the backend applies the severity (previously every default was sent and would have overridden it) · epoch-second timestamps (`mqtt.last_publish_at`) · `playback` state (status chip, progress, stop) · users/API keys use **PATCH** + `active` (role change, enable/disable) · confirmation before history generation (it replaces all history) and before regenerate (acknowledge box now really disables the button) · feeder/DT map colours from live loading, de-energised from ~0 pu · scenario countdown ticks between polls and freezes when paused · `/auth/me` tolerant of `name` · Events page no longer claims events arrive over WS (see §4) · removed the empty "Created" column.

## 3. Verified against the real backend (evidence)

| Area | Evidence (2026-11-12) |
|---|---|
| Build / tests | `npm run build` 0 TS errors; `npm test` 28/28 (new: severity presets, touched-only request, epoch timestamps, countdown snapshot) |
| Contract | `node tools/contract-smoke.mjs` → **24/24 PASS** (first run found 3 mismatches: `/auth/me` shape, `/network/config` wrapper, WS `hello` frame — script/UI fixed) |
| Dashboard | real 10-substation network (230 transformers, 2000 meters, 12 DER, 280 switches), WS "302 assets", MQTT card "127.0.0.1:1883, published 1,02,218, dropped 0, last publish just now" |
| Sim controls | Start → running, Pause → paused, Resume → running, speed 5× → 1× (status confirmed after each) |
| Network | map with real basemap: layer counts 10 / 50 / 200 / 12 / 275 / 30 / 2000; hierarchy zones→…→substations with counts; config form (22 fields); **save small config → PUT 200; regenerate (1-day history) → 2 substations/4 feeders/8 DTs/16 meters, sim stopped; map & counts followed; Load defaults → save → regenerate (7 days) → 10/50/200/2000, config == defaults** |
| Scenarios | catalogue 14 cards; dialog from catalogue (target typeahead restricted to allowed types, validation, severity critical ⇒ target loading 150 from preset, help text, wall-clock duration); start `transformer_overload` on DT-0042 → backend params `{target_loading_pct:150,…}`, 900 s; countdown; pause freezes countdown, resume continues; row stop; Quick start `frequency_deviation` (medium preset applied by backend); Stop all → 0 active |
| Effect / alarms | DT-0042 loading 143 % rising, temp rising, gauges + live WS trends + history (24 points @ actual 15 m); Events show `overload started`; critical alarm #130 (144 % ≥ 120 %); **Acknowledge → backend `acked:true`**, UI chip + button disabled |
| Switching | filter feeder FDR-SS01-01 → 6 switches + alternate path SW-TIE-025→FDR-SS06-01 (26.3 %, 2951 kVA spare, 4 DTs, feasible); **dry-run** (state unchanged) → **open CB-SS01-01** (4 DTs de-energised, outage 1) → **close tie** via alternate-path (outage 0, restored) → open tie → close CB (original state, DT-0001 back to 0.993 pu); isolator open with breaker closed → **rejected** with rule `isolator_requires_open_breaker`; log lists every command |
| History | **generate 1 day** (confirm dialog; sim stopped during job, returned to running; coverage 76,992 rows); **playback start** (state `playback`, step 1/25, chip + progress) and **stop** (state back to running); then 7-day history **restored** (538,889–539,191 rows) |
| Integration | POSTed a full insight with `X-API-Key` (curl) → ack `RCP-…-000006`, checksum; **appears in Received insights** with receipt, latency, checksum, per-system counts; dialog JSON == sent body; replay → `duplicate:true`; bad key 401; invalid body 422 `ack:false`; **fault injection**: reject_next_n(2) → 500,500,200; offline → 503; slow 1500 ms → 1523 ms; normal → 20 ms (reset to `normal`) |
| API keys | create (secret shown once) → read key: status 200 / publish 403 / control 403 (scope enforcement); disable → 401; enable → 200; revoke → 401, list updated |
| Users | create (validation: <8 chars blocked) → login 200; role change via PATCH; disable → login 401; re-enable → 200; delete → login 401, list back to 3 |
| RBAC | operator: no Users nav, network config read-only, API keys admin message, `/users` → `/`, scenarios/receiver enabled. viewer: every control disabled on Dashboard/Scenarios/Switching/History/Network; **backend independently returned 403** on `POST /sim/start`, `/scenarios/stop`, `/switching/command` |
| Responsive | 375 px: no horizontal overflow on all 10 routes with real data |
| Telemetry tabs | substations 10, PTR 30, feeders 50, DTs 200, meters 2000, solar 10, BESS 2 — all with real values, classified cells |

**Shared-simulator state left behind (checked by script):** running 1×, 0 scenarios/outages/alarms, config == defaults (10/50/30/200/2000/10/2), `CB-SS01-01` closed & `SW-TIE-025` open, no non-tie switch open, only the default API key, 3 default users, 7-day history, receiver mode `normal`. Note the 1-day and 7-day history regenerations replaced history/events/alarms once each; event ids restarted.

## 4. Known gaps / backend findings (full text in `docs/04 §12`, appended)

* **MISMATCH (backend):** `/ws/telemetry` never pushes `event`/`alarm` frames (contract §7). Portal polls REST every 5–6 s instead; the WS merge code is kept for when the backend sends them.
* **MISMATCH (suspected backend physics):** after tie restoration the restored DTs sit at ~0.587 pu (neighbour feeder `v_min_pu` 0.588 at 71 % loading) — hand estimate says ~8–11 % drop. Reverted topology restores 0.993 pu.
* **Observation:** API is mostly unresponsive for ~3 min during history generation.
* Not tested: Docker image; a real second client (main app) consuming MQTT/REST at the same time; the 30/90-day history generation; playback to completion; `PATCH /admin/api-keys` scope edits (only `active` toggling is in the UI); map under a failing tile server (blank grid verified earlier in the mock only; tiles loaded here); long-run memory of the WebSocket store.
* UI tests cover pure helpers only; the end-to-end evidence above is manual/scripted-in-browser, not an automated Playwright suite.
* `mock/server.mjs` still reflects the original contract (e.g. `PUT` for users, flat `/network/config`); the real backend is the reference.

## 5. Hand-off notes

* SIM-BE: see §4; the contract smoke test (`tools/contract-smoke.mjs`) is a cheap regression gate for response shapes the UI relies on.
* Coordinator: change the `node_modules` junction convention (see §1); a browser tab list is shared across streams — always pass your own `tabId`; destructive portal actions (regenerate, history generate) clear events/alarms for everyone.
* Servers I started (Vite :3001) are stopped at the end of this run; `dist/` removed; my browser tab closed.
