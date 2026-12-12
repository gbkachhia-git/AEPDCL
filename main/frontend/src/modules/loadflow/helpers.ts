import type { EChartsOption } from '@/lib/echarts';
import { STATUS_COLORS, type StatusLevel } from '@/lib/status';
import type { LimitsDto, ProfileDto, TimeseriesDto } from './api';

/** Backend level strings (engine: normal|warning|high|critical|de_energized|out_of_service, RMS: no_comm) → the shell's StatusLevel. */
export function levelToStatus(level: string | null | undefined): StatusLevel {
  switch (level) {
    case 'normal':
    case 'energized':
      return 'normal';
    case 'warning':
      return 'warning';
    case 'high':
      return 'high';
    case 'critical':
      return 'critical';
    case 'de_energized':
    case 'de_energised':
    case 'deenergised':
    case 'out_of_service':
      return 'deenergised';
    case 'no_comm':
    case 'nocomms':
      return 'nocomms';
    default:
      return 'nocomms';
  }
}

export const levelColor = (level: string | null | undefined): string => STATUS_COLORS[levelToStatus(level)];

export function fmt(v: number | null | undefined, digits = 3): string {
  if (v === null || v === undefined || Number.isNaN(v)) return '–';
  const a = Math.abs(v);
  if (a !== 0 && a < 10 ** -digits) return v.toExponential(1);
  return v.toLocaleString(undefined, { minimumFractionDigits: 0, maximumFractionDigits: digits });
}
export const fmtPct = (v: number | null | undefined, d = 1) => (v === null || v === undefined ? '–' : `${fmt(v, d)} %`);
export const mwToKw = (mw: number | null | undefined) => (mw === null || mw === undefined ? null : mw * 1000);

/** `<input type="datetime-local">` value (local time) ⇄ ISO-8601 UTC. */
export function isoToLocalInput(iso: string | null | undefined): string {
  if (!iso) return '';
  const d = new Date(iso);
  const p = (n: number) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}`;
}
export function localInputToIso(v: string): string | null {
  if (!v) return null;
  const d = new Date(v);
  return Number.isNaN(d.getTime()) ? null : d.toISOString();
}
export const shortTs = (iso: string) => {
  const d = new Date(iso);
  return `${String(d.getDate()).padStart(2, '0')}/${String(d.getMonth() + 1).padStart(2, '0')} ${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
};

/* ------------------------------------------------------------------ chart builders */
const bandMarkArea = (lim: Pick<LimitsDto, 'voltage_normal_low' | 'voltage_normal_high' | 'voltage_warning_low' | 'voltage_warning_high'>, c: Record<string, string>) => ({
  silent: true,
  data: [
    [{ yAxis: lim.voltage_normal_low, itemStyle: { color: `${c.normal ?? STATUS_COLORS.normal}18` } }, { yAxis: lim.voltage_normal_high }],
    [{ yAxis: lim.voltage_warning_low, itemStyle: { color: `${c.warning ?? STATUS_COLORS.warning}14` } }, { yAxis: lim.voltage_normal_low }],
    [{ yAxis: lim.voltage_normal_high, itemStyle: { color: `${c.warning ?? STATUS_COLORS.warning}14` } }, { yAxis: lim.voltage_warning_high }],
  ],
});

export function voltageProfileOption(p: ProfileDto, lim: LimitsDto): EChartsOption {
  const pts = p.points.filter((x) => x.vm_pu !== null);
  const lows = pts.map((x) => x.vm_pu as number);
  const yMin = Math.min(lim.voltage_warning_low - 0.01, ...lows) - 0.005;
  const yMax = Math.max(lim.voltage_normal_high + 0.01, ...lows) + 0.005;
  return {
    grid: { left: 56, right: 24, top: 28, bottom: 44 },
    tooltip: { trigger: 'axis', valueFormatter: (v: unknown) => (typeof v === 'number' ? v.toFixed(4) : String(v)) },
    xAxis: { type: 'value', name: 'distance from source [km]', nameLocation: 'middle', nameGap: 28 },
    yAxis: { type: 'value', name: 'V [pu]', min: Number(yMin.toFixed(3)), max: Number(yMax.toFixed(3)), scale: true, axisLabel: { formatter: (v: number) => v.toFixed(3) } },
    series: [
      {
        name: 'Voltage', type: 'line', symbolSize: 9, lineStyle: { width: 2 },
        data: pts.map((x) => ({ value: [x.distance_km ?? 0, x.vm_pu], name: x.name, itemStyle: { color: levelColor(x.level) } })),
        markArea: bandMarkArea(lim, lim.colours),
        markLine: { silent: true, symbol: 'none', lineStyle: { type: 'dashed', color: lim.colours.critical }, label: { formatter: '{c} pu' },
          data: [{ yAxis: lim.voltage_normal_low }, { yAxis: lim.voltage_normal_high }] },
      },
    ],
  };
}

/** Horizontal bars coloured by loading level, with the warning/high/overload limit lines. */
export function loadingBarOption(items: { id: string; v: number | null; level: string }[], lim: LimitsDto, title = 'Loading [%]'): EChartsOption {
  const rows = items.filter((i) => i.v !== null).slice(0, 25).reverse();
  return {
    grid: { left: 110, right: 30, top: 24, bottom: 28 },
    tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' }, valueFormatter: (v: unknown) => `${Number(v).toFixed(1)} %` },
    xAxis: { type: 'value', name: title, max: (m: { max: number }) => Math.max(110, Math.ceil(m.max / 10) * 10) },
    yAxis: { type: 'category', data: rows.map((r) => r.id), axisLabel: { fontSize: 10 } },
    series: [
      {
        type: 'bar', barMaxWidth: 16, data: rows.map((r) => ({ value: r.v, itemStyle: { color: levelColor(r.level) } })),
        markLine: { silent: true, symbol: 'none', label: { formatter: '{c}%', fontSize: 10 },
          data: [{ xAxis: lim.loading_normal_max, lineStyle: { color: lim.colours.warning } }, { xAxis: lim.loading_warning_max, lineStyle: { color: lim.colours.high } }, { xAxis: lim.loading_high_max, lineStyle: { color: lim.colours.critical } }] },
      },
    ],
  };
}

export function seriesLineOption(ts: string[], series: { name: string; data: (number | null)[]; color?: string; yAxisIndex?: number; type?: 'line' | 'bar'; dashed?: boolean }[],
  opts?: { y1?: string; y2?: string; y1Min?: number; y1Max?: number; markLines?: { y: number; color: string; label?: string }[] }): EChartsOption {
  return {
    grid: { left: 58, right: opts?.y2 ? 58 : 24, top: 36, bottom: 56 },
    legend: { top: 0, type: 'scroll', textStyle: { fontSize: 11 } },
    tooltip: { trigger: 'axis' },
    dataZoom: [{ type: 'inside' }, { type: 'slider', height: 16, bottom: 8 }],
    xAxis: { type: 'category', data: ts.map(shortTs), boundaryGap: series.some((s) => s.type === 'bar') },
    yAxis: [
      { type: 'value', name: opts?.y1, scale: true, min: opts?.y1Min, max: opts?.y1Max },
      ...(opts?.y2 ? [{ type: 'value' as const, name: opts.y2, scale: true, splitLine: { show: false } }] : []),
    ],
    series: series.map((s, i) => ({
      name: s.name, type: s.type ?? 'line', data: s.data, yAxisIndex: s.yAxisIndex ?? 0, showSymbol: ts.length < 60, smooth: false, connectNulls: false,
      lineStyle: s.type === 'bar' ? undefined : { type: s.dashed ? 'dashed' : 'solid', width: 2 }, itemStyle: s.color ? { color: s.color } : undefined,
      ...(i === 0 && opts?.markLines?.length ? { markLine: { silent: true, symbol: 'none', data: opts.markLines.map((m) => ({ yAxis: m.y, lineStyle: { color: m.color, type: 'dashed' }, label: { formatter: m.label ?? '{c}' } })) } } : {}),
    })),
  };
}

export function timeseriesVoltageOption(t: TimeseriesDto, lim: LimitsDto, buses: string[]): EChartsOption {
  return seriesLineOption(t.timestamps, [
    { name: 'min V (network)', data: t.series.min_vm_pu, color: lim.colours.critical, dashed: true },
    { name: 'max V (network)', data: t.series.max_vm_pu, color: lim.colours.warning, dashed: true },
    ...buses.filter((b) => t.bus_vm_pu[b]).map((b) => ({ name: t.element_names[b] ?? b, data: t.bus_vm_pu[b] })),
  ], { y1: 'V [pu]', markLines: [{ y: lim.voltage_normal_low, color: lim.colours.warning }, { y: lim.voltage_normal_high, color: lim.colours.warning }] });
}

/** Scatter data for calculated-vs-measured plots (identity line is added by the caller). */
export function scatterExtent(points: { calculated: number; measured: number }[]): [number, number] {
  const v = points.flatMap((p) => [p.calculated, p.measured]);
  if (!v.length) return [0, 1];
  const lo = Math.min(...v), hi = Math.max(...v);
  const pad = (hi - lo) * 0.05 || 0.1;
  return [lo - pad, hi + pad];
}

/** Concise human summary of a modification (what-if). */
export function describeMod(m: Record<string, unknown>): string {
  const { op, ...rest } = m;
  const parts = Object.entries(rest).map(([k, v]) => `${k}=${typeof v === 'object' ? JSON.stringify(v) : String(v)}`);
  return `${String(op)} ${parts.join(', ')}`;
}
