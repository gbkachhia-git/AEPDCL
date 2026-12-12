/** Pure styling / classification helpers for the GIS (no Leaflet, no React) — unit-tested in mapStyle.test.ts. */
import type { StatusLevel } from '@/lib/status';
import type { Cls, Metric } from './api';

export const CLASS_ORDER: Cls[] = ['unknown', 'static', 'normal', 'no_comms', 'warning', 'high', 'critical', 'de_energised'];
const RANK: Record<string, number> = Object.fromEntries(CLASS_ORDER.map((c, i) => [c, i]));

/** Fallback palette (docs/05 §5); the server sends the authoritative colours with every feature. */
export const FALLBACK_COLORS: Record<string, string> = {
  normal: '#2e9e5b',
  warning: '#e6c229',
  high: '#f08a24',
  critical: '#d64545',
  no_comms: '#8b95a1',
  de_energised: '#4b5563',
  static: '#94a3b8',
  unknown: '#94a3b8',
};

export const CLASS_LABEL: Record<string, string> = {
  normal: 'Normal',
  warning: 'Warning',
  high: 'High',
  critical: 'Critical',
  no_comms: 'No communication',
  de_energised: 'De-energised',
  static: 'No telemetry',
  unknown: 'Unknown',
};

export const colorOfClass = (cls: string | null | undefined, palette: Record<string, string> = FALLBACK_COLORS): string => palette[cls ?? ''] ?? FALLBACK_COLORS.unknown;

export function worstClass(classes: Iterable<Cls>): Cls {
  let best: Cls = 'unknown';
  for (const c of classes) if ((RANK[c] ?? 0) > RANK[best]) best = c;
  return best;
}

/** Shell status levels (`nocomms`, `deenergised`) → server classes. */
export function levelToCls(level: StatusLevel): Cls {
  if (level === 'nocomms') return 'no_comms';
  if (level === 'deenergised') return 'de_energised';
  return level;
}

export const TELEMETRY_TYPES = new Set(['substation', 'power_transformer', 'feeder', 'distribution_transformer', 'smart_meter', 'solar_pv', 'bess', 'wind', 'other_der']);

type Classify = {
  loading: (v: number | null | undefined) => StatusLevel;
  voltage: (v: number | null | undefined) => StatusLevel;
};

/**
 * Class of a *live* WebSocket telemetry frame for the selected colour-by metric (same rules as the server's `derive`,
 * using the thresholds the shell loaded from /settings/thresholds). Returns null when the frame cannot decide
 * (no relevant values, non-telemetry asset, or a metric that is computed server-side such as losses).
 */
export function liveClass(
  assetType: string,
  metric: Metric,
  values: Record<string, unknown> | null | undefined,
  classify: Classify,
): { cls: Cls; value: number | null } | null {
  if (!values || !TELEMETRY_TYPES.has(assetType)) return null;
  const num = (k: string): number | null => (typeof values[k] === 'number' && Number.isFinite(values[k] as number) ? (values[k] as number) : null);
  if (values.supply_ok === false) return { cls: 'de_energised', value: null };
  const loading = num('loading_pct');
  const v = num('v_pu');
  switch (metric) {
    case 'loading':
      return loading == null ? null : { cls: levelToCls(classify.loading(loading)), value: loading };
    case 'voltage':
      return v == null ? null : { cls: levelToCls(classify.voltage(v)), value: v };
    case 'comms':
    case 'outage':
      return { cls: 'normal', value: null };
    case 'status': {
      if (loading == null && v == null) return null;
      const l: Cls = loading == null ? 'unknown' : levelToCls(classify.loading(loading));
      const vv: Cls = v == null ? 'unknown' : levelToCls(classify.voltage(v));
      const w = worstClass([l, vv]);
      return { cls: w === 'unknown' ? 'normal' : w, value: loading };
    }
    default:
      return null; // losses: calculated server-side from several assets
  }
}

// ---------------------------------------------------------------- geometry sizing
const BASE_RADIUS: Record<string, number> = {
  distribution_transformer: 6,
  smart_meter: 3.2,
  consumer: 3,
  power_transformer: 6,
  capacitor_bank: 5,
  busbar: 4,
  grid_source: 5,
  substation: 10,
  solar_pv: 8,
  bess: 8,
  wind: 8,
  other_der: 7,
  switch: 6,
  isolator: 5,
  circuit_breaker: 6,
};

/** Marker radius in px: grows gently with zoom, never below 2 px. */
export function pointRadius(assetType: string, zoom: number): number {
  const base = BASE_RADIUS[assetType] ?? 5;
  const k = zoom <= 10 ? 0.75 : zoom >= 17 ? 1.5 : 0.75 + ((zoom - 10) / 7) * 0.75;
  return Math.max(2, Math.round(base * k * 10) / 10);
}

export function lineWeight(zoom: number, selected = false): number {
  const w = zoom <= 9 ? 3 : zoom >= 15 ? 5 : 3 + ((zoom - 9) / 6) * 2;
  return selected ? w + 3 : w;
}

/** Marker shapes drawn as inline SVG (DivIcon). High-volume types (DT, meters, consumers) use canvas circle markers instead. */
export type Shape = 'square' | 'diamond' | 'triangle' | 'battery' | 'bars' | 'dot';
export const SYMBOL_TYPES = new Set(['substation', 'solar_pv', 'bess', 'wind', 'other_der', 'switch', 'isolator', 'circuit_breaker']);

export function shapeFor(assetType: string): Shape {
  switch (assetType) {
    case 'substation':
      return 'square';
    case 'solar_pv':
    case 'wind':
    case 'other_der':
      return 'triangle';
    case 'bess':
      return 'battery';
    case 'switch':
      return 'diamond';
    case 'isolator':
      return 'bars';
    case 'circuit_breaker':
      return 'square';
    default:
      return 'dot';
  }
}

/** Inline SVG for a symbol. `open` switchgear is drawn hollow (outline only); `de` adds a dashed ring. */
export function svgSymbol(shape: Shape, color: string, size: number, opts: { open?: boolean; de?: boolean; stroke?: string } = {}): string {
  const s = size;
  const stroke = opts.stroke ?? '#0b1220';
  const fill = opts.open ? 'rgba(255,255,255,0.9)' : color;
  const sw = 1.6;
  const ring = opts.de ? `<rect x="1" y="1" width="${s - 2}" height="${s - 2}" rx="${s / 2}" fill="none" stroke="${color}" stroke-width="1.5" stroke-dasharray="3 2"/>` : '';
  let body = '';
  const m = s / 2;
  switch (shape) {
    case 'square':
      body = `<rect x="${s * 0.15}" y="${s * 0.15}" width="${s * 0.7}" height="${s * 0.7}" rx="2" fill="${fill}" stroke="${opts.open ? color : stroke}" stroke-width="${sw}"/>`;
      break;
    case 'diamond':
      body = `<polygon points="${m},${s * 0.1} ${s * 0.9},${m} ${m},${s * 0.9} ${s * 0.1},${m}" fill="${fill}" stroke="${opts.open ? color : stroke}" stroke-width="${sw}"/>`;
      break;
    case 'triangle':
      body = `<polygon points="${m},${s * 0.1} ${s * 0.92},${s * 0.88} ${s * 0.08},${s * 0.88}" fill="${fill}" stroke="${stroke}" stroke-width="${sw}"/>`;
      break;
    case 'battery':
      body = `<rect x="${s * 0.1}" y="${s * 0.28}" width="${s * 0.72}" height="${s * 0.44}" rx="2" fill="${fill}" stroke="${stroke}" stroke-width="${sw}"/><rect x="${s * 0.82}" y="${s * 0.4}" width="${s * 0.1}" height="${s * 0.2}" fill="${stroke}"/>`;
      break;
    case 'bars':
      body = `<rect x="${s * 0.3}" y="${s * 0.1}" width="${s * 0.14}" height="${s * 0.8}" fill="${fill}" stroke="${stroke}" stroke-width="1"/><rect x="${s * 0.56}" y="${s * 0.1}" width="${s * 0.14}" height="${s * 0.8}" fill="${fill}" stroke="${stroke}" stroke-width="1"/>`;
      break;
    default:
      body = `<circle cx="${m}" cy="${m}" r="${s * 0.34}" fill="${fill}" stroke="${stroke}" stroke-width="${sw}"/>`;
  }
  return `<svg xmlns="http://www.w3.org/2000/svg" width="${s}" height="${s}" viewBox="0 0 ${s} ${s}" aria-hidden="true">${ring}${body}</svg>`;
}

/** Cluster badge HTML: a coloured disc with the member count; size grows with the count. */
export function clusterHtml(count: number, color: string): { html: string; size: number } {
  const size = count < 10 ? 28 : count < 100 ? 34 : count < 1000 ? 42 : 50;
  const textColor = color === '#e6c229' ? '#1f2937' : '#fff';
  const label = count >= 10000 ? `${Math.round(count / 1000)}k` : String(count);
  return {
    size,
    html: `<div style="width:${size}px;height:${size}px;border-radius:50%;background:${color};border:3px solid rgba(255,255,255,.85);box-shadow:0 0 0 2px ${color}55;color:${textColor};font:600 ${size > 34 ? 13 : 12}px/${size - 6}px Inter,system-ui,sans-serif;text-align:center">${label}</div>`,
  };
}

/** Which map layer draws a given asset type (used to switch the right layer on when an asset is selected from search / a link). */
export function layerForAssetType(assetType: string): string | null {
  switch (assetType) {
    case 'substation':
    case 'power_transformer':
    case 'capacitor_bank':
      return 'substations';
    case 'feeder':
      return 'feeders';
    case 'distribution_transformer':
      return 'distribution_transformers';
    case 'switch':
    case 'isolator':
      return 'switches';
    case 'circuit_breaker':
      return 'circuit_breakers';
    case 'smart_meter':
      return 'smart_meters';
    case 'consumer':
      return 'consumers';
    case 'solar_pv':
      return 'solar';
    case 'bess':
    case 'wind':
    case 'other_der':
      return 'other_der';
    default:
      return null;
  }
}

export function fmtValue(value: number | null | undefined, unit: string | null | undefined): string {
  if (value == null || Number.isNaN(value)) return '—';
  const d = unit === 'pu' ? 3 : unit === '%' ? 1 : 1;
  return `${value.toFixed(d)}${unit ? (unit === '%' ? ' %' : ` ${unit}`) : ''}`;
}

export function bboxPad(b: [number, number, number, number], f: number): [number, number, number, number] {
  const dx = (b[2] - b[0]) * f;
  const dy = (b[3] - b[1]) * f;
  return [b[0] - dx, b[1] - dy, b[2] + dx, b[3] + dy];
}

export function bboxContains(outer: [number, number, number, number], inner: [number, number, number, number]): boolean {
  return outer[0] <= inner[0] && outer[1] <= inner[1] && outer[2] >= inner[2] && outer[3] >= inner[3];
}

export const bboxParam = (b: [number, number, number, number]): string => b.map((v) => v.toFixed(5)).join(',');
