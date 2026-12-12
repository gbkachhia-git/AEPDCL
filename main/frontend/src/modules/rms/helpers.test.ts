import { describe, expect, it } from 'vitest';
import { STATUS_COLORS } from '@/lib/status';
import type { RmsThresholds } from './api';
import { alertColor, fmtVal, gaugeSpec, numericValues, pushSample, trendOption } from './helpers';

const th: RmsThresholds = {
  voltage_pu: { normal: [0.95, 1.05], warning: [0.9, 1.1] }, loading_pct: { normal_max: 80, warning_max: 90, high_max: 100 }, frequency_hz: { normal: [49.5, 50.5], critical: [49, 51] },
  pf_min: 0.9, temp_c: { warn: 85, critical: 95 }, thd_v_pct: { warn: 5, critical: 8 }, unbalance_pct: { warn: 10, critical: 20, voltage_warn: 2, voltage_critical: 3 }, stale_after_s: 120,
  colours: { normal: '#2e9e5b', warning: '#e6c229', high: '#f08a24', critical: '#d64545', no_comm: '#8b95a1', de_energized: '#4b5563' },
};

describe('numericValues', () => {
  it('keeps finite numbers only and merges derived values without overriding measured ones', () => {
    const v = numericValues({ values: { v_pu: 1.01, comm_ok: true, extra: { a: 1 }, p_kw: NaN as unknown as number, i_unbalance_pct: 3 }, derived: { i_unbalance_pct: 9, v_unbalance_pct: 0.7 } });
    expect(v).toEqual({ v_pu: 1.01, i_unbalance_pct: 3, v_unbalance_pct: 0.7 });
  });
});

describe('formatting & colours', () => {
  it('uses field-appropriate precision', () => {
    expect(fmtVal('pf', 0.9)).toBe('0.900');
    expect(fmtVal('p_kw', 1234.567)).toBe((1235).toLocaleString());
    expect(fmtVal('v_pu', null)).toBe('–');
  });
  it('colours only abnormal classes (normal keeps the default text colour)', () => {
    expect(alertColor('normal')).toBeUndefined();
    expect(alertColor('critical')).toBe(STATUS_COLORS.critical);
    expect(alertColor('warning')).toBe(STATUS_COLORS.warning);
  });
});

describe('gauges are built from the server thresholds', () => {
  it('voltage gauge bands follow the configured limits and end at 1', () => {
    const g = gaugeSpec('v_pu', th);
    expect(g.bands[g.bands.length - 1][0]).toBe(1);
    expect(g.bands[2][1]).toBe(th.colours.normal);
    const edge = g.bands[1][0]; // boundary of warning|normal at 0.95 pu
    expect(g.min + edge * (g.max - g.min)).toBeCloseTo(0.95, 6);
  });
  it('loading gauge reflects changed thresholds', () => {
    const g = gaugeSpec('loading_pct', { ...th, loading_pct: { normal_max: 70, warning_max: 85, high_max: 95 } });
    expect(g.bands.map((b) => Math.round(b[0] * g.max))).toEqual([70, 85, 95, g.max]);
  });
});

describe('live buffer', () => {
  it('caps the length, ignores non-numeric values and out-of-order samples', () => {
    let b: ReturnType<typeof pushSample> = [];
    for (let i = 0; i < 300; i++) b = pushSample(b, i + 1, { p_kw: i, comm_ok: true, extra: {} }, 240);
    expect(b).toHaveLength(240);
    expect(b[0].t).toBe(61);
    expect(Object.keys(b[0].v)).toEqual(['p_kw']);
    const same = pushSample(b, 5, { p_kw: 1 }, 240);
    expect(same).toBe(b);
  });
});

describe('trend chart', () => {
  it('puts limit lines on the first field and limits to two axes', () => {
    const o = trendOption([{ ts: '2026-11-11T10:00:00Z', v_pu: 1, p_kw: 5 }], ['v_pu', 'p_kw', 'q_kvar'], { v_pu: [{ label: 'normal low', value: 0.95, color: '#2e9e5b' }] }) as any;
    expect(o.series).toHaveLength(2);
    expect(o.series[0].markLine.data[0].yAxis).toBe(0.95);
    expect(o.yAxis).toHaveLength(2);
  });
});
