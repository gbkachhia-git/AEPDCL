import { describe, expect, it } from 'vitest';
import { buildParams, chartOption, cleanOptions, defaultOptions, emptySchedule, filenameFromDisposition, formatBytes, formatCell, groupByDomain, paramsProblem, scheduleSummary, statusColor, validateSchedule } from './helpers';
import type { CatalogItem, PreviewSection } from './types';

const item = (id: string, domain: string, title = id): CatalogItem => ({ id, title, domain, description: '', scope_types: ['network'], options: [], default_range: '7d', ranges: ['7d'], formats: ['pdf'], data_sources: [], heavy: false });

describe('groupByDomain', () => {
  it('orders the known domains first and sorts titles inside a domain', () => {
    const g = groupByDomain([item('e', 'Energy', 'Zeta'), item('g2', 'Grid', 'B'), item('x', 'Other'), item('g1', 'Grid', 'A'), item('o', 'Operations')]);
    expect(g.map((x) => x.domain)).toEqual(['Grid', 'Operations', 'Energy', 'Other']);
    expect(g[0].items.map((i) => i.title)).toEqual(['A', 'B']);
  });
});

describe('buildParams / paramsProblem', () => {
  it('uses the relative range and drops empty options', () => {
    const p = buildParams({ range: '7d', from: null, to: null }, 'network', 'ignored', { top_n: 10, kind: '', x: undefined });
    expect(p).toEqual({ range: '7d', scope_type: 'network', options: { top_n: 10 } });
  });
  it('keeps custom from/to and the scope id for non-network scopes', () => {
    const p = buildParams({ range: 'custom', from: '2026-01-01T00:00:00Z', to: '2026-01-02T00:00:00Z' }, 'feeder', 'FDR-1', {});
    expect(p).toMatchObject({ range: 'custom', from: '2026-01-01T00:00:00Z', to: '2026-01-02T00:00:00Z', scope_type: 'feeder', scope_id: 'FDR-1' });
  });
  it('falls back to 24h for an incomplete custom range', () => {
    expect(buildParams({ range: 'custom', from: null, to: null }, 'network', null, {}).range).toBe('24h');
  });
  it('explains why a request cannot be sent', () => {
    expect(paramsProblem({ range: '7d', scope_type: 'zone', options: {} }, ['network', 'zone'])).toMatch(/Choose a zone/);
    expect(paramsProblem({ range: '7d', scope_type: 'asset', scope_id: 'x', options: {} }, ['network'])).toMatch(/does not support/);
    expect(paramsProblem({ range: 'custom', from: '2026-01-02T00:00:00Z', to: '2026-01-01T00:00:00Z', scope_type: 'network', options: {} }, ['network'])).toMatch(/start before/);
    expect(paramsProblem({ range: '24h', scope_type: 'network', options: {} }, ['network'])).toBeNull();
  });
});

describe('options', () => {
  it('derives defaults from the schema and cleans empties', () => {
    expect(defaultOptions([{ key: 'a', label: 'A', type: 'number', default: 15 }, { key: 'b', label: 'B', type: 'text', default: '' }, { key: 'c', label: 'C', type: 'boolean', default: false }])).toEqual({ a: 15, c: false });
    expect(cleanOptions({ a: 1, b: '', c: null, d: false })).toEqual({ a: 1, d: false });
  });
});

describe('download helpers', () => {
  it('reads the filename from Content-Disposition', () => {
    expect(filenameFromDisposition('attachment; filename="grid_performance_20261112_0800.pdf"')).toBe('grid_performance_20261112_0800.pdf');
    expect(filenameFromDisposition("attachment; filename*=UTF-8''my%20report.csv")).toBe('my report.csv');
    expect(filenameFromDisposition(undefined, 'fallback')).toBe('fallback');
  });
  it('formats byte sizes', () => {
    expect(formatBytes(512)).toBe('512 B');
    expect(formatBytes(2048)).toBe('2.0 KB');
    expect(formatBytes(3 * 1024 * 1024)).toBe('3.00 MB');
    expect(formatBytes(null)).toBe('—');
  });
});

describe('formatCell mirrors the engine format language', () => {
  it('formats numbers, percentages, booleans and blanks', () => {
    expect(formatCell(12.3456, 'float:3')).toBe('12.346');
    expect(formatCell(1234567, 'int')).toBe('12,34,567');
    expect(formatCell(12.34, 'pct:1')).toBe('12.3%');
    expect(formatCell(0.1234, 'frac_pct:1')).toBe('12.3%');
    expect(formatCell(true)).toBe('Yes');
    expect(formatCell(false, 'bool')).toBe('No');
    expect(formatCell(null)).toBe('');
    expect(formatCell(Number.NaN)).toBe('');
    expect(formatCell('text')).toBe('text');
    expect(formatCell(3)).toBe('3');
    expect(formatCell(3.5)).toBe('3.50');
    expect(formatCell(0.9996)).toBe('0.9996');
    expect(formatCell(1478.8123)).toBe('1,478.81');
  });
});

describe('chartOption', () => {
  const chart = (chart_type: string, extra: Partial<Extract<PreviewSection, { type: 'chart' }>> = {}): Extract<PreviewSection, { type: 'chart' }> => ({
    type: 'chart', title: 't', chart_type, series: [{ name: 's', x: ['a', 'b'], y: [1, 2] }], ...extra,
  });
  it('builds a category line chart', () => {
    const o = chartOption(chart('line')) as any;
    expect(o.series[0].type).toBe('line');
    expect(o.xAxis.data).toEqual(['a', 'b']);
  });
  it('builds a horizontal bar with an inverted category axis', () => {
    const o = chartOption(chart('hbar')) as any;
    expect(o.yAxis.type).toBe('category');
    expect(o.yAxis.inverse).toBe(true);
    expect(o.xAxis.type).toBe('value');
  });
  it('stacks stacked bars', () => {
    expect((chartOption(chart('stacked_bar')) as any).series[0].stack).toBe('total');
  });
  it('builds a pie from the first series', () => {
    const o = chartOption(chart('pie')) as any;
    expect(o.series[0].type).toBe('pie');
    expect(o.series[0].data).toEqual([{ name: 'a', value: 1 }, { name: 'b', value: 2 }]);
  });
  it('maps sankey node ids to labels', () => {
    const o = chartOption(chart('sankey', { series: [], sankey: { nodes: [{ id: 'i', label: 'Import' }, { id: 'f', label: 'Feeders' }], links: [{ source: 'i', target: 'f', value: 5 }] } })) as any;
    expect(o.series[0].links).toEqual([{ source: 'Import', target: 'Feeders', value: 5 }]);
  });
});

describe('schedules', () => {
  it('summarises frequencies in IST', () => {
    expect(scheduleSummary({ frequency: 'daily', hour: 6, minute: 5, weekday: null, day_of_month: null })).toBe('Daily at 06:05 IST');
    expect(scheduleSummary({ frequency: 'weekly', hour: 18, minute: 0, weekday: 0, day_of_month: null })).toBe('Weekly on Monday at 18:00 IST');
    expect(scheduleSummary({ frequency: 'monthly', hour: 6, minute: 0, weekday: null, day_of_month: 15 })).toBe('Monthly on day 15 at 06:00 IST');
    expect(scheduleSummary({ frequency: 'hourly', hour: 0, minute: 30, weekday: null, day_of_month: null })).toBe('Every hour at :30');
  });
  it('validates the form like the server does', () => {
    const f = emptySchedule('outage', { range: '7d', scope_type: 'network', options: {} });
    expect(validateSchedule(f)).toMatch(/name/i);
    expect(validateSchedule({ ...f, name: 'x' })).toBeNull();
    expect(validateSchedule({ ...f, name: 'x', params: { ...f.params, range: 'custom' } })).toMatch(/relative/);
    expect(validateSchedule({ ...f, name: 'x', params: { ...f.params, scope_type: 'zone' } })).toMatch(/scope/);
    expect(validateSchedule({ ...f, name: 'x', frequency: 'monthly', day_of_month: 30 })).toMatch(/1 and 28/);
    expect(validateSchedule({ ...f, name: 'x', hour: 24 })).toMatch(/out of range/);
  });
  it('never pins a custom window into a new schedule', () => {
    const f = emptySchedule('outage', { range: 'custom', from: 'a', to: 'b', scope_type: 'network', options: {} });
    expect(f.params.range).toBe('7d');
    expect(f.params.from).toBeUndefined();
  });
  it('colours run states', () => {
    expect(statusColor('done')).toBe('success');
    expect(statusColor('failed')).toBe('error');
    expect(statusColor('queued')).toBe('warning');
  });
});
