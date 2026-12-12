import L from 'leaflet';
import { useEffect, useMemo, useRef } from 'react';
import { useMap } from 'react-leaflet';
import type { Feature, FeatureCollection, FeatureProps, LayerDef, Metric, TraceResponse } from './api';
import { useGis } from './gisStore';
import { REFRESH_FEATURES_MS, useLayerFeatures, type Viewport } from './hooks';
import { FeatureLayerGroup, PANES, ensurePanes, modeForLayer, type RenderCtx } from './layerManager';
import { FALLBACK_COLORS } from './mapStyle';

// ---------------------------------------------------------------- live registry (WebSocket + status polling patch through this)
const registry = new Set<FeatureLayerGroup>();

/** Patch one asset's live properties in every *base* layer that currently shows it. Returns true when something was updated. */
export function patchAsset(id: string, partial: Partial<FeatureProps>): boolean {
  let any = false;
  for (const g of registry) if (g.mode === 'base' && g.patch(id, partial)) any = true;
  return any;
}

export function findFeature(id: string): Feature | undefined {
  for (const g of registry) {
    const f = g.featureOf(id);
    if (f) return f;
  }
  return undefined;
}

// ---------------------------------------------------------------- map bootstrap: panes, scale bar, coordinate read-out
export function MapSetup({ onReady }: { onReady: (m: L.Map) => void }) {
  const map = useMap();
  useEffect(() => {
    ensurePanes(map);
    map.zoomControl?.setPosition('bottomright'); // top-left is taken by the layer panel
    const scale = L.control.scale({ position: 'bottomright', imperial: false }).addTo(map);
    const Coords = L.Control.extend({
      onAdd() {
        const div = L.DomUtil.create('div', 'leaflet-bar gis-coords');
        div.style.cssText = 'background:rgba(15,23,42,.82);color:#fff;padding:4px 8px;border-radius:6px;pointer-events:none';
        div.textContent = 'lat –, lon –';
        map.on('mousemove', (e: L.LeafletMouseEvent) => (div.textContent = `${e.latlng.lat.toFixed(5)}, ${e.latlng.lng.toFixed(5)}  ·  z${map.getZoom()}`));
        return div;
      },
    });
    const coords = new Coords({ position: 'bottomright' }).addTo(map);
    onReady(map);
    return () => {
      scale.remove();
      coords.remove();
    };
  }, [map, onReady]);
  return null;
}

// ---------------------------------------------------------------- one layer
interface LayerProps {
  def: LayerDef;
  vp: Viewport | null;
  metric: Metric;
  palette: Record<string, string>;
  opacity: number;
  selectedId: string | null;
  onSelect: (f: Feature) => void;
  onData?: (key: string, fc: FeatureCollection | undefined, fetching: boolean) => void;
}

export function GisLayer({ def, vp, metric, palette, opacity, selectedId, onSelect, onData }: LayerProps) {
  const map = useMap();
  const q = useLayerFeatures(def, true, vp, metric);
  const mgr = useMemo(() => new FeatureLayerGroup(def.key, modeForLayer(def.key)), [def.key]);
  const ctxRef = useRef<RenderCtx | null>(null);

  const ctx = useMemo<RenderCtx>(
    () => ({
      zoom: vp?.zoom ?? 12,
      opacity,
      palette: { ...FALLBACK_COLORS, ...palette },
      selectedId,
      onSelect,
      onCluster: (b) => map.fitBounds([[b[1], b[0]], [b[3], b[2]]], { padding: [60, 60], maxZoom: 19 }),
    }),
    [vp?.zoom, opacity, palette, selectedId, onSelect, map],
  );
  ctxRef.current = ctx;

  // attach / detach
  useEffect(() => {
    mgr.group.addTo(map);
    registry.add(mgr);
    return () => {
      registry.delete(mgr);
      map.removeLayer(mgr.group);
      mgr.destroy();
    };
  }, [map, mgr]);

  // data
  useEffect(() => {
    if (q.data && ctxRef.current && !q.data.below_min_zoom) mgr.setData(q.data.features, ctxRef.current);
    else if (q.data?.below_min_zoom && ctxRef.current) mgr.setData([], ctxRef.current);
  }, [q.data, mgr]);

  // zoom / opacity / selection
  useEffect(() => {
    mgr.setContext(ctx);
  }, [ctx, mgr]);

  useEffect(() => {
    onData?.(def.key, q.data, q.isFetching);
  }, [q.data, q.isFetching, def.key, onData]);
  return null;
}

// ---------------------------------------------------------------- supply path highlight (upstream blue, downstream violet)
export const TRACE_COLORS = { up: '#2563eb', down: '#9333ea', root: '#ffffff' };

export function TraceLayer({ trace, feederGeom }: { trace: TraceResponse | undefined; feederGeom: Map<string, [number, number][]> }) {
  const map = useMap();
  useEffect(() => {
    if (!trace) return;
    ensurePanes(map);
    const g = L.layerGroup();
    const addEdges = (edges: TraceResponse['upstream']['edges'], color: string) => {
      for (const e of edges) {
        L.polyline(
          e.coords.map(([lon, lat]) => [lat, lon] as L.LatLngTuple),
          { pane: PANES.trace, color, weight: 4, opacity: 0.9, dashArray: e.state === 'open' ? '6 6' : undefined, interactive: false },
        ).addTo(g);
      }
    };
    addEdges(trace.upstream.edges, TRACE_COLORS.up);
    addEdges(trace.downstream.edges, TRACE_COLORS.down);
    // feeders in the path are highlighted along their real route
    for (const fid of trace.feeder_ids) {
      const coords = feederGeom.get(fid);
      if (coords) {
        const isUp = trace.upstream.nodes.some((n) => n.asset_id === fid);
        L.polyline(coords.map(([lon, lat]) => [lat, lon] as L.LatLngTuple), { pane: PANES.trace, color: isUp ? TRACE_COLORS.up : TRACE_COLORS.down, weight: 7, opacity: 0.55, interactive: false }).addTo(g);
      }
    }
    const dot = (lat: number | null, lon: number | null, color: string, r: number) => {
      if (lat != null && lon != null) L.circleMarker([lat, lon], { pane: PANES.trace, radius: r, color, weight: 2, fillColor: color, fillOpacity: 0.35, interactive: false }).addTo(g);
    };
    trace.upstream.nodes.forEach((n) => dot(n.lat, n.lon, TRACE_COLORS.up, 6));
    trace.downstream.nodes.forEach((n) => dot(n.lat, n.lon, TRACE_COLORS.down, 6));
    dot(trace.asset.lat, trace.asset.lon, '#ffffff', 11);
    g.addTo(map);
    return () => {
      map.removeLayer(g);
    };
  }, [map, trace, feederGeom]);
  return null;
}

// ---------------------------------------------------------------- fly to a search result / deep link
export function FlyController() {
  const map = useMap();
  const flyTo = useGis((s) => s.flyTo);
  useEffect(() => {
    if (!flyTo) return;
    if (flyTo.bbox) {
      const b = flyTo.bbox;
      map.flyToBounds([[b[1], b[0]], [b[3], b[2]]], { padding: [60, 60], maxZoom: 17, duration: 0.8 });
    } else {
      map.flyTo([flyTo.lat, flyTo.lon], flyTo.zoom ?? 16, { duration: 0.8 });
    }
  }, [flyTo, map]);
  return null;
}

export const REFRESH_HINT_S = REFRESH_FEATURES_MS / 1000;
