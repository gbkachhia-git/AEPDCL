import { create } from 'zustand';
import { safeStorage } from '@/lib/config';
import type { LayerDef, Metric } from './api';

const KEY = 'discom.gis.view.v1';

interface Persisted {
  visible: Record<string, boolean>;
  opacity: number;
  colourBy: Metric;
  layerPanelOpen: boolean;
  legendOpen: boolean;
  showTrace: boolean;
}

function load(): Partial<Persisted> {
  try {
    const raw = safeStorage.get(KEY);
    return raw ? (JSON.parse(raw) as Partial<Persisted>) : {};
  } catch {
    return {};
  }
}

interface GisState extends Persisted {
  initialised: boolean;
  selectedId: string | null;
  /** Where to fly when the selection came from search / deep link (selection by click needs no fly). */
  flyTo: { lat: number; lon: number; zoom?: number; bbox?: [number, number, number, number]; nonce: number } | null;
  initLayers: (layers: LayerDef[]) => void;
  toggleLayer: (key: string) => void;
  setGroupVisible: (keys: string[], on: boolean) => void;
  setOpacity: (v: number) => void;
  setColourBy: (m: Metric) => void;
  select: (id: string | null) => void;
  fly: (t: { lat: number; lon: number; zoom?: number; bbox?: [number, number, number, number] }) => void;
  setLayerPanelOpen: (v: boolean) => void;
  setLegendOpen: (v: boolean) => void;
  setShowTrace: (v: boolean) => void;
}

const persist = (s: Persisted) => safeStorage.set(KEY, JSON.stringify(s));
const snapshot = (s: GisState): Persisted => ({
  visible: s.visible,
  opacity: s.opacity,
  colourBy: s.colourBy,
  layerPanelOpen: s.layerPanelOpen,
  legendOpen: s.legendOpen,
  showTrace: s.showTrace,
});

let nonce = 0;

export const useGis = create<GisState>()((set, get) => {
  const saved = load();
  const commit = (patch: Partial<GisState>) => {
    set(patch);
    persist(snapshot(get()));
  };
  return {
    visible: saved.visible ?? {},
    opacity: saved.opacity ?? 1,
    colourBy: saved.colourBy ?? 'status',
    layerPanelOpen: saved.layerPanelOpen ?? true,
    // on laptop-width screens the open legend + layer panel hide most of the map; start collapsed there (user choice is persisted)
    legendOpen: saved.legendOpen ?? (typeof window === 'undefined' || window.innerWidth >= 1600),
    showTrace: saved.showTrace ?? true,
    initialised: false,
    selectedId: null,
    flyTo: null,
    initLayers: (layers) => {
      const vis = { ...get().visible };
      for (const l of layers) if (!(l.key in vis)) vis[l.key] = l.default_visible;
      set({ visible: vis, initialised: true });
    },
    toggleLayer: (key) => commit({ visible: { ...get().visible, [key]: !get().visible[key] } }),
    setGroupVisible: (keys, on) => commit({ visible: { ...get().visible, ...Object.fromEntries(keys.map((k) => [k, on])) } }),
    setOpacity: (opacity) => commit({ opacity }),
    setColourBy: (colourBy) => commit({ colourBy }),
    select: (selectedId) => set({ selectedId }),
    fly: (t) => set({ flyTo: { ...t, nonce: ++nonce } }),
    setLayerPanelOpen: (layerPanelOpen) => commit({ layerPanelOpen }),
    setLegendOpen: (legendOpen) => commit({ legendOpen }),
    setShowTrace: (showTrace) => commit({ showTrace }),
  };
});
