import type { EChartsOption } from '@/lib/echarts';
import { levelColor } from '../loadflow/helpers';
import type { Band, RmsItem, RmsThresholds } from './api';

export const ASSET_TYPES: { key: string; label: string }[] = [
  { key: 'feeder', label: 'Feeders' }, { key: 'substation', label: 'Substations' }, { key: 'power_transformer', label: 'Power transformers' },
  { key: 'distribution_transformer', label: 'Distribution transformers' }, { key: 'solar_pv', label: 'Solar' }, { key: 'bess', label: 'BESS' }, { key: 'smart_meter', label: 'Smart meters' },
];

export const FIELD_UNITS: Record<string, string> = { v_r: 'V', v_y: 'V', v_b: 'V', v_ll_kv: 'kV', v_pu: 'pu', v_hv_kv: 'kV', i_r: 'A', i_y: 'A', i_b: 'A', i_avg_a: 'A', freq_hz: 'Hz', p_kw: 'kW', q_kvar: 'kVAr', s_kva: 'kVA', pf: '', energy_kwh: 'kWh', energy_kvarh: 'kvarh', demand_kw: 'kW', thd_v_pct: '%', thd_i_pct: '%', loading_pct: '%', temp_c: '°C', tap_pos: '', v_unbalance_pct: '%', i_unbalance_pct: '%' };
export const FIELD_LABELS: Record<string, string> = { v_r: 'Voltage R', v_y: 'Voltage Y', v_b: 'Voltage B', v_ll_kv: 'Line-line voltage', v_pu: 'Voltage', v_hv_kv: 'HV-side voltage', i_r: 'Current R', i_y: 'Current Y', i_b: 'Current B', i_avg_a: 'Current (avg)', freq_hz: 'Frequency', p_kw: 'Active power', q_kvar: 'Reactive power', s_kva: 'Apparent power', pf: 'Power factor', energy_kwh: 'Active energy', energy_kvarh: 'Reactive energy', demand_kw: 'Demand (15 min)', thd_v_pct: 'THD voltage', thd_i_pct: 'THD current', loading_pct: 'Loading', temp_c: 'Oil temperature', tap_pos: 'Tap position', v_unbalance_pct: 'Voltage unbalance', i_unbalance_pct: 'Current unbalance' };

/** Numeric RMS fields only (drops `extra` dicts and booleans that come along in `values`). */
export function numericValues(item: Pick<RmsItem, 'values' | 'derived'>): Record<string, number> {
  const out: Record<string, number> = {};
  for (const [k, v] of Object.entries(item.values ?? {})) if (typeof v === 'number' && Number.isFinite(v)) out[k] = v;
  for (const [k, v] of Object.entries(item.derived ?? {})) if (typeof v === 'number' && Number.isFinite(v) && out[k] === undefined) out[k] = v;
  return out;
}

export function fmtVal(key: string, v: number | null | undefined): string {
  if (v === null || v === undefined || Number.isNaN(v)) return '–';
  const a = Math.abs(v);
  const d = key === 'pf' || key === 'v_pu' ? 3 : key === 'freq_hz' ? 3 : a >= 1000 ? 0 : a >= 100 ? 1 : 2;
  return v.toLocaleString(undefined, { maximumFractionDigits: d, minimumFractionDigits: key === 'pf' || key === 'v_pu' || key === 'freq_hz' ? d : 0 });
}

/** Class colour for a value, or undefined when it is normal (normal values keep the default text colour). */
export const alertColor = (cls: string | undefined): string | undefined => (cls && cls !== 'normal' && cls !== 'unknown' ? levelColor(cls) : undefined);

type GaugeSpec = { min: number; max: number; bands: [number, string][]; unit: string; label: string; digits: number };

/** Gauge definition for a field from the server thresholds (bands as fractions of the range, colours from the palette). */
export function gaugeSpec(field: 'v_pu' | 'loading_pct' | 'pf' | 'freq_hz', th: RmsThresholds): GaugeSpec {
  const c = th.colours;
  if (field === 'v_pu') {
    const [nl, nh] = th.voltage_pu.normal, [wl, wh] = th.voltage_pu.warning;
    const min = Math.min(0.85, wl - 0.02), max = Math.max(1.15, wh + 0.02), r = max - min;
    return { min, max, unit: 'pu', label: 'Voltage', digits: 3, bands: [[(wl - min) / r, c.critical], [(nl - min) / r, c.warning], [(nh - min) / r, c.normal], [(wh - min) / r, c.warning], [1, c.critical]] };
  }
  if (field === 'loading_pct') {
    const { normal_max: a, warning_max: b, high_max: h } = th.loading_pct;
    const max = Math.max(120, h + 20);
    return { min: 0, max, unit: '%', label: 'Loading', digits: 0, bands: [[a / max, c.normal], [b / max, c.warning], [h / max, c.high], [1, c.critical]] };
  }
  if (field === 'pf') {
    const m = th.pf_min;
    return { min: 0.5, max: 1, unit: '', label: 'Power factor', digits: 3, bands: [[(0.8 - 0.5) / 0.5, c.critical], [(m - 0.5) / 0.5, c.warning], [1, c.normal]] };
  }
  const [lo, hi] = th.frequency_hz.normal, [clo, chi] = th.frequency_hz.critical;
  const min = clo - 0.5, max = chi + 0.5, r = max - min;
  return { min, max, unit: 'Hz', label: 'Frequency', digits: 3, bands: [[(clo - min) / r, c.critical], [(lo - min) / r, c.warning], [(hi - min) / r, c.normal], [(chi - min) / r, c.warning], [1, c.critical]] };
}

export function gaugeOption(spec: GaugeSpec, value: number | null | undefined): EChartsOption {
  return {
    series: [{
      type: 'gauge', min: spec.min, max: spec.max, radius: '92%', startAngle: 205, endAngle: -25, splitNumber: 5,
      axisLine: { lineStyle: { width: 12, color: spec.bands } }, pointer: { width: 4, length: '62%' }, progress: { show: false },
      axisTick: { show: false }, splitLine: { length: 8, lineStyle: { width: 1 } }, axisLabel: { distance: 16, fontSize: 9, formatter: (v: number) => (spec.digits ? v.toFixed(spec.digits === 3 ? 2 : spec.digits) : String(Math.round(v))) },
      detail: { valueAnimation: false, fontSize: 18, offsetCenter: [0, '58%'], formatter: (v: number) => (value === null || value === undefined ? '–' : `${v.toFixed(spec.digits)} ${spec.unit}`) },
      title: { offsetCenter: [0, '84%'], fontSize: 11 }, data: [{ value: value ?? spec.min, name: spec.label }],
    }],
  } as EChartsOption;
}

/** Rolling buffer for the live trend (WebSocket frames). Keeps at most `max` samples, drops out-of-order duplicates. */
export interface LiveSample { t: number; v: Record<string, number> }
export function pushSample(buf: LiveSample[], t: number, values: Record<string, unknown>, max = 240): LiveSample[] {
  const v: Record<string, number> = {};
  for (const [k, x] of Object.entries(values)) if (typeof x === 'number' && Number.isFinite(x)) v[k] = x;
  if (buf.length && t <= buf[buf.length - 1].t) return buf;
  const next = [...buf, { t, v }];
  return next.length > max ? next.slice(next.length - max) : next;
}

export function trendOption(points: Record<string, unknown>[], fields: string[], bands: Record<string, Band[]>): EChartsOption {
  const ts = points.map((p) => String(p.ts));
  const first = fields[0];
  return {
    grid: { left: 58, right: fields.length > 1 ? 58 : 24, top: 34, bottom: 56 }, legend: { top: 0 }, tooltip: { trigger: 'axis' },
    dataZoom: [{ type: 'inside' }, { type: 'slider', height: 16, bottom: 8 }],
    xAxis: { type: 'time' },
    yAxis: fields.slice(0, 2).map((f, i) => ({ type: 'value' as const, name: `${FIELD_LABELS[f] ?? f} [${FIELD_UNITS[f] ?? ''}]`, scale: true, splitLine: { show: i === 0 } })),
    series: fields.slice(0, 2).map((f, i) => ({
      name: FIELD_LABELS[f] ?? f, type: 'line' as const, yAxisIndex: i, showSymbol: false, data: points.map((p, j) => [ts[j], p[f] as number | null]),
      ...(f === first && bands[f]?.length ? { markLine: { silent: true, symbol: 'none', label: { formatter: '{b}' }, data: bands[f].map((b) => ({ yAxis: b.value, name: b.label, lineStyle: { color: b.color, type: 'dashed' } })) } } : {}),
    })),
  } as EChartsOption;
}
