/** Pure helpers of the Reports UI (unit-tested in helpers.test.ts). */
import type { EChartsOption } from '@/lib/echarts';
import type { TimeRangeValue } from '@/stores/timeRange';
import type { CatalogItem, OptionSpec, PreviewColumn, PreviewSection, ReportParams, Schedule, ScheduleForm } from './types';

export const DOMAIN_ORDER = ['Grid', 'Network', 'Operations', 'Energy', 'AI & Assets'];
export const WEEKDAYS = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'];
export const SCOPE_LABELS: Record<string, string> = {
  network: 'Entire network', region: 'Region', zone: 'Zone', circle: 'Circle', division: 'Division', subdivision: 'Sub-division', substation: 'Substation', feeder: 'Feeder', asset: 'Single asset',
};
/** Ranges the API accepts as relative windows (the global picker offers a subset of these). */
export const API_RANGES = ['15m', '1h', '6h', '12h', '24h', '7d', '30d', '90d'];

export function groupByDomain(items: CatalogItem[]): { domain: string; items: CatalogItem[] }[] {
  const by = new Map<string, CatalogItem[]>();
  for (const i of items) by.set(i.domain, [...(by.get(i.domain) ?? []), i]);
  const known = DOMAIN_ORDER.filter((d) => by.has(d));
  const extra = [...by.keys()].filter((d) => !DOMAIN_ORDER.includes(d)).sort();
  return [...known, ...extra].map((domain) => ({ domain, items: by.get(domain)!.slice().sort((a, b) => a.title.localeCompare(b.title)) }));
}

export function defaultOptions(schema: OptionSpec[]): Record<string, unknown> {
  const o: Record<string, unknown> = {};
  for (const s of schema) if (s.default !== undefined && s.default !== '') o[s.key] = s.default;
  return o;
}

/** Drop empty option values so the server applies its own defaults. */
export function cleanOptions(o: Record<string, unknown>): Record<string, unknown> {
  return Object.fromEntries(Object.entries(o).filter(([, v]) => v !== '' && v !== null && v !== undefined));
}

export function buildParams(range: TimeRangeValue, scopeType: string, scopeId: string | null, options: Record<string, unknown>): ReportParams {
  const base: ReportParams =
    range.range === 'custom' && range.from && range.to
      ? { range: 'custom', from: range.from, to: range.to, scope_type: scopeType, options: cleanOptions(options) }
      : { range: range.range === 'custom' ? '24h' : range.range, scope_type: scopeType, options: cleanOptions(options) };
  if (scopeType !== 'network' && scopeId) base.scope_id = scopeId;
  return base;
}

/** Why the form cannot be submitted (null = OK). */
export function paramsProblem(p: ReportParams, scopeTypes: string[]): string | null {
  if (!scopeTypes.includes(p.scope_type)) return `This report does not support the “${SCOPE_LABELS[p.scope_type] ?? p.scope_type}” scope.`;
  if (p.scope_type !== 'network' && !p.scope_id) return `Choose a ${(SCOPE_LABELS[p.scope_type] ?? p.scope_type).toLowerCase()}.`;
  if (p.range === 'custom' && (!p.from || !p.to || new Date(p.from) >= new Date(p.to))) return 'The custom range needs a start before its end.';
  return null;
}

export function filenameFromDisposition(h: string | null | undefined, fallback = 'report'): string {
  if (!h) return fallback;
  const star = /filename\*=UTF-8''([^;]+)/i.exec(h);
  if (star) {
    try {
      return decodeURIComponent(star[1]);
    } catch {
      /* fall through */
    }
  }
  const m = /filename="?([^";]+)"?/i.exec(h);
  return m ? m[1] : fallback;
}

export function formatBytes(n?: number | null): string {
  if (n === null || n === undefined) return '—';
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / 1024 / 1024).toFixed(2)} MB`;
}

const num = (v: unknown): v is number => typeof v === 'number' && Number.isFinite(v);

/** Mirrors the report engine's column format mini-language (text | int | float[:N] | pct[:N] | frac_pct[:N] | datetime | date | bool). */
export function formatCell(v: unknown, fmt?: string | null): string {
  if (v === null || v === undefined || (typeof v === 'number' && !Number.isFinite(v))) return '';
  if (typeof v === 'boolean' || fmt === 'bool') return v ? 'Yes' : 'No';
  const [name, nStr] = (fmt ?? 'auto').split(':');
  const n = nStr !== undefined ? Number(nStr) : name === 'pct' || name === 'frac_pct' ? 1 : 2;
  if (num(v)) {
    switch (name) {
      case 'int': return v.toLocaleString('en-IN', { maximumFractionDigits: 0 });
      case 'float': return v.toLocaleString('en-IN', { minimumFractionDigits: n, maximumFractionDigits: n });
      case 'pct': return `${v.toFixed(n)}%`;
      case 'frac_pct': return `${(v * 100).toFixed(n)}%`;
      // small magnitudes (voltage pu, power factor, frequency deviations) keep up to 4 decimals so 0.9996 is not shown as 1.00
      default: return Number.isInteger(v) ? String(v) : v.toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: Math.abs(v) < 10 ? 4 : 2 });
    }
  }
  return String(v);
}

export const isNumericColumn = (c: PreviewColumn): boolean => c.align === 'right' || ['int', 'float', 'pct', 'frac_pct'].some((p) => (c.format ?? '').startsWith(p));

/** ECharts option for a preview chart section (theme colours come from the registered discom themes). */
export function chartOption(sec: Extract<PreviewSection, { type: 'chart' }>): EChartsOption {
  const common: EChartsOption = { tooltip: { trigger: sec.chart_type === 'pie' ? 'item' : 'axis', confine: true }, grid: { left: 56, right: 24, top: 36, bottom: 48, containLabel: true } };
  if (sec.chart_type === 'sankey' && sec.sankey) {
    const nodes = sec.sankey.nodes.map((n) => ({ name: n.label }));
    const label = new Map(sec.sankey.nodes.map((n) => [n.id, n.label]));
    return {
      tooltip: { trigger: 'item', confine: true },
      series: [{ type: 'sankey', left: 16, right: 120, top: 16, bottom: 16, data: nodes, links: sec.sankey.links.map((l) => ({ source: label.get(l.source) ?? l.source, target: label.get(l.target) ?? l.target, value: l.value })), emphasis: { focus: 'adjacency' }, lineStyle: { color: 'gradient', curveness: 0.5 } }],
    };
  }
  if (sec.chart_type === 'pie') {
    const s = sec.series[0];
    return { tooltip: common.tooltip, legend: { bottom: 0, type: 'scroll' }, series: [{ type: 'pie', radius: ['38%', '68%'], data: (s?.x ?? []).map((x, i) => ({ name: String(x), value: s?.y[i] ?? 0 })), label: { formatter: '{b}: {d}%' } }] };
  }
  const horizontal = sec.chart_type === 'hbar';
  const cats = (sec.series[0]?.x ?? []).map(String);
  const kind = sec.chart_type === 'line' ? 'line' : 'bar';
  return {
    ...common,
    legend: sec.series.length > 1 ? { top: 0, type: 'scroll' } : undefined,
    xAxis: horizontal ? { type: 'value', name: sec.y_label || undefined, nameLocation: 'middle', nameGap: 28 } : { type: 'category', data: cats, name: sec.x_label || undefined, nameLocation: 'middle', nameGap: 34, axisLabel: { hideOverlap: true } },
    yAxis: horizontal ? { type: 'category', data: cats, inverse: true } : { type: 'value', name: sec.y_label || undefined },
    series: sec.series.map((s) => ({
      name: s.name, type: kind, data: s.y, showSymbol: false, smooth: false,
      ...(sec.chart_type === 'stacked_bar' ? { stack: 'total' } : {}),
    })) as EChartsOption['series'],
  };
}

const pad = (n: number) => String(n).padStart(2, '0');

export function scheduleSummary(s: Pick<Schedule, 'frequency' | 'hour' | 'minute' | 'weekday' | 'day_of_month'>): string {
  const t = `${pad(s.hour)}:${pad(s.minute)} IST`;
  switch (s.frequency) {
    case 'hourly': return `Every hour at :${pad(s.minute)}`;
    case 'daily': return `Daily at ${t}`;
    case 'weekly': return `Weekly on ${WEEKDAYS[s.weekday ?? 0]} at ${t}`;
    case 'monthly': return `Monthly on day ${s.day_of_month ?? 1} at ${t}`;
    default: return s.frequency;
  }
}

export function validateSchedule(f: ScheduleForm): string | null {
  if (!f.name.trim()) return 'Give the schedule a name.';
  if (!f.report_id) return 'Choose a report.';
  if (f.params.range === 'custom') return 'Scheduled reports use a relative range (e.g. last 24 hours), not a fixed window.';
  if (f.params.scope_type !== 'network' && !f.params.scope_id) return 'Choose the scope for this schedule.';
  if (f.hour < 0 || f.hour > 23 || f.minute < 0 || f.minute > 59) return 'Time of day is out of range.';
  if (f.frequency === 'weekly' && f.weekday === null) return 'Choose the weekday.';
  if (f.frequency === 'monthly' && (f.day_of_month === null || f.day_of_month < 1 || f.day_of_month > 28)) return 'Day of month must be between 1 and 28.';
  return null;
}

export const emptySchedule = (report_id: string, params: ReportParams, format: ScheduleForm['format'] = 'pdf'): ScheduleForm => ({
  name: '', report_id, params: { ...params, range: params.range === 'custom' ? '7d' : params.range, from: undefined, to: undefined }, format, frequency: 'daily', hour: 6, minute: 0, weekday: 0, day_of_month: 1, enabled: true, recipients: [],
});

export const statusColor = (s: string): 'success' | 'warning' | 'error' | 'info' | 'default' =>
  s === 'done' ? 'success' : s === 'failed' ? 'error' : s === 'running' ? 'info' : s === 'queued' ? 'warning' : 'default';
