import { describe, expect, it } from 'vitest';
import { availableTypes, axisLabel, buildChart, canChart } from './chart';
import { columnHeader, formatAsOf, formatCell, formatMs } from './format';
import type { ChartDesc, ColumnMeta } from './types';

const cols: ColumnMeta[] = [
  { name: 'asset_id', label: 'Asset id', unit: '', kind: 'text' },
  { name: 'name', label: 'Name', unit: '', kind: 'text' },
  { name: 'loading_pct', label: 'Loading', unit: '%', kind: 'number' },
  { name: 'loading_pct_yesterday', label: 'Loading yesterday', unit: '%', kind: 'number' },
];
const rows = [
  ['FDR-1', 'Feeder 1', 104.0, 99.5],
  ['FDR-2', 'Feeder 2', 48.4, 47.0],
  ['FDR-3', 'Feeder 3', 46.0, null],
];
const bar: ChartDesc = { type: 'bar', x: 'name', y: ['loading_pct'], y_label: 'Loading (%)', alternatives: ['bar', 'line', 'pie', 'table'] };

describe('buildChart', () => {
  it('builds a single-series bar chart with category axis and numeric data', () => {
    const c = buildChart(bar, cols, rows, 'bar', 'Top feeders')!;
    const o = c.option as any;
    expect(o.xAxis.data).toEqual(['Feeder 1', 'Feeder 2', 'Feeder 3']);
    expect(o.series).toHaveLength(1);
    expect(o.series[0]).toMatchObject({ type: 'bar', data: [104, 48.4, 46] });
    expect(o.title.text).toBe('Top feeders');
  });
  it('switches type without changing data: line and pie', () => {
    expect((buildChart(bar, cols, rows, 'line')!.option as any).series[0].type).toBe('line');
    const pie = buildChart(bar, cols, rows, 'pie')!.option as any;
    expect(pie.series[0].type).toBe('pie');
    expect(pie.series[0].data).toEqual([
      { name: 'Feeder 1', value: 104 },
      { name: 'Feeder 2', value: 48.4 },
      { name: 'Feeder 3', value: 46 },
    ]);
  });
  it('draws grouped bars for comparisons and keeps nulls as gaps', () => {
    const cmp: ChartDesc = { type: 'bar', x: 'name', y: ['loading_pct', 'loading_pct_yesterday'], grouped: true };
    const o = buildChart(cmp, cols, rows, 'bar')!.option as any;
    expect(o.series.map((s: any) => s.name)).toEqual(['Loading', 'Loading yesterday']);
    expect(o.series[1].data).toEqual([99.5, 47, null]);
  });
  it('pivots a series column into one line per series (time series)', () => {
    const tcols: ColumnMeta[] = [
      { name: 'hour_local', label: 'Hour', unit: '', kind: 'time' },
      { name: 'name', label: 'Name', unit: '', kind: 'text' },
      { name: 'avg_p_kw', label: 'Load', unit: 'kW', kind: 'number' },
    ];
    const trows = [['2026-11-10T01:00:00', 'SS01', 10], ['2026-11-10T02:00:00', 'SS01', 12], ['2026-11-10T01:00:00', 'SS02', 5], ['2026-11-10T02:00:00', 'SS02', 6]];
    const o = buildChart({ type: 'line', x: 'hour_local', y: ['avg_p_kw'], series: 'name' }, tcols, trows, 'line')!.option as any;
    expect(o.series).toHaveLength(2);
    expect(o.series[0]).toMatchObject({ name: 'SS01', type: 'line', data: [10, 12] });
    expect(o.xAxis.data).toHaveLength(2);
  });
  it('returns null for tables and unknown columns', () => {
    expect(buildChart(bar, cols, rows, 'table')).toBeNull();
    expect(buildChart({ ...bar, x: 'nope' }, cols, rows, 'bar')).toBeNull();
  });
  it('enables zoom for long category axes', () => {
    const many = Array.from({ length: 40 }, (_, i) => [`A${i}`, `N${i}`, i, i]);
    expect(((buildChart(bar, cols, many, 'bar')!.option as any).dataZoom as unknown[]).length).toBe(2);
  });
});

describe('chart availability', () => {
  it('offers table only when there is nothing to plot', () => {
    expect(availableTypes(null, rows)).toEqual(['table']);
    expect(availableTypes({ type: 'table' }, [])).toEqual(['table']);
    expect(canChart({ type: 'table' }, rows)).toBe(false);
    expect(canChart(bar, rows)).toBe(true);
  });
  it('keeps backend alternatives and always includes table', () => {
    expect(availableTypes(bar, rows)).toEqual(['bar', 'line', 'pie', 'table']);
    expect(availableTypes({ ...bar, alternatives: ['line', 'bar'] }, rows)).toEqual(['line', 'bar', 'table']);
  });
  it('drops pie for very large results', () => {
    const many = Array.from({ length: 60 }, (_, i) => [`A${i}`, `N${i}`, i, i]);
    expect(availableTypes(bar, many)).not.toContain('pie');
  });
});

describe('formatters', () => {
  it('formats numbers with Indian grouping and trims long decimals', () => {
    expect(formatCell(154232)).toBe('1,54,232');
    expect(formatCell(10.123456)).toBe('10.123');
    expect(formatCell(null)).toBe('–');
    expect(formatCell(true)).toBe('yes');
  });
  it('shortens ISO timestamps', () => {
    expect(formatCell('2026-11-10T06:30:00+00:00')).toBe('2026-11-10 06:30:00 UTC');
    expect(formatCell('2026-11-10T11:00:00')).toBe('2026-11-10 11:00:00');
    expect(formatCell('Feeder 1')).toBe('Feeder 1');
  });
  it('builds headers with units, durations and the IST data clock', () => {
    expect(columnHeader(cols[2])).toBe('Loading (%)');
    expect(columnHeader(cols[0])).toBe('Asset id');
    expect(formatMs(12.34)).toBe('12 ms');
    expect(formatMs(3.21)).toBe('3.2 ms');
    expect(formatMs(1530)).toBe('1.5 s');
    expect(formatMs(null)).toBe('–');
    expect(formatAsOf('2026-11-10T06:30:00+00:00')).toMatch(/10 Nov 2026.*12:00 IST/);
  });
});

describe('chart axis labels and legend', () => {
  it('shortens "<asset id> <description>" names to the asset id and drops the synthetic suffix', () => {
    expect(axisLabel('FDR-SS05-05 11 kV feeder', 'FDR-SS05-05')).toBe('FDR-SS05-05');
    expect(axisLabel('SS05 Baner 33/11 kV S/S (synthetic)', null)).toBe('SS05 Baner 33/11 kV S/S');
    expect(axisLabel('Feeder 1', 'FDR-1')).toBe('Feeder 1');
  });
  it('uses the short label on the category axis and hides a single-entry legend', () => {
    const c = cols.map((x) => x);
    const r = [['FDR-SS05-05', 'FDR-SS05-05 11 kV feeder', 38.1, 40]];
    const o = buildChart({ type: 'bar', x: 'name', y: ['loading_pct'] }, c, r, 'bar')!.option as any;
    expect(o.xAxis.data).toEqual(['FDR-SS05-05']);
    expect(o.legend).toEqual({ show: false });
    const g = buildChart({ type: 'bar', x: 'name', y: ['loading_pct', 'loading_pct_yesterday'], grouped: true }, c, r, 'bar', 'T')!.option as any;
    expect(g.legend.show).not.toBe(false);
    expect(g.grid.top).toBeGreaterThan(70);
  });
});
