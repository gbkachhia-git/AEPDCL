# DISCOM Grid Simulator Portal — frontend

Independent web application (port **3001**) used to drive the simulated DISCOM network: start/stop the simulator,
inject abnormal grid scenarios, operate switches, generate/replay history and inspect the integration with the
Grid Intelligence Platform. It only talks to the **Simulator API** (`/api/v1`, `/ws/telemetry`, port 8001) — see
`docs/04_SIMULATOR_API_CONTRACT.md`. It shares no code with the main platform UI.

Stack: React 18 · TypeScript · Vite · MUI v6 (Tailwind utilities for layout only, preflight off) · ECharts · Leaflet ·
TanStack Query · Zustand · React Router. Fonts are bundled (`@fontsource`), nothing is loaded from a CDN.

## Screens

| Route | Purpose |
|---|---|
| `/login` | Separate sign-in (roles `sim_admin`, `sim_operator`, `sim_viewer`) |
| `/` | Dashboard — counts, demand/generation, alarms, outages, sim state + start/pause/resume/stop + speed, main-app link status, live chart (WebSocket) |
| `/network` | Map (Leaflet, layer toggles, switch states) · Hierarchy tree (DISCOM → Region → Zone → Circle → Division → Sub-division → Substation, level labels from the backend names file) · Configuration form (validated) with confirmed **Regenerate** |
| `/telemetry[/:assetId]` | Latest values by asset type, then gauges + live WebSocket trends + history chart for one asset |
| `/scenarios` | Catalogue-driven scenario forms (`/scenarios/catalog`), active scenarios with countdown, pause/resume/stop, effect details |
| `/switching` | Breakers/isolators/switches with state, open/close with dry-run + rule-by-rule validation, alternate paths, log |
| `/history` | Generate 1/7/30/90 d (job progress), coverage, accelerated playback |
| `/integration` | Published topics & counters · **Received insights** per target system (full JSON, receipt id, checksum) · API keys (secret shown once) · receiver fault injection |
| `/events` | Live events and alarms feed with filters and acknowledge |
| `/users` | Portal users (sim_admin only) |

RBAC (UI mirrors the backend rules): `sim_viewer` read-only · `sim_operator` run/scenarios/switching/history/ack/receiver-config ·
`sim_admin` also network config + regenerate, API keys, users. The UI hides or disables what a role cannot do; the backend still enforces it.

## Run

```powershell
# once (node_modules must NOT live in the Google-Drive-synced tree — see docs/02_ARCHITECTURE.md §5)
#   create junction  simulator\frontend\node_modules  ->  %LOCALAPPDATA%\discom-dev\nm\simulator_frontend_root\node_modules
#   (the junction target must itself be a folder named "node_modules": Node resolves junctions to their real path and
#    otherwise cannot find hoisted packages such as std-env / @vitest/utils)
npm install
npm run dev          # http://localhost:3001  (proxies /api and /ws to http://localhost:8001)
npm run build        # tsc --noEmit + vite build  -> dist/
npm test             # vitest (pure helpers)
```

### Developing without the backend (dev-only mock)

```powershell
npm run mock                                            # http://localhost:8011  (login simadmin / Sim@12345)
$env:SIM_API_TARGET="http://localhost:8011"; npm run dev
```
`mock/server.mjs` implements the *shapes* of the contract (toy physics, in-memory state, a working
`receive-insight` receiver with idempotency + checksum, WebSocket stream). It is **not** the simulator and is excluded
from the Docker image.

## Configuration

| Variable | Where | Meaning |
|---|---|---|
| `SIM_API_TARGET` | dev (vite) | Backend for the dev proxy; default `http://localhost:8001` |
| `VITE_TILE_URL` | build | Raster tile URL template for the map; default OpenStreetMap. If unreachable the map shows a blank grid and the network still renders |

## Docker

`Dockerfile` (node build → nginx) + `nginx.conf` (SPA fallback, `/api` and `/ws` proxied to `simulator-backend:8001`, `/healthz`).
Not buildable on the current dev machine (no Docker) — statically reviewed only.

## Design notes

* Status colours come from `src/lib/colors.ts` (docs/05 §5): normal green · warning yellow · high orange · critical red · no-comms grey · de-energised dark grey.
* `src/live/liveStore.ts` holds a single WebSocket, batches frames and flushes to React ≤ 2 Hz, drops out-of-order frames by global `seq`, and keeps a ring buffer only for the watched asset.
* The UI is tolerant of extra/missing optional fields and of list responses given as arrays or `{items: [...]}`.
