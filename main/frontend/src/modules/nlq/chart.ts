/**
 * Build an ECharts option from a chart descriptor + result set. Mirrors the backend's `presenter.echarts_option`, so the user
 * can switch bar / line / pie / table locally without another query.
 */
import type { CellValue, ChartDesc, ChartType, ColumnMeta } from './types';

export interface BuiltChart {
  option: Record<string, unknown>;
  type: ChartType;
}

const num = (v: CellValue): number | null => (typeof v === 'number' && Number.isFinite(v) ? v : null);

/** Short axis label: "FDR-SS05-05 11 kV feeder" -> "FDR-SS05-05" when the row's asset id is the name's first word; "(synthetic)" suffixes are dropped. */
export function axisLabel(text: string, assetId?: CellValue): string {
  let t = text.replace(/\s*\(synthetic\)\s*$/i, '').trim();
  if (typeof assetId === 'string' && assetId && t.startsWith(assetId) && t.length > assetId.length) t = assetId;
  return t;
}

export function canChart(desc: ChartDesc | null | undefined, rows: CellValue[][]): boolean {
  return !!desc && desc.type !== 'table' && !!desc.x && !!desc.y?.length && rows.length > 0;
}

/** Chart types that make sense for this result (explicit `alternatives` from the backend, else sensible defaults). */
export function availableTypes(desc: ChartDesc | null | undefined, rows: CellValue[][]): ChartType[] {
  if (!desc || !desc.x || !desc.y?.length || rows.length === 0) return ['table'];
  const base: ChartType[] = desc.alternatives?.length ? [...desc.alternatives] : ['bar', 'line', 'pie', 'table'];
  const out = base.filter((t) => t !== 'pie' || rows.length <= 40);
  return out.includes('table') ? out : [...out, 'table'];
}

export function buildChart(desc: ChartDesc, columns: ColumnMeta[], rows: CellValue[][], type: ChartType, title?: string): BuiltChart | null {
  if (type === 'table' || !desc.x || !desc.y?.length) return null;
  const names = columns.map((c) => c.name);
  const xi = names.indexOf(desc.x);
  if (xi < 0) return null;
  const label = (n: string) => columns.find((c) => c.name === n)?.label ?? n;
  const base: Record<string, unknown> = {
    title: { text: title ?? '', left: 'center', textStyle: { fontSize: 13, fontWeight: 600 } },
    tooltip: { trigger: type === 'pie' ? 'item' : 'axis' },
    grid: { left: 56, right: 24, top: title ? 56 : 36, bottom: 64, containLabel: true },
    legend: { top: title ? 26 : 4, type: 'scroll' },
  };
  const idIdx = names.indexOf('asset_id');
  const xLabel = (r: CellValue[]) => axisLabel(String(r[xi]), idIdx >= 0 ? r[idIdx] : undefined);
  // a legend with a single entry only repeats the y-axis title (and collided with it): show it for several series only
  const withLegend = (n: number) => {
    if (n > 1) base.grid = { ...(base.grid as object), top: title ? 84 : 64 };
    else base.legend = { show: false };
  };

  if (type === 'pie') {
    const yi = names.indexOf(desc.y[0]);
    if (yi < 0) return null;
    const data = rows.filter((r) => num(r[yi]) !== null).slice(0, 40).map((r) => ({ name: xLabel(r), value: num(r[yi]) }));
    return { type, option: { ...base, tooltip: { trigger: 'item', formatter: '{b}: {c} ({d}%)' }, series: [{ type: 'pie', radius: ['35%', '65%'], data, label: { formatter: '{b}' } }] } };
  }

  const seriesIdx = desc.series ? names.indexOf(desc.series) : -1;
  const kind = type === 'line' ? 'line' : 'bar';
  if (seriesIdx >= 0) {
    const yi = names.indexOf(desc.y[0]);
    if (yi < 0) return null;
    const xs = [...new Set(rows.map((r) => String(r[xi])))];
    withLegend(new Set(rows.map((r) => String(r[seriesIdx]))).size);
    const groups = new Map<string, Map<string, number | null>>();
    rows.forEach((r) => {
      const k = String(r[seriesIdx]);
      if (!groups.has(k)) groups.set(k, new Map());
      groups.get(k)!.set(String(r[xi]), num(r[yi]));
    });
    return {
      type,
      option: {
        ...base,
        xAxis: { type: 'category', data: xs, axisLabel: { rotate: xs.length > 12 ? 45 : 0 } },
        yAxis: { type: 'value', name: desc.y_label ?? '' },
        series: [...groups].map(([k, m]) => ({ name: k, type: kind, showSymbol: false, data: xs.map((x) => m.get(x) ?? null) })),
        dataZoom: xs.length > 24 ? [{ type: 'inside' }, { type: 'slider', height: 16, bottom: 8 }] : [],
      },
    };
  }

  const xs = rows.map((r) => xLabel(r));
  const series = desc.y
    .map((y) => ({ y, i: names.indexOf(y) }))
    .filter((s) => s.i >= 0)
    .map((s) => ({ name: label(s.y), type: kind, showSymbol: xs.length < 30, data: rows.map((r) => num(r[s.i])) }));
  if (!series.length) return null;
  withLegend(series.length);
  return {
    type,
    option: {
      ...base,
      xAxis: { type: 'category', data: xs, axisLabel: { rotate: xs.length <= 8 ? 0 : 40, interval: xs.length <= 20 ? 0 : 'auto' } },
      yAxis: { type: 'value', name: desc.y_label ?? '' },
      series,
      dataZoom: xs.length > 24 ? [{ type: 'inside' }, { type: 'slider', height: 16, bottom: 8 }] : [],
    },
  };
}
