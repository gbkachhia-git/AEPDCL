# DISCOM Grid Intelligence Platform — main UI (`main/frontend`)

React 18 · TypeScript · Vite 6 · MUI v6 (primary) · Tailwind 3 (utilities only, preflight off) · ECharts · Leaflet · React Flow · TanStack Query · Zustand · react-router 6.

## Run
```powershell
npm install                 # node_modules must be a junction outside the Drive tree (see docs/02 §5)
npm run dev                 # http://localhost:3000  — proxies /api, /health, /ws to http://localhost:8000
npm run dev:mock            # same UI against a dev-only mock backend on :8010 (no real backend needed)
npm test                    # Vitest
npm run build               # type-check + production build -> dist/
```
Build-time config: copy `.env.example` → `.env.local` (`VITE_API_BASE`, `VITE_WS_URL`, `VITE_TILE_URL`, `VITE_DEMO_HINTS`, …).
Docker: `Dockerfile` (node build → nginx) + `nginx.conf` (SPA on :3000, proxies `/api/`, `/health`, `/ws/` to `main-backend:8000`).

## Adding a page (slice) — **no shell file is edited**
1. Create `src/modules/<name>/module.ts` (or `.tsx`):
```ts
import MapIcon from '@mui/icons-material/Map';
import type { ModuleDef } from '../types';

export default {
  id: 'gis',                       // unique + stable
  path: '/gis',                    // react-router pattern; detail routes: '/assets/:assetId' with nav:false
  title: 'GIS Map',                // nav + breadcrumb label
  icon: MapIcon,                   // MUI icon COMPONENT (not an element)
  permission: 'gis:read',          // string or string[] (any-of) from docs/05 §2; omit = any signed-in user
  group: 'Network',                // Overview | Network | Analysis | Operations | Integration | AI | Reports | Administration | System
  order: 10,                       // inside the group
  timeRange: true,                 // show the global time-range picker in the top bar on this page
  component: () => import('./GisPage'),   // lazy; default export = the page component
} satisfies ModuleDef;
```
2. `src/modules/registry.ts` discovers it via `import.meta.glob('./*/module.{ts,tsx}')`: route, permission guard (403 page), nav entry, breadcrumb title and lazy loading are all automatic. A module file may also export an **array** of definitions.
3. Page conventions
   * Fetch with `useApiQuery(url, params)` / `usePagedQuery(url, {page,pageSize,sort,params})` / `<ServerDataGrid endpoint=… columns=… />`. Lists follow `{items,total,page,page_size}`; request params `page` (1-based), `page_size`, `sort=[-]field`.
   * Time filter: `const tr = useTimeRange(); timeRangeParams(tr)` → `{range}` or `{range:'custom',from,to}`.
   * Live data: `useLive('telemetry:FDR-SS01-01', (frame) => …)`; channels per docs/05 §4. Frames: `{channel,type,asset_id,asset_type,values,…}`.
   * Colours: `useThresholds()` → `classify.loading(pct)`, `color.voltage(pu)`, … (server-configured limits with defaults). Never hard-code colours/thresholds.
   * Provenance: label values with `<DataClassBadge dataClass="measured|calculated|forecast|ai_inferred|simulator" />`.
   * Links to assets: `<AssetLink asset={{asset_id, asset_type, name}} />`; name a detail breadcrumb with `useBreadcrumbLabel('DT-0042 · Name')`.
   * Heavy components are imported **by path** so they stay out of the main bundle: `@/components/EChart`, `@/components/map/BaseMap`, `@/components/flow/FlowCanvas`; ECharts only via `@/lib/echarts`.
   * Don't wrap a MUI `<Grid container>` directly in a `<Stack>` (Stack zeroes Grid's negative margins → horizontal overflow); use a flex `Box` with `gap`.
   * Tooltips on links/buttons: use `describeChild` so the visible text stays the accessible name.

## Layout of `src/`
`lib/` (http, config, status, thresholds, liveSocket, health, echarts) · `stores/` (auth, ui, timeRange, notifications, breadcrumbs) · `hooks/` · `components/` · `layout/` (shell) · `routes/` (guards) · `modules/` (registry + one folder per page) · `pages/` (Login) · `theme/` · `test/`.

## Dev-only extras
* `mock/` — mock REST+WS backend (never copied into the Docker image).
* `/dev/ui-kit` — component gallery with labelled sample data; registered only in `npm run dev` builds.
