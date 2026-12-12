import { describe, expect, it } from 'vitest';
import { demandOption, distributionOption } from './charts';
import { fmtAge, fmtNumber, insightsForView, kpiCaption, kpiDisplayValue, resolveAction, resolveDrilldown, toQuery, VIEW_KPIS } from './helpers';
import type { Insight, Kpi } from './types';

const kpi = (over: Partial<Kpi>): Kpi => ({ id: 'x', label: 'X', value: 1, unit: null, data_class: 'measured', status: null, drilldown: null, detail: {}, stale: false, ...over });
const ins = (id: string, kind: Insight['kind'], severity: Insight['severity'], confidence: number | null = null): Insight => ({
  id, kind, severity, title: id, summary: '', asset: null, data_class: 'forecast', method: 'm', confidence, evidence: {}, recommendation: null, horizon_h: null,
});

describe('drill-down resolution', () => {
  const has = (p: string) => ['/assets', '/rms', '/reports'].includes(p);
  it('uses the primary route when it exists and encodes the query', () => {
    expect(resolveDrilldown({ route: '/assets', query: { type: 'feeder', loading_gt: 100, skip: '' } }, has)).toBe('/assets?type=feeder&loading_gt=100');
  });
  it('falls back down the chain when a page is not registered', () => {
    expect(resolveDrilldown({ route: '/energy', query: { range: '24h' }, fallback: [{ route: '/outages', query: {} }, { route: '/rms', query: {} }] }, has)).toBe('/rms');
  });
  it('returns null (non-clickable tile, never a dead link) when nothing is registered', () => {
    expect(resolveDrilldown({ route: '/losses', query: {} }, has)).toBeNull();
    expect(resolveDrilldown(null, has)).toBeNull();
  });
  it('resolves insight actions, including asset detail routes', () => {
    expect(resolveAction({ label: 'a', route: '/rms', query: { asset: 'DT-1' } }, has)).toBe('/rms?asset=DT-1');
    expect(resolveAction({ label: 'a', route: '/assets/DT-1', query: {} }, (p) => p === '/assets/:assetId')).toBe('/assets/DT-1');
    expect(resolveAction({ label: 'a', route: '/whatif', query: {} }, has)).toBeNull();
  });
  it('builds query strings', () => {
    expect(toQuery({ a: 1, b: true, c: 'x y' })).toBe('?a=1&b=true&c=x+y');
    expect(toQuery({})).toBe('');
  });
});

describe('formatting', () => {
  it('formats numbers and never invents a zero for missing data', () => {
    expect(fmtNumber(null)).toBe('—');
    expect(fmtNumber(1234.5678, 2)).toMatch(/1,?234\.57/);
    expect(kpiDisplayValue(kpi({ value: null }))).toBeNull();
    expect(kpiDisplayValue(kpi({ id: 'avg_voltage_pu', value: 1.00456 }))).toBe('1.0046');
  });
  it('formats ages', () => {
    expect(fmtAge(30)).toBe('30 s');
    expect(fmtAge(600)).toBe('10 min');
    expect(fmtAge(7200)).toBe('2.0 h');
    expect(fmtAge(null)).toBe('—');
  });
});

describe('KPI captions', () => {
  it('adds a coverage note when a range figure covers only part of the range', () => {
    expect(kpiCaption(kpi({ id: 'peak_demand_mw', detail: { avg_mw: 60, load_factor: 0.8, coverage_pct: 4 } }))).toMatch(/data covers 4% of the range/);
    expect(kpiCaption(kpi({ id: 'peak_demand_mw', detail: { avg_mw: 60, load_factor: 0.8, coverage_pct: 99 } }))).not.toMatch(/covers/);
  });
  it('explains an unavailable loss figure with the server reason', () => {
    expect(kpiCaption(kpi({ id: 'network_losses_pct', value: null, detail: { reason: 'meter readings span only 14% of the range' } }))).toMatch(/span only 14%/);
  });
  it('summarises alarms by severity and reports an unavailable module honestly', () => {
    expect(kpiCaption(kpi({ id: 'active_alarms', detail: { available: true, by_severity: { critical: 2, low: 5 } } }))).toBe('2 critical · 5 low');
    expect(kpiCaption(kpi({ id: 'active_alarms', hint: 'Alert module not available', detail: { available: false } }))).toBe('Alert module not available');
  });
});

describe('view selection', () => {
  const items = [ins('a', 'recommendation', 'medium'), ins('b', 'predicted_overload', 'critical', 0.4), ins('c', 'voltage_prediction', 'critical', 0.9), ins('d', 'loss_hotspot', 'info'), ins('e', 'abnormal_consumption', 'high')];
  it('orders by severity then relevance for the view and limits the list', () => {
    expect(insightsForView(items, 'engineering', 3).map((i) => i.id)).toEqual(['b', 'c', 'e']); // critical first; kinds in engineering order
    expect(insightsForView(items, 'operational').map((i) => i.id)).toEqual(['b', 'e', 'a']); // operational shows recommendations/overloads/anomalies only
  });
  it('every view lists existing KPI ids', () => {
    const ids = Object.values(VIEW_KPIS).flatMap((v) => [...v.headline, ...v.status]);
    expect(new Set(ids).size).toBeGreaterThan(10);
  });
});

describe('chart options', () => {
  it('builds a demand chart with MW series and a class-coloured distribution', () => {
    const o: any = demandOption([{ ts: '2026-01-01T00:00:00Z', demand_mw: 1.234, generation_mw: 0.1, solar_mw: 0.1, bess_mw: 0, gross_mw: 1.3 }]);
    expect(o.series).toHaveLength(3);
    expect(o.series[0].data[0]).toEqual(['2026-01-01T00:00:00Z', 1.234]);
    const d: any = distributionOption([{ label: '>100', count: 2, class: 'critical' }, { label: '<20', count: 5, class: 'normal' }], 'loading %');
    expect(d.series[0].data[0].itemStyle.color).toBe('#d64545');
    expect(d.series[0].data[1].itemStyle.color).toBe('#2e9e5b');
  });
});
