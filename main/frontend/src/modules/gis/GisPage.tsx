import FitScreenIcon from '@mui/icons-material/FitScreen';
import { Alert, Box, Chip, IconButton, Paper, Stack, Tooltip } from '@mui/material';
import type L from 'leaflet';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { AssetDetailPanel } from '@/components/asset/AssetDetailPanel';
import { BaseMap, DEFAULT_MAP_CENTER } from '@/components/map/BaseMap';
import { ErrorState, LoadingState } from '@/components/States';
import { useApiQuery } from '@/hooks/useApi';
import { useLive } from '@/hooks/useLive';
import { useThresholds } from '@/hooks/useThresholds';
import { api } from '@/lib/http';
import { AttentionChips } from './AttentionChips';
import type { AttentionItem, Feature, FeatureProps, PanelData, SearchItem } from './api';
import './gis.css';
import { useGis } from './gisStore';
import { useLayerCatalog, useStatusMap, useTrace, useViewport } from './hooks';
import { Legend } from './Legend';
import { LayerPanel } from './LayerPanel';
import { FlyController, GisLayer, MapSetup, TraceLayer, findFeature, patchAsset } from './MapParts';
import { layerForAssetType, liveClass } from './mapStyle';
import { SearchBox } from './SearchBox';

const PANEL_W = 300;
const DRAWER_W = 408;

export default function GisPage() {
  const catalog = useLayerCatalog();
  const { thresholds: _t, classify } = useThresholds();
  const gis = useGis();
  const { visible, opacity, colourBy, selectedId, select, fly, showTrace, setShowTrace, layerPanelOpen, initLayers, setGroupVisible } = gis;
  const [map, setMap] = useState<L.Map | null>(null);
  const vp = useViewport(map);
  const [params, setParams] = useSearchParams();
  const [shown, setShown] = useState<Record<string, { n: number; busy: boolean }>>({});
  const extent = useApiQuery<{ bbox: [number, number, number, number] | null; count: number }>('/gis/extent', undefined, { staleTime: 120_000 });

  const palette = catalog.data?.colors ?? {};
  useEffect(() => {
    if (catalog.data) initLayers(catalog.data.layers);
  }, [catalog.data, initLayers]);

  // ---------------------------------------------------------------- initial view: fit the whole network (unless deep-linked)
  const fitted = useRef(false);
  const fitAll = useCallback(() => {
    const b = extent.data?.bbox;
    if (map && b) map.fitBounds([[b[1], b[0]], [b[3], b[2]]], { padding: [40, 40] });
  }, [map, extent.data?.bbox]);
  useEffect(() => {
    if (!fitted.current && map && extent.data?.bbox && !params.get('select')) {
      fitted.current = true;
      fitAll();
    }
  }, [map, extent.data?.bbox, fitAll, params]);

  // ---------------------------------------------------------------- selection helpers
  const focusAsset = useCallback(
    (assetId: string, assetType: string | null | undefined, lat?: number | null, lon?: number | null, opts: { zoom?: number; bbox?: [number, number, number, number] | null } = {}) => {
      const layer = assetType ? layerForAssetType(assetType) : null;
      if (layer && !useGis.getState().visible[layer]) setGroupVisible([layer], true);
      select(assetId);
      if (opts.bbox) fly({ lat: lat ?? 0, lon: lon ?? 0, bbox: opts.bbox });
      else if (lat != null && lon != null) fly({ lat, lon, zoom: opts.zoom ?? 16 });
    },
    [select, fly, setGroupVisible],
  );

  const onSelectFeature = useCallback(
    (f: Feature) => {
      if (f.properties.cluster) return;
      select(f.properties.asset_id);
    },
    [select],
  );

  const pickSearch = (item: SearchItem) => {
    if (item.kind === 'org_unit') {
      if (item.bbox && item.lat != null && item.lon != null) fly({ lat: item.lat, lon: item.lon, bbox: item.bbox });
      return;
    }
    if (item.asset_id) focusAsset(item.asset_id, item.asset_type, item.lat, item.lon, { zoom: item.zoom ?? 16, bbox: item.geometry_type === 'LineString' ? item.bbox : null });
  };
  const pickAttention = (i: AttentionItem) => focusAsset(i.asset_id, i.asset_type, i.lat, i.lon, { zoom: i.asset_type === 'feeder' ? 14 : 16 });

  // ---------------------------------------------------------------- deep link  /gis?select=DT-0042
  // The deep-link intent is captured ONCE at mount: the URL-sync effect below runs before the map/catalog are ready and
  // must not strip `?select=` before the deep link has been applied.
  const pendingLink = useRef<string | null>(params.get('select'));
  useEffect(() => {
    const sel = pendingLink.current;
    if (!sel || !catalog.data || !map) return;
    pendingLink.current = null;
    api
      .get<PanelData>(`/gis/asset/${encodeURIComponent(sel)}/panel`)
      .then((r) => focusAsset(r.data.asset_id, r.data.asset_type, r.data.lat, r.data.lon, { zoom: r.data.asset_type === 'feeder' ? 14 : 17 }))
      .catch(() => select(sel));
  }, [catalog.data, map, focusAsset, select]);
  useEffect(() => {
    // keep the URL shareable (selection ⇄ ?select=)
    if (pendingLink.current) return;
    const cur = params.get('select');
    if (selectedId && cur !== selectedId) setParams((p) => { p.set('select', selectedId); return p; }, { replace: true });
    else if (!selectedId && cur) setParams((p) => { p.delete('select'); return p; }, { replace: true });
  }, [selectedId, params, setParams]);

  // ---------------------------------------------------------------- live updates: status poll + WebSocket frames patch styles in place
  const defs = useMemo(() => (catalog.data?.layers ?? []).filter((l) => visible[l.key] && (vp?.zoom ?? 12) >= l.min_zoom), [catalog.data, visible, vp?.zoom]);
  const statusTypes = useMemo(() => [...new Set(defs.filter((d) => d.kind === 'asset').flatMap((d) => [...d.types, ...d.detail_types]))], [defs]);
  const status = useStatusMap(colourBy, statusTypes, statusTypes.length > 0);
  useEffect(() => {
    const s = status.data;
    if (!s || s.metric !== colourBy) return;
    for (const [id, it] of Object.entries(s.items)) {
      patchAsset(id, { cls: it.c, status_class: it.sc, value: it.v, comm: it.m, de: it.de, loading_pct: it.l, v_pu: it.u, p_kw: it.p, position: it.pos, ts: it.t });
    }
  }, [status.data, colourBy]);

  const pending = useRef(new Map<string, Partial<FeatureProps>>());
  const metricRef = useRef(colourBy);
  metricRef.current = colourBy;
  const classifyRef = useRef(classify);
  classifyRef.current = classify;
  const live = useLive('telemetry', (f) => {
    const items = (f.type === 'telemetry_batch' ? (f.items as Record<string, unknown>[]) : [f]) as Record<string, unknown>[];
    for (const it of items) {
      const id = it.asset_id as string | undefined;
      const values = it.values as Record<string, unknown> | undefined;
      if (!id || !values) continue;
      const atype = (it.asset_type as string | undefined) ?? findFeature(id)?.properties.asset_type;
      if (!atype) continue;
      const r = liveClass(atype, metricRef.current, values, classifyRef.current);
      if (!r) continue;
      const num = (k: string) => (typeof values[k] === 'number' ? (values[k] as number) : undefined);
      const patch: Partial<FeatureProps> = { cls: r.cls, value: r.value, comm: 'ok', de: r.cls === 'de_energised', ts: (it.ts as string) ?? null };
      const l = num('loading_pct'), v = num('v_pu'), p = num('p_kw');
      if (l !== undefined) patch.loading_pct = l;
      if (v !== undefined) patch.v_pu = v;
      if (p !== undefined) patch.p_kw = p;
      pending.current.set(id, patch);
    }
  });
  useEffect(() => {
    const t = window.setInterval(() => {
      if (!pending.current.size) return;
      for (const [id, p] of pending.current) patchAsset(id, p);
      pending.current.clear();
    }, 600);
    return () => window.clearInterval(t);
  }, []);

  // ---------------------------------------------------------------- supply path
  const trace = useTrace(selectedId, showTrace);
  const feederGeom = useMemo(() => {
    const m = new Map<string, [number, number][]>();
    for (const fid of trace.data?.feeder_ids ?? []) {
      const g = findFeature(fid)?.geometry;
      if (g && g.type === 'LineString') m.set(fid, g.coordinates);
    }
    return m;
  }, [trace.data]);

  const onData = useCallback((key: string, fc: { returned?: number; features?: unknown[] } | undefined, busy: boolean) => {
    const n = fc?.features?.length ?? 0;
    setShown((prev) => (prev[key]?.n === n && prev[key]?.busy === busy ? prev : { ...prev, [key]: { n, busy } }));
  }, []);

  if (catalog.isLoading) return <LoadingState message="Loading map layers…" minHeight={400} />;
  if (catalog.isError || !catalog.data) return <ErrorState error={catalog.error} title="Could not load the GIS layer catalog" onRetry={() => catalog.refetch()} />;
  const empty = catalog.data.total_assets === 0;
  const left = layerPanelOpen ? PANEL_W + 24 : 64;

  return (
    <Box
      className={selectedId ? 'gis-drawer-open' : undefined}
      sx={{ position: 'relative', height: 'calc(100vh - 140px)', minHeight: 520 }}
      data-testid="gis-page"
    >
      <BaseMap height="100%" zoom={10} center={DEFAULT_MAP_CENTER}>
        <MapSetup onReady={setMap} />
        <FlyController />
        {defs.map((def) => (
          <GisLayer key={def.key} def={def} vp={vp} metric={colourBy} palette={palette} opacity={opacity} selectedId={selectedId} onSelect={onSelectFeature} onData={onData} />
        ))}
        {showTrace && trace.data && <TraceLayer trace={trace.data} feederGeom={feederGeom} />}
      </BaseMap>

      <LayerPanel catalog={catalog.data} zoom={vp?.zoom ?? 10} shown={shown} />

      <Stack
        direction="row"
        spacing={1}
        alignItems="center"
        flexWrap="wrap"
        useFlexGap
        sx={{ position: 'absolute', top: 12, left, right: selectedId ? DRAWER_W + 24 : 12, zIndex: 1000, pointerEvents: 'none', transition: 'left 150ms ease, right 150ms ease', '& > *': { pointerEvents: 'auto' } }}
      >
        <SearchBox onPick={pickSearch} />
        <AttentionChips palette={palette} onPick={pickAttention} />
        <Box sx={{ flex: 1 }} />
        <Tooltip title={live.status === 'open' ? 'Receiving live telemetry over WebSocket' : 'WebSocket not connected — values refresh by polling every few seconds'}>
          <Chip size="small" label={live.status === 'open' ? 'Live' : 'Polling'} color={live.status === 'open' ? 'success' : 'default'} variant="outlined" sx={{ bgcolor: 'background.paper' }} />
        </Tooltip>
        <Tooltip title="Fit to network">
          <Paper elevation={2}>
            <IconButton size="small" aria-label="Fit to network" onClick={fitAll}>
              <FitScreenIcon fontSize="small" />
            </IconButton>
          </Paper>
        </Tooltip>
      </Stack>

      {empty && (
        <Alert severity="info" sx={{ position: 'absolute', top: 64, left, zIndex: 1000, maxWidth: 520 }}>
          No assets are registered yet. Assets appear here after the Integration Hub syncs the GIS / asset systems.
        </Alert>
      )}

      <Legend catalog={catalog.data} left={left} />

      {selectedId && (
        <Paper elevation={8} sx={{ position: 'absolute', top: 12, right: 12, bottom: 12, width: DRAWER_W, zIndex: 1100, overflowY: 'auto', borderRadius: 2 }} role="complementary" aria-label="Asset details">
          <AssetDetailPanel
            assetId={selectedId}
            onClose={() => select(null)}
            onLocate={(p) => p.lat != null && p.lon != null && fly({ lat: p.lat, lon: p.lon, zoom: 17 })}
            onNavigate={(id) => {
              const f = findFeature(id);
              if (f) {
                const c = f.geometry.type === 'Point' ? f.geometry.coordinates : f.geometry.coordinates[0];
                focusAsset(id, f.properties.asset_type, c[1], c[0], { zoom: f.geometry.type === 'Point' ? 16 : 14 });
              } else select(id);
            }}
            showTrace={showTrace}
            onToggleTrace={setShowTrace}
          />
        </Paper>
      )}
    </Box>
  );
}
