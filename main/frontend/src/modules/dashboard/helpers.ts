/** Pure helpers of the dashboard (unit-tested): formatting, drill-down resolution, view layouts, insight selection. */
import type { StatusLevel } from '@/lib/status';
import type { Drilldown, Insight, InsightAction, Kpi, KpiStatus, ViewKey } from './types';

export const VIEW_LABEL: Record<ViewKey, string> = { executive: 'Executive', operational: 'Operational', engineering: 'Engineering' };
export const VIEW_HINT: Record<ViewKey, string> = {
  executive: 'Headline performance, risks and recommended actions',
  operational: 'Live status, alarms, outages and what needs attention now',
  engineering: 'Voltage, loading, losses and forecast analytics',
};

/** KPI ids shown per view and section (the backend always returns all of them; the UI chooses the emphasis). */
export const VIEW_KPIS: Record<ViewKey, { headline: string[]; status: string[] }> = {
  executive: {
    headline: ['active_power_mw', 'generation_mw', 'energy_mwh', 'network_losses_pct', 'peak_demand_mw', 'available_capacity_mva'],
    status: ['active_outages', 'overloaded_transformers', 'active_alarms', 'communication_failures'],
  },
  operational: {
    headline: ['active_power_mw', 'avg_frequency_hz', 'avg_voltage_pu', 'avg_power_factor'],
    status: ['active_outages', 'faulty_feeders', 'overloaded_transformers', 'high_loaded_transformers', 'low_voltage_locations', 'high_voltage_locations',
      'communication_failures', 'active_alarms', 'pending_maintenance'],
  },
  engineering: {
    headline: ['avg_voltage_pu', 'avg_frequency_hz', 'avg_power_factor', 'network_losses_pct', 'available_capacity_mva', 'peak_demand_mw'],
    status: ['overloaded_transformers', 'high_loaded_transformers', 'low_voltage_locations', 'high_voltage_locations'],
  },
};

export const KIND_LABEL: Record<Insight['kind'], string> = {
  predicted_overload: 'Predicted overload',
  abnormal_consumption: 'Abnormal consumption',
  equipment_health: 'Equipment failure risk',
  voltage_prediction: 'Voltage violation prediction',
  loss_hotspot: 'Power-loss hotspot',
  recommendation: 'Recommended action',
};

const VIEW_KINDS: Record<ViewKey, Insight['kind'][]> = {
  executive: ['recommendation', 'predicted_overload', 'equipment_health', 'loss_hotspot', 'voltage_prediction', 'abnormal_consumption'],
  operational: ['recommendation', 'predicted_overload', 'abnormal_consumption'],
  engineering: ['predicted_overload', 'voltage_prediction', 'equipment_health', 'loss_hotspot', 'abnormal_consumption'],
};
const SEV_RANK: Record<string, number> = { critical: 0, high: 1, medium: 2, low: 3, info: 4 };

/** Insights relevant to a view, most severe first, at most `limit`. */
export function insightsForView(items: Insight[], view: ViewKey, limit = 8): Insight[] {
  const kinds = VIEW_KINDS[view];
  return items
    .filter((i) => kinds.includes(i.kind))
    .sort((a, b) => SEV_RANK[a.severity] - SEV_RANK[b.severity] || kinds.indexOf(a.kind) - kinds.indexOf(b.kind) || (b.confidence ?? 0) - (a.confidence ?? 0))
    .slice(0, limit);
}

export const statusToLevel = (s: KpiStatus | undefined): StatusLevel | undefined => (s === 'normal' || s === 'warning' || s === 'critical' ? s : undefined);

// ---------------------------------------------------------------------------------------------- drill-down
export const toQuery = (q: Record<string, string | number | boolean> | undefined | null): string => {
  const p = new URLSearchParams();
  Object.entries(q ?? {}).forEach(([k, v]) => {
    if (v !== null && v !== undefined && v !== '') p.set(k, String(v));
  });
  const s = p.toString();
  return s ? `?${s}` : '';
};

/**
 * Resolve a backend drill-down descriptor to an in-app URL. The first candidate (route, then its fallbacks) that is a
 * registered page wins; `null` when none exists, so the card renders as a plain (non-clickable) tile — never a dead link.
 */
export function resolveDrilldown(d: Drilldown | null | undefined, isRegistered: (path: string) => boolean): string | null {
  if (!d) return null;
  for (const c of [d, ...(d.fallback ?? [])]) {
    if (isRegistered(c.route)) return `${c.route}${toQuery(c.query)}`;
  }
  return null;
}

export const resolveAction = (a: InsightAction, isRegistered: (path: string) => boolean): string | null => {
  const base = a.route.replace(/\/[^/]+$/, '/:assetId');
  if (isRegistered(a.route) || (a.route.startsWith('/assets/') && isRegistered(base))) return `${a.route}${toQuery(a.query)}`;
  return null;
};

// ---------------------------------------------------------------------------------------------- formatting
export function fmtNumber(v: number | string | null | undefined, maxFrac = 2): string {
  if (v === null || v === undefined || v === '') return '—';
  const n = typeof v === 'number' ? v : Number(v);
  if (!Number.isFinite(n)) return String(v);
  return n.toLocaleString(undefined, { maximumFractionDigits: maxFrac, minimumFractionDigits: 0 });
}

export function fmtAge(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined) return '—';
  if (seconds < 90) return `${Math.round(seconds)} s`;
  if (seconds < 5400) return `${Math.round(seconds / 60)} min`;
  if (seconds < 172800) return `${(seconds / 3600).toFixed(1)} h`;
  return `${Math.round(seconds / 86400)} d`;
}

export function fmtTime(ts: string | null | undefined): string {
  if (!ts) return '—';
  const d = new Date(ts);
  return Number.isNaN(d.getTime()) ? '—' : d.toLocaleString([], { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit' });
}

/** One-line caption under a KPI value, built from the backend `detail` (never invented client-side). */
function baseCaption(k: Kpi): string | undefined {
  const d = k.detail ?? {};
  const n = (v: unknown, f = 1) => fmtNumber(v as number, f);
  switch (k.id) {
    case 'distribution_transformers': return d.capacity_mva != null ? `${n(d.capacity_mva)} MVA installed` : undefined;
    case 'der_installations': return d.installed_mw != null ? `${n(d.installed_mw)} MW installed` : undefined;
    case 'network_capacity_mva': return d.power_transformers != null ? `${d.power_transformers} power transformers` : undefined;
    case 'active_power_mw': return d.gross_consumption_mw != null ? `gross consumption ${n(d.gross_consumption_mw)} MW` : undefined;
    case 'generation_mw': return d.solar_pv != null ? `solar ${n(d.solar_pv)} · BESS ${n(d.bess)} MW` : undefined;
    case 'energy_mwh': return d.grid_import_mwh != null ? `grid import ${n(d.grid_import_mwh)} · solar ${n(d.solar_mwh)} MWh` : undefined;
    case 'avg_voltage_pu': return d.kv != null ? `${n(d.kv, 2)} kV · range ${n(d.range_min_pu, 3)}–${n(d.range_max_pu, 3)} pu` : undefined;
    case 'avg_frequency_hz': return d.range_avg_hz != null ? `range average ${n(d.range_avg_hz, 3)} Hz` : undefined;
    case 'avg_power_factor': return d.min_threshold != null ? `minimum ${n(d.min_threshold, 2)}` : undefined;
    case 'network_losses_pct': return d.reason ? String(d.reason) : d.loss_mwh != null ? `${n(d.loss_mwh)} MWh of ${n(d.input_mwh)} MWh input` : undefined;
    case 'peak_demand_mw': return d.avg_mw != null ? `average ${n(d.avg_mw)} MW · load factor ${n(d.load_factor, 2)}` : undefined;
    case 'available_capacity_mva': return d.rated_mva != null ? `${n(d.headroom_pct)}% of ${n(d.rated_mva)} MVA rated` : undefined;
    case 'active_outages': return d.affected_consumers ? `${fmtNumber(d.affected_consumers, 0)} consumers affected` : 'No supply loss detected';
    case 'faulty_feeders': return 'de-energised in live telemetry';
    case 'overloaded_transformers': return d.limit_pct != null ? `above ${d.limit_pct}% loading` : undefined;
    case 'high_loaded_transformers': return d.between ? `above ${d.between[0]}% (${d.overloaded} overloaded)` : undefined;
    case 'low_voltage_locations': return d.below_pu != null ? `below ${d.below_pu} pu · ${d.critical} critical${typeMix(d.by_type)}` : undefined;
    case 'high_voltage_locations': return d.above_pu != null ? `above ${d.above_pu} pu · ${d.critical} critical` : undefined;
    case 'communication_failures': return d.never_reported ? `${d.never_reported} never reported` : d.stale_after_s != null ? `silent > ${d.stale_after_s} s` : undefined;
    case 'active_alarms': {
      if (d.available === false) return k.hint ?? 'alert module unavailable';
      const s = d.by_severity ?? {};
      const parts = ['critical', 'high', 'medium', 'low'].filter((x) => s[x]).map((x) => `${s[x]} ${x}`);
      return parts.length ? parts.join(' · ') : 'none active';
    }
    case 'pending_maintenance': return d.overdue ? `${d.overdue} overdue · ${d.due_7d} due in 7 d` : `${d.due_7d ?? 0} due in 7 days`;
    default: return undefined;
  }
}

/** Caption + a coverage note when a range figure is based on only part of the selected range. */
export function kpiCaption(k: Kpi): string | undefined {
  const base = baseCaption(k);
  const cov = k.detail?.coverage_pct;
  const note = typeof cov === 'number' && cov < 90 ? `data covers ${fmtNumber(cov, 0)}% of the range` : undefined;
  return [base, note].filter(Boolean).join(' · ') || undefined;
}

/** Value to show in a tile (null → em dash in StatCard). */
export const kpiDisplayValue = (k: Kpi): string | null => (k.value === null || k.value === undefined ? null : fmtNumber(k.value, k.id === 'avg_voltage_pu' ? 4 : k.id === 'avg_frequency_hz' || k.id === 'avg_power_factor' ? 3 : 2));

const TYPE_SHORT: Record<string, string> = { smart_meter: 'meters', distribution_transformer: 'DT', feeder: 'feeders', substation: 'substations' };
/** " · 279 meters, 12 DT" — what kinds of reporting point make up a voltage-location count (largest first). */
export function typeMix(by: unknown): string {
  if (!by || typeof by !== 'object') return '';
  const parts = Object.entries(by as Record<string, number>).sort((a, b) => b[1] - a[1]).slice(0, 3).map(([k, n]) => `${n} ${TYPE_SHORT[k] ?? k}`);
  return parts.length ? ` · ${parts.join(', ')}` : '';
}
