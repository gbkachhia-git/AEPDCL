# GRID-SLD status — M4 Digital Single-Line Diagram (XLS X2.2d / X2.2e)

Owner scope: backend `main/backend/app/modules/sld/**`, `main/backend/tests/sld/**`; frontend `main/frontend/src/modules/sld/**`.
Extra npm deps (installed once): `html-to-image@1.11.13`, `jspdf@2.5.2`. No other files outside the scope were modified (see §5).

## 1. How to run
```powershell
$dev = "$env:LOCALAPPDATA\discom-dev"
# backend tests (real Postgres; private DB; the Integration runtime and alert workers are switched off by tests/sld/conftest.py)
cd main\backend
$env:TEST_DB_NAME='discom_main_sld_test'; $env:PYTHONDONTWRITEBYTECODE='1'
& "$dev\venv-main-sld\Scripts\python.exe" -m pytest tests/sld -q
# frontend logic tests
cd ..\frontend; npx vitest run src/modules/sld
# dev backend :8060 on its own DB (INTEG autostart pulls the real simulator network + live telemetry into it)
$env:DATABASE_URL='postgresql+psycopg://postgres@127.0.0.1:55432/discom_main_sld'; $env:INTEG_BACKFILL='false'
& "$dev\venv-main-sld\Scripts\python.exe" -m uvicorn app.main:app --port 8060     # run from main\backend
# UI: `npx vite --port 3060` (VITE_PROXY_TARGET=http://localhost:8060) — NOTE: with several Vite dev servers sharing node_modules/.vite the dev
# server can hang on first request; a production build served by `vite preview --outDir <private dir>` was used for the browser verification.
```
Seeded users (password `Demo@12345`): `engineer` (edit), `assetmgr` / `discomadmin` (approve), `operator` (read). `/sld`, `/sld/:diagramId`.

## 2. Built (RTM: X2.2d generate/edit SLD, X2.2e drag-and-drop + live validation + versioning, X2.2c RMS overlay, M4)
**Backend** (`/api/v1/sld`, table in docs/05 §7): auto-generation from registry topology (ENGINES-B `autolayout`) for substation / feeder / whole network; CRUD; immutable **versions** with compare (`diff_versions` + `topology_changes`), restore, regenerate-from-topology; **validation** (`/validate`, `/check-connection`, `/check-operation`, `/rules`); **approval workflow** (submit → review/dry-run → approve/reject/withdraw, maker-checker, layout-only auto-publish) that applies connectivity changes to `assets`/`asset_connections` **atomically** through the platform's own validation (`apply.py`), with audit + `topology.changed` bus/WS events; **per-user server-side drafts with persistent undo/redo** (`sld_drafts`, `sld_ops`); live operational **overlay** (`/live`) from `telemetry_latest` + registry (loading/voltage/temperature classes, stale → no comms, data gaps, **energisation computed from topology + live switch states**, alarms when the alerts table exists); circuit operations (move / rotate circuit about its source at any angle, insert node between two nodes, rotate equipment); server-side inventory/validation PDF.
**Frontend**: list/generate/new/delete + approvals queue; React Flow editor with IEC-style SVG symbols for all 14 element types (open/closed, rotation), palette drag-and-drop, handle-to-handle connect with **instant client-side rule check (port of the engine) + authoritative server check**, refusal toasts with reasons, move/resize/rotate/delete/multi-select/snap-to-grid/minimap/search/insert-on-link/select-downstream, properties panel (asset registry search & link), validation panel with click-to-focus, version drawer (save, load, restore, compare side-by-side with added/removed/changed/moved highlighting, submit, withdraw, review), approver review dialog (change table, dry-run applicability, approve/reject), NEW/MOD tagging and dashed new links vs the published baseline, **live overlay** (WebSocket `telemetry:<asset>` + periodic refresh), click-component **live RMS panel** (V R/Y/B, I R/Y/B, P, Q, S, PF, f, loading, temperature, comms age, trend chart), data-gap highlight, alarm indicator, PNG + PDF export, links to GIS / asset page / load flow **only when those routes are registered**.

## 3. Verified (evidence)
**Automated (2026-11-12): `pytest tests/sld` → 28 passed; `vitest src/modules/sld` → 23 passed; `tsc -b` clean for `modules/sld`.**
Backend tests cover: generation == registry (asset-set equality), feeder/network/preview scopes, RBAC matrix, versions/compare/restore, validation + drag-time check + operation sequencing, persistent undo/redo across "sessions", atomic approval (exact connect/add ops applied; rejected/unapproved changes nothing; conflict at approval rolls back the whole set incl. valid ops), maker-checker, layout-only publish, validation-gated submit, removal rules (refused while a DT still contains meters), regenerate, PDF, overlay classes/gaps/stale/de-energisation (real `telemetry_latest` rows + the real switch API), move/rotate/insert, **simulator-style topology regression** (trunk chain through sectionalisers, tie, DER on a DT, stale parent hints), **new-device connection direction follows the supply hierarchy**.

**Real data (live simulator → INTEG → this backend):** generation for all 10 substations + the whole network: **0 validation errors**; 60–260 ms per substation, 0.9 s for the 1 033-element network (preview run, 2026-11-12).

**Manual browser run (built-in browser, own tab) on the real network:**
* Generated SS01 via the UI dialog (104 elements); clicked feeder `FDR-SS01-01` → live panel with real simulator values (6409/6387/6387 V, 1.007 pu, 74/72/72 A, 1256 kW, 808 kVAr, PF 0.901, 50.04 Hz, 34.8 % loading, 2 s age, trend).
* Dragged a circuit breaker from the palette (→ `CB-NEW-1`, 105 elements); dragged a connection from it to a 33 kV transformer winding → **refused** with "voltage mismatch … 11 kV but … 33 kV (insert a transformer); … already has 1 connection(s)"; dragged to the 11 kV busbar → **accepted** (NEW tag).
* Saved v2, compared v1/v2 (+1 element, +1 link, `add asset CB-NEW-1`, `connect CB-NEW-1 → BUS-SS01-B`), submitted as `engineer`; registry unchanged while pending (checked in SQL); logged in as `assetmgr`, reviewed, approved → registry now has `CB-NEW-1` (in_service, SS01, source `sld_editor`) and the connection, v1 superseded / v2 approved, audit rows `sld.submit`, `asset.create`, `connection.create`, `sld.approve`. (This run exposed the connection-direction bug — fixed + regression test.)
* Simulator scenario `feeder_overload` on `FDR-SS01-01` (stopped afterwards): overlay API graded the feeder **critical at 113.9 %** and its DT critical; SLD showed the chain red/orange against green.
* Read-only role (`assetmgr`): palette disabled, undo/redo disabled. Export: PNG (2.1 MB), diagram PDF (1.07 MB), inventory PDF (68 KB) produced.
* Persistent history: after closing/reopening the browser the server draft still held ops `Add CB-NEW-1`, `Connect CB-NEW-1 to BUS-SS01-B`; undo/redo via API moved the cursor correctly.
* **Render time:** SS01 diagram **2.61 s** from page mount to all nodes mounted+measured (target < 4 s) with the pane visible on a heavily loaded machine; whole-network (1 033 elements) 8.4 s.

## 4. Known gaps / deviations (blunt)
* **Whole-network diagram renders in ~8 s** (target < 4 s applies to a substation SLD; it is met). Not optimised beyond `onlyRenderVisibleElements`.
* Render-time chip is only meaningful while the browser pane is painting (React Flow measures nodes via ResizeObserver, paused in hidden tabs).
* **Trunk representation:** the simulator models a feeder trunk as a chain `DT → sectionaliser → DT`; the diagram inserts a small tap bus `TAP:<dt>` per trunk position (helper node, no asset of its own). Consequence: a *new* DT wired onto a tap bus cannot be registered (the registry only allows DT↔DT via a tie) — approval reports it as a conflict; wire new DTs to the feeder or a switch instead.
* DERs hosted on a DT are drawn at the DT's LV voltage although the simulator registers them at 11 kV (recorded in `meta.generated.notes`; registry untouched).
* Operational **switch-state edits in a diagram are not applied** on approval (reported as "deferred": they must go through the control path with human approval — by design).
* `/loadflow/overlay` (calculated metrics on the diagram) is **not wired** — GRID-LF had not published a stable endpoint; the Load-flow button only deep-links to `/loadflow?scope=…`.
* "Spatial ↔ schematic toggle": links to `/gis?asset=…` ("Map view") exist, but the GIS page's handling of that parameter was not verified.
* Alarm indicator reads the ALERTS module's `alerts` table (columns `asset_id, severity, state`); verified to degrade gracefully when absent, **not** verified against live alerts.
* Server-side `rotate-circuit` accepts any angle; the node-level rotate buttons use 90° steps (handles snap to the nearest 90°).
* PostGIS/Timescale not involved. Compare view and PNG/PDF were verified functionally, not pixel-inspected for the whole network.
* Dev-server note: a Vite dev server sharing `node_modules/.vite` with other streams hung on first request; browser verification therefore used `vite build` + `vite preview` (private outDir).

## 5. Hand-off notes
* Files outside my scope touched: `main/frontend/package.json` + lock (added `html-to-image`, `jspdf`). Nothing else. `requirements-all.txt` untouched.
* **Tests**: any pytest run that boots the full app must set `INTEG_AUTOSTART=false INTEG_AUTOSYNC=false INTEG_BACKFILL=false ALERTS_WORKERS=false` (see `tests/sld/conftest.py`), otherwise INTEG syncs the live simulator into the test DB and the alert workers hold table locks (teardown TRUNCATE waits 10–45 s).
* Other streams can reuse: `GET /sld/rules` (ALLOWED_CONNECTIONS + ports), `POST /sld/live` (overlay for any diagram JSON), `app.modules.sld.topology.load_topology` (registry → engine records incl. trunk-tap normalisation), bus topic `topology.changed` published on every approval.
* Tables: `sld_diagrams`, `sld_versions`, `sld_approvals`, `sld_drafts`, `sld_ops` (add to docs/03 §4 at integration; Alembic baseline pending, same as all modules).
* docs/05 §7 endpoint table for this module is summarised in §2 above; routes: `GET /sld/rules|schema|approvals`, `POST /sld/generate|validate|check-connection|check-operation|live`, `POST /sld/ops/{insert-node,move-circuit,rotate-circuit,rotate-node}`, `GET|PUT|DELETE /sld/{id}`, `POST /sld/{id}/regenerate`, `GET /sld/{id}/live|report.pdf|versions|compare|draft`, `POST /sld/{id}/versions[/{n}/restore|submit|withdraw|approve|reject]`, `GET /sld/{id}/versions/{n}[/review]`, `PUT|DELETE /sld/{id}/draft`, `POST /sld/{id}/draft/{ops|undo|redo}`. Permissions: read `sld:read`, edit `sld:edit`, approve `sld:approve`.
