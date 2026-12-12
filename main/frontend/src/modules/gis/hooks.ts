import { useQuery } from '@tanstack/react-query';
import type L from 'leaflet';
import { useEffect, useMemo, useRef, useState } from 'react';
import { api } from '@/lib/http';
import type { AttentionResponse, BBox, FeatureCollection, LayerDef, LayersResponse, Metric, SearchItem, StatusResponse, TraceResponse } from './api';
import { bboxContains, bboxPad, bboxParam } from './mapStyle';

export const REFRESH_FEATURES_MS = 15_000;
export const REFRESH_STATUS_MS = 8_000;
export const REFRESH_ATTENTION_MS = 10_000;

export function useLayerCatalog() {
  return useQuery({
    queryKey: ['gis', 'layers'],
    queryFn: ({ signal }) => api.get<LayersResponse>('/gis/layers', { signal }).then((r) => r.data),
    staleTime: 60_000,
  });
}

export interface Viewport {
  bbox: BBox; // padded fetch window
  zoom: number;
  view: BBox; // actual visible bounds
}

/**
 * Tracks the map viewport but only emits a new value when the zoom changes or the view leaves the previously fetched
 * (padded) window — panning inside the padded window never triggers a refetch.
 */
export function useViewport(map: L.Map | null, debounceMs = 250): Viewport | null {
  const [vp, setVp] = useState<Viewport | null>(null);
  const last = useRef<Viewport | null>(null);
  useEffect(() => {
    if (!map) return;
    let timer: number | undefined;
    const compute = () => {
      const b = map.getBounds();
      const view: BBox = [b.getWest(), b.getSouth(), b.getEast(), b.getNorth()];
      const zoom = Math.round(map.getZoom());
      const prev = last.current;
      if (prev && prev.zoom === zoom && bboxContains(prev.bbox, view)) return;
      const next: Viewport = { bbox: bboxPad(view, 0.6), zoom, view };
      last.current = next;
      setVp(next);
    };
    const schedule = () => {
      window.clearTimeout(timer);
      timer = window.setTimeout(compute, debounceMs);
    };
    compute();
    map.on('moveend zoomend', schedule);
    return () => {
      window.clearTimeout(timer);
      map.off('moveend zoomend', schedule);
    };
  }, [map, debounceMs]);
  return vp;
}

export function useLayerFeatures(layer: LayerDef, enabled: boolean, vp: Viewport | null, metric: Metric) {
  const key = vp ? bboxParam(vp.bbox) : 'none';
  return useQuery({
    queryKey: ['gis', 'features', layer.key, vp?.zoom ?? null, key, layer.kind === 'asset' ? metric : (layer.metric ?? metric)],
    queryFn: ({ signal }) =>
      api
        .get<FeatureCollection>('/gis/features', {
          // asset layers are coloured by the user-selected metric; overlays always use their own (server default)
          params: { layer: layer.key, bbox: bboxParam(vp!.bbox), zoom: vp!.zoom, metric: layer.kind === 'asset' ? metric : undefined },
          signal,
        })
        .then((r) => r.data),
    enabled: enabled && !!vp,
    placeholderData: (prev) => prev,
    refetchInterval: REFRESH_FEATURES_MS,
    staleTime: 4_000,
  });
}

export function useStatusMap(metric: Metric, types: string[], enabled: boolean) {
  const typesKey = [...types].sort().join(',');
  return useQuery({
    queryKey: ['gis', 'status', metric, typesKey],
    queryFn: ({ signal }) => api.get<StatusResponse>('/gis/status', { params: { metric, types: typesKey }, signal }).then((r) => r.data),
    enabled: enabled && types.length > 0,
    refetchInterval: REFRESH_STATUS_MS,
    placeholderData: (prev) => prev,
  });
}

export function useAttention() {
  return useQuery({
    queryKey: ['gis', 'attention'],
    queryFn: ({ signal }) => api.get<AttentionResponse>('/gis/attention', { params: { limit: 300 }, signal }).then((r) => r.data),
    refetchInterval: REFRESH_ATTENTION_MS,
    placeholderData: (prev) => prev,
  });
}

export function useTrace(assetId: string | null, enabled: boolean) {
  return useQuery({
    queryKey: ['gis', 'trace', assetId],
    queryFn: ({ signal }) => api.get<TraceResponse>(`/gis/trace/${encodeURIComponent(assetId!)}`, { signal }).then((r) => r.data),
    enabled: enabled && !!assetId,
    staleTime: 15_000,
  });
}

/** Debounced typeahead against /gis/search. */
export function useGisSearch(text: string) {
  const [debounced, setDebounced] = useState(text);
  useEffect(() => {
    const t = window.setTimeout(() => setDebounced(text.trim()), 220);
    return () => window.clearTimeout(t);
  }, [text]);
  const q = useQuery({
    queryKey: ['gis', 'search', debounced],
    queryFn: ({ signal }) => api.get<{ items: SearchItem[] }>('/gis/search', { params: { q: debounced, limit: 12 }, signal }).then((r) => r.data.items),
    enabled: debounced.length >= 1,
    staleTime: 30_000,
  });
  return { ...q, items: useMemo(() => (debounced ? (q.data ?? []) : []), [q.data, debounced]), pending: text.trim() !== debounced };
}
