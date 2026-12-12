# MAIN-FE status — main application UI shell (`main/frontend`)

_Last updated: 2026-11-11 (written incrementally; see "Verified" for evidence)._

## 1. How to run
```powershell
# one-time (node_modules lives OUTSIDE the Drive tree via a junction)
#   scripts\link-node-modules.ps1 is blocked by this machine's PowerShell language-mode policy, so the junction was created inline:
#   New-Item -ItemType Junction -Path main\frontend\node_modules -Target $env:LOCALAPPDATA\discom-dev\nm\main_frontend
cd main\frontend
npm install
npm run dev          # http://localhost:3000, proxies /api /health /ws -> http://localhost:8000 (real backend)
npm run dev:mock     # UI + dev-only mock backend on :8010 (no real backend needed; NOT shipped)
npm test             # Vitest (jsdom)
npm run build        # tsc -b && vite build  -> dist/
```
Docker: `Dockerfile` (node 22 build -> nginx 1.27) + `nginx.conf` (static SPA on :3000; proxies `/api/`, `/health`, `/docs`, `/ws/` to `main-backend:8000`). **Not built here (no Docker on this machine).**
Env (build-time, see `.env.example`): `VITE_API_BASE`, `VITE_WS_URL`, `VITE_TILE_URL`, `VITE_TILE_ATTRIBUTION`, `VITE_DEMO_HINTS`, `VITE_DEMO_PASSWORD`; dev proxy target `VITE_PROXY_TARGET`.

## 2. Built
| Area | What exists |
|---|---|
| Stack | React 18 + TS + Vite 6 + MUI v6 (primary) + Tailwind 3 (utilities only, `preflight:false`) + ECharts (tree-shaken, `lib/echarts.ts`) + Leaflet/react-leaflet + React Flow (`@xyflow/react`) + TanStack Query + Zustand + react-router 6. Fonts bundled via `@fontsource` (no CDN). |
| Auth | Login page (separate from simulator), JWT + refresh with **single-flight** refresh, 401 -> refresh -> retry-once interceptor, session restore, `/auth/me` -> roles/permissions. |
| Registry | `src/modules/registry.ts` auto-discovers `src/modules/*/module.ts(x)`; permission-filtered, grouped, ordered nav; lazy pages; route guard (403 page naming the missing permission); `/` lands on first permitted module; NotFound lists real modules; per-route error boundary. |
| Layout | Collapsible sidebar (icon rail), mobile drawer, sticky top bar, breadcrumbs (auto + `useBreadcrumbLabel`), dark/light theme (persisted, no flash), live-connection chip, notifications bell (live `alerts` channel), account menu (theme toggle on phones), global asset search (typeahead -> `/assets?q=` -> deep link), time-range picker shown only for modules with `timeRange:true`. |
| Shared components | `StatusChip`, `DataClassBadge`, `StatCard` (link/button drill-down, em dash for no data), `DataGrid` + `ServerDataGrid` (server paging/sort), `TimeRangePicker` (menu + chips, validated custom range), `EChart` (theme-aware; import by path), `AssetLink`, `LoadingState/EmptyState/ErrorState`, `ConfirmDialog` (type-to-confirm), `JsonViewer`, `BaseMap` (Leaflet, tile fallback; by path), `FlowCanvas` (React Flow; by path). |
| Libs | `status.ts` (`classify*/colorFor*`), `thresholds.ts` (tolerant parser + defaults), `liveSocket.ts` (shared WS: ref-counted subscriptions, deferred unsubscribe, exp. back-off + jitter, ping, 4401 handling, control-frame handling), hooks `useLive`, `useApi/useApiQuery/usePagedQuery`, `useThresholds`. |
| Pages | **System Status** (`/system`): backend health (+db/PostGIS/Timescale/WS-hub stats from `/health`), WS state + counters + server info + denied channels, session (roles, permissions), appearance/build, operating limits (from `/settings/thresholds`), registered modules. **UI Kit** (`/dev/ui-kit`, dev builds only, labelled sample data). |
| Mock | `mock/server.mjs` (+`dev.mjs`) — dev-only REST + WS mock mimicking the real protocol; excluded from Docker. |

## 3. Verified (evidence)
* `npm run build`: **0 TS errors**; main chunk 650 kB (209 kB gz); dev-only UI-kit chunk is dead-code-eliminated from `dist`.
* `npm test`: **135 tests / 12 files pass** — status classification boundaries (loading/voltage/frequency/pf/temp), threshold parsing for flat/nested/array/`{value}` shapes **and the real MAIN-PLAT payload**, registry permission filtering/nav grouping/path matching/auto-discovery, LiveSocket (lazy connect, ref-counting, no-flap re-subscribe, back-off 1/2/4 s + cap + jitter, resubscribe on reconnect, 4401 flow, disconnect, ping, batch expansion, control frames, denied channels, notify throttling), `useLive` hook, HTTP interceptor (refresh+retry, no loop, error envelope), auth store (login/failure/rollback/single-flight/bootstrap/logout), guards (403/RequireAuth/Home/NotFound), GlobalSearch (debounce, `/assets/search` shape, consumer hits, deep link, error/empty states), `usePagedQuery` (`sort=[-]field`, 1-based page), shared components (StatCard/StatusChip/DataClassBadge/ConfirmDialog/AssetLink/JsonViewer).
* Browser (built-in pane, tabId `seed`), against the **dev mock**: bad login shows error; good login -> `/system`; reconnect after forced socket drop (new "Connected since", re-subscribed, alert delivered); 4401 close -> token refreshed -> reconnected -> alert delivered; bell badge + popover; dark theme persisted; reload restores session; invalid stored token -> login; UI-kit page: ECharts canvas, Leaflet map (12 tiles loaded), React Flow (2 nodes/1 edge), DataGrid paging + sorting, ConfirmDialog gating, custom time-range validation + UTC conversion; mobile 375 px: hamburger/drawer nav works, no page-level horizontal scroll, tables scroll, search 187 px.
* Browser against the **real backend (:8000)** (tabId `seed`, screenshots taken): invalid stored token -> login; login as `operator`; System Status in **dark and light** shows version 0.1.0, DB connected, PostGIS/TimescaleDB "not installed (plain-table fallback)", WS hub stats, 22 permissions, thresholds "Loaded from /settings/thresholds", WS `hello` (`throttle 2 Hz · 7 channels offered`), 0 data frames (control frames not counted); sign-out clears tokens and returns to the login page (light + dark checked); session restored after reload.
* Real-backend protocol probes (scripts, not UI): login/refresh/me/logout/health/thresholds/assets/search; WS valid token (hello, subscribed, pong, unsubscribed) and invalid token (close 4401).

## 4. Known gaps / deviations (blunt)
* `scripts/link-node-modules.ps1` cannot run on this machine ("Cannot dot-source ... different language mode") — junction created inline instead; the script should be rewritten without param-block features or documented.
* Mobile (375 px) evidence is **DOM measurements**, not a faithful screenshot: with viewport emulation the pane's captures were cropped/scaled (form measured 24→352 px inside a 376 px viewport, no horizontal overflow, drawer opens/navigates/closes, tables scroll, search 187 px). While the pane was hidden, captures were blank/partial; it was reopened later and desktop screenshots (login light/dark, status dark/light) are reliable.
* Live **data frames** (`telemetry`, `alerts`) and `GET /assets` item rows could not be verified against the real backend: its DB had no assets/telemetry/alerts during verification. They were verified against the dev mock + docs only (`OPEN` in docs/05 §7).
* Global-search typing was verified in jsdom (RTL + user-event), not by driving the hidden browser pane (focus semantics).
* Docker/nginx files are untested (no Docker).
* `MISMATCH` items vs the real backend: see docs/05 §7 (`MAIN-FE` block).
* Not built (belongs to other streams): dashboard, GIS, assets, SLD, etc. Notification links to `/assets/:id` 404 until GISDASH registers that route (NotFound page explains).

## 5. Hand-off notes for other streams
* **Add a page:** create `src/modules/<name>/module.ts` exporting a `ModuleDef` (`id, path, title, icon, permission, group, order, nav, timeRange, component: () => import('./Page')`). No shell edit. See `main/frontend/README.md`.
* **Detail routes** (`/assets/:assetId`) use `nav:false`. Call `useBreadcrumbLabel('DT-0042 · Name')` to name the crumb.
* **Paging/sort convention used by `ServerDataGrid`/`usePagedQuery` (matches MAIN-PLAT):** `page` (1-based), `page_size`, `sort=[-]field` (e.g. `sort=-name`). Response `{items,total,page,page_size}`.
* **Heavy components are imported by path** (kept out of the barrel): `@/components/EChart`, `@/components/map/BaseMap`, `@/components/flow/FlowCanvas`. ECharts only via `@/lib/echarts`.
* **Colours:** always use `classifyLoading/Voltage/Frequency` + `STATUS_COLORS` (or `useThresholds()` for server-configured limits). The server also returns a `colors` block in `/settings/thresholds`; the UI currently uses the (identical) built-in palette.
* **Live data:** `useLive('telemetry:FDR-SS01-01', handler)`; frames are `{channel,type,asset_id,asset_type,values,...}`; `telemetry_batch` is expanded to single frames; control frames (`hello/subscribed/unsubscribed/pong`) never reach handlers.
