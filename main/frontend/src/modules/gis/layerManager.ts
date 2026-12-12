/**
 * Imperative Leaflet renderer for one GIS layer. Features are diffed by id, so refreshes and live WebSocket patches restyle
 * existing Leaflet objects in place (no flicker, no full redraw). Canvas rendering (preferCanvas) keeps 2 000+ markers smooth.
 */
import L from 'leaflet';
import { assetTypeLabel } from '@/components/AssetLink';
import type { Feature, FeatureProps } from './api';
import { CLASS_LABEL, SYMBOL_TYPES, clusterHtml, colorOfClass, fmtValue, lineWeight, pointRadius, shapeFor, svgSymbol } from './mapStyle';

export type LayerMode = 'base' | 'voltage' | 'loading' | 'losses' | 'outages' | 'comms' | 'faults';

export const PANES = {
  halo: 'gisHalo', // overlay halos sit under the base network
  lines: 'gisLines',
  trace: 'gisTrace',
  dots: 'gisDots',
  symbols: 'gisSymbols',
  clusters: 'gisClusters',
} as const;
const PANE_Z: Record<string, number> = { gisHalo: 410, gisLines: 430, gisTrace: 440, gisDots: 450, gisSymbols: 460, gisClusters: 470 };

export function ensurePanes(map: L.Map): void {
  for (const [name, z] of Object.entries(PANE_Z)) {
    if (!map.getPane(name)) map.createPane(name).style.zIndex = String(z);
  }
}

export function modeForLayer(key: string): LayerMode {
  switch (key) {
    case 'voltage_profile':
      return 'voltage';
    case 'loading':
      return 'loading';
    case 'losses':
      return 'losses';
    case 'outages':
      return 'outages';
    case 'comms':
      return 'comms';
    case 'faults':
      return 'faults';
    default:
      return 'base';
  }
}

export interface RenderCtx {
  zoom: number;
  opacity: number;
  palette: Record<string, string>;
  selectedId: string | null;
  onSelect: (f: Feature) => void;
  onCluster: (bbox: [number, number, number, number]) => void;
}

const esc = (s: unknown): string => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c] as string);

export function tooltipHtml(p: FeatureProps): string {
  if (p.cluster) {
    const parts = Object.entries(p.classes ?? {}).map(([k, v]) => `${CLASS_LABEL[k] ?? k}: ${v}`);
    return `<b>${esc(p.name)}</b><br/>${parts.join(' · ')}<br/><i>click to zoom in</i>`;
  }
  const lines = [`<b>${esc(p.name)}</b>`, `${esc(p.asset_id)} · ${esc(assetTypeLabel(p.asset_type))}`];
  if (p.position) lines.push(`Position: <b>${p.position}</b>${p.abnormal_position ? ' (abnormal)' : ''}`);
  lines.push(`<span style="color:${p.color}">●</span> ${CLASS_LABEL[p.cls] ?? p.cls}${p.value != null ? ` — ${fmtValue(p.value as number, p.unit)}` : ''}`);
  if (p.loss_kw != null) lines.push(`Loss ${p.loss_kw} kW of ${p.input_kw} kW in (calculated)`);
  if (p.partial) lines.push('<i>partial data — not classified</i>');
  if (p.v_pu != null && p.metric !== 'voltage') lines.push(`V ${(p.v_pu as number).toFixed(3)} pu`);
  if (p.loading_pct != null && p.metric !== 'loading') lines.push(`Loading ${(p.loading_pct as number).toFixed(1)} %`);
  if (p.kind) lines.push(`${esc(p.kind)}${p.message ? ` — ${esc(p.message)}` : ''}`);
  if (p.basis) lines.push(`<small>${esc(p.basis)}</small>`);
  return lines.join('<br/>');
}

interface Entry {
  layer: L.Layer;
  feature: Feature;
  kind: 'cluster' | 'symbol' | 'dot' | 'line' | 'halo-line' | 'ring' | 'x';
  sig: string;
}

const geom = (f: Feature): L.LatLngExpression | L.LatLngExpression[] =>
  f.geometry.type === 'Point'
    ? [f.geometry.coordinates[1], f.geometry.coordinates[0]]
    : (f.geometry.coordinates as [number, number][]).map(([lon, lat]) => [lat, lon] as L.LatLngTuple);

export class FeatureLayerGroup {
  readonly group = L.layerGroup();
  private entries = new Map<string, Entry>();
  private ctx!: RenderCtx;

  constructor(readonly key: string, readonly mode: LayerMode) {}

  has(id: string): boolean {
    return this.entries.has(id);
  }
  get size(): number {
    return this.entries.size;
  }
  ids(): string[] {
    return [...this.entries.keys()];
  }
  featureOf(id: string): Feature | undefined {
    return this.entries.get(id)?.feature;
  }
  layerOf(id: string): L.Layer | undefined {
    return this.entries.get(id)?.layer;
  }

  /** Replace the data set, reusing existing Leaflet objects for features whose id is unchanged. */
  setData(features: Feature[], ctx: RenderCtx): void {
    this.ctx = ctx;
    const next = new Map(features.map((f) => [f.id, f]));
    for (const [id, e] of this.entries) {
      if (!next.has(id)) {
        this.group.removeLayer(e.layer);
        this.entries.delete(id);
      }
    }
    for (const f of features) {
      const cur = this.entries.get(f.id);
      if (!cur) {
        const e = this.create(f);
        if (e) {
          this.entries.set(f.id, e);
          this.group.addLayer(e.layer);
        }
      } else {
        cur.feature = f;
        this.restyle(cur);
      }
    }
  }

  /** Context changed (zoom / opacity / selection) — restyle everything without touching geometry. */
  setContext(ctx: RenderCtx): void {
    const zoomChanged = !this.ctx || this.ctx.zoom !== ctx.zoom;
    const opChanged = !this.ctx || this.ctx.opacity !== ctx.opacity;
    const prevSel = this.ctx?.selectedId ?? null;
    this.ctx = ctx;
    if (zoomChanged || opChanged) for (const e of this.entries.values()) this.restyle(e);
    else if (prevSel !== ctx.selectedId) {
      for (const id of [prevSel, ctx.selectedId]) {
        const e = id ? this.entries.get(id) : undefined;
        if (e) this.restyle(e);
      }
    }
  }

  /** Live patch (WebSocket frame / status poll): merge props for one feature and restyle in place. */
  patch(id: string, partial: Partial<FeatureProps>): boolean {
    const e = this.entries.get(id);
    if (!e || e.feature.properties.cluster) return false;
    const p = e.feature.properties;
    let changed = false;
    for (const [k, v] of Object.entries(partial)) {
      if (p[k] !== v) {
        (p as Record<string, unknown>)[k] = v;
        changed = true;
      }
    }
    if (partial.cls) p.color = colorOfClass(partial.cls, this.ctx.palette);
    if (changed) this.restyle(e);
    return true;
  }

  destroy(): void {
    this.group.clearLayers();
    this.entries.clear();
  }

  // ------------------------------------------------------------ creation
  private create(f: Feature): Entry | null {
    const p = f.properties;
    const ctx = this.ctx;
    const pt = f.geometry.type === 'Point';
    let layer: L.Layer;
    let kind: Entry['kind'];
    if (p.cluster) {
      kind = 'cluster';
      const { html, size } = clusterHtml(p.count ?? 0, p.color);
      layer = L.marker(geom(f) as L.LatLngExpression, {
        icon: L.divIcon({ html, className: 'gis-cluster', iconSize: [size, size] }),
        pane: PANES.clusters,
        keyboard: false,
      });
      layer.on('click', (ev) => {
        L.DomEvent.stopPropagation(ev);
        if (p.bbox) ctx.onCluster(p.bbox);
      });
    } else if (this.mode === 'faults' && pt) {
      kind = 'x';
      layer = L.marker(geom(f) as L.LatLngExpression, { icon: faultIcon(), pane: PANES.clusters, keyboard: false });
    } else if (!pt) {
      kind = this.mode === 'base' ? 'line' : 'halo-line';
      layer = L.polyline(geom(f) as L.LatLngExpression[], {
        pane: kind === 'line' ? PANES.lines : PANES.halo,
        interactive: true,
        lineCap: 'round',
        lineJoin: 'round',
      });
    } else if (this.mode !== 'base') {
      kind = 'ring';
      layer = L.circleMarker(geom(f) as L.LatLngExpression, { pane: PANES.halo, radius: 12, fill: false, interactive: true });
    } else if (SYMBOL_TYPES.has(p.asset_type)) {
      kind = 'symbol';
      layer = L.marker(geom(f) as L.LatLngExpression, { icon: symbolIcon(p, ctx), pane: PANES.symbols, keyboard: false, riseOnHover: true });
    } else {
      kind = 'dot';
      layer = L.circleMarker(geom(f) as L.LatLngExpression, { pane: PANES.dots, radius: 5, weight: 1, interactive: true });
    }
    layer.bindTooltip(() => tooltipHtml(this.entries.get(f.id)?.feature.properties ?? p), { sticky: kind !== 'symbol' && kind !== 'cluster', direction: 'top', opacity: 0.96, className: 'gis-tip' });
    if (kind !== 'cluster') {
      layer.on('click', (ev) => {
        L.DomEvent.stopPropagation(ev);
        ctx.onSelect(this.entries.get(f.id)?.feature ?? f);
      });
    }
    const e: Entry = { layer, feature: f, kind, sig: '' };
    this.restyle(e);
    return e;
  }

  // ------------------------------------------------------------ styling
  private restyle(e: Entry): void {
    const { zoom, opacity, selectedId } = this.ctx;
    const f = e.feature;
    const p = f.properties;
    const color = p.color || colorOfClass(p.cls, this.ctx.palette);
    const sel = selectedId === f.id;
    const dashed = p.cls === 'de_energised' || (p.cls === 'no_comms' && this.mode === 'comms');
    switch (e.kind) {
      case 'line': {
        const l = e.layer as L.Polyline;
        l.setStyle({ color: sel ? '#ffffff' : color, weight: lineWeight(zoom, sel) + (sel ? 0 : 0), opacity: opacity * (p.cls === 'static' ? 0.6 : 0.95), dashArray: dashed ? '8 7' : undefined });
        if (sel) l.bringToFront();
        break;
      }
      case 'halo-line': {
        const l = e.layer as L.Polyline;
        const w = lineWeight(zoom) + (this.mode === 'voltage' ? 5 : 6);
        l.setStyle({ color, weight: w, opacity: opacity * (this.mode === 'voltage' ? 0.9 : 0.5), dashArray: dashed ? '4 8' : undefined });
        break;
      }
      case 'dot': {
        const c = e.layer as L.CircleMarker;
        const muted = p.cls === 'static' || p.cls === 'unknown';
        c.setRadius(pointRadius(p.asset_type, zoom) + (sel ? 3 : 0));
        c.setStyle({ color: sel ? '#ffffff' : '#0b1220', weight: sel ? 3 : 1, fillColor: color, fillOpacity: opacity * (muted ? 0.55 : 0.92), opacity: opacity, dashArray: p.cls === 'de_energised' ? '2 2' : undefined });
        if (sel) c.bringToFront();
        break;
      }
      case 'ring': {
        const c = e.layer as L.CircleMarker;
        const root = p.root === true;
        c.setRadius(pointRadius(p.asset_type, zoom) + (root ? 9 : 6));
        c.setStyle({ color: root ? colorOfClass('critical', this.ctx.palette) : color, weight: root ? 4 : 3, opacity: opacity * 0.9, dashArray: this.mode === 'comms' || this.mode === 'outages' ? '3 4' : undefined });
        this.label(e, c);
        break;
      }
      case 'symbol': {
        const m = e.layer as L.Marker;
        const sig = `${p.cls}|${p.position}|${p.color}|${zoom >= 14 ? 1 : 0}|${sel ? 1 : 0}`;
        if (sig !== e.sig) {
          m.setIcon(symbolIcon(p, this.ctx));
          e.sig = sig;
        }
        m.setOpacity(opacity);
        m.getElement()?.classList.toggle('gis-selected', sel);
        break;
      }
      case 'cluster': {
        const m = e.layer as L.Marker;
        // same cluster id, new members' status/count (data refresh) ⇒ rebuild the badge, otherwise it would show stale colour/count
        const sig = `${p.count}|${p.cls}|${color}`;
        if (sig !== e.sig) {
          const { html, size } = clusterHtml(p.count ?? 0, color);
          m.setIcon(L.divIcon({ html, className: 'gis-cluster', iconSize: [size, size] }));
          e.sig = sig;
        }
        m.setOpacity(Math.max(0.5, opacity));
        break;
      }
      case 'x':
        (e.layer as L.Marker).setOpacity(opacity);
        break;
    }
    if (e.kind === 'halo-line' || e.kind === 'ring') this.label(e, e.layer);
  }

  private label(e: Entry, layer: L.Layer): void {
    const p = e.feature.properties;
    const show = !!p.label && (p.cls !== 'normal' || this.ctx.zoom >= 14) && this.ctx.opacity > 0.05;
    const bound = (layer as unknown as { _gisLabel?: boolean })._gisLabel;
    if (show && !bound) {
      layer.bindTooltip(String(p.label), { permanent: true, direction: 'right', offset: [8, 0], className: 'gis-label', opacity: 0.95 });
      (layer as unknown as { _gisLabel?: boolean })._gisLabel = true;
    }
    // (permanent label replaces the hover tooltip for ring/halo features; hovering still shows details through the panel)
  }
}

function symbolIcon(p: FeatureProps, ctx: RenderCtx): L.DivIcon {
  const size = Math.round(pointRadius(p.asset_type, ctx.zoom) * 2 + 8);
  const open = p.position === 'open';
  const sel = ctx.selectedId === p.asset_id;
  const svg = svgSymbol(shapeFor(p.asset_type), p.color || colorOfClass(p.cls, ctx.palette), size, { open, de: p.cls === 'de_energised' });
  return L.divIcon({ html: svg, className: `gis-symbol${sel ? ' gis-selected' : ''}`, iconSize: [size, size], iconAnchor: [size / 2, size / 2] });
}

function faultIcon(): L.DivIcon {
  const svg =
    '<svg xmlns="http://www.w3.org/2000/svg" width="26" height="26" viewBox="0 0 26 26" aria-hidden="true"><circle cx="13" cy="13" r="11" fill="#d64545" stroke="#fff" stroke-width="2"/><path d="M8 8l10 10M18 8L8 18" stroke="#fff" stroke-width="3" stroke-linecap="round"/></svg>';
  return L.divIcon({ html: svg, className: 'gis-fault', iconSize: [26, 26], iconAnchor: [13, 13] });
}
