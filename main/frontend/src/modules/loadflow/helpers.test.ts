import { describe, expect, it } from 'vitest';
import { STATUS_COLORS } from '@/lib/status';
import type { LimitsDto, ProfileDto } from './api';
import { describeMod, fmt, isoToLocalInput, levelColor, levelToStatus, loadingBarOption, localInputToIso, scatterExtent, seriesLineOption, voltageProfileOption } from './helpers';

const lim: LimitsDto = {
  voltage_normal_low: 0.95, voltage_normal_high: 1.05, voltage_warning_low: 0.9, voltage_warning_high: 1.1, loading_normal_max: 80, loading_warning_max: 90, loading_high_max: 100,
  colours: { normal: '#2e9e5b', warning: '#e6c229', high: '#f08a24', critical: '#d64545', no_comm: '#8b95a1', de_energized: '#4b5563' },
};

describe('levelToStatus', () => {
  it('maps backend level strings to the shell status levels', () => {
    expect(levelToStatus('normal')).toBe('normal');
    expect(levelToStatus('energized')).toBe('normal');
    expect(levelToStatus('high')).toBe('high');
    expect(levelToStatus('critical')).toBe('critical');
    expect(levelToStatus('de_energized')).toBe('deenergised');
    expect(levelToStatus('out_of_service')).toBe('deenergised');
    expect(levelToStatus('no_comm')).toBe('nocomms');
    expect(levelToStatus(undefined)).toBe('nocomms');
  });
  it('uses the shared palette (no hard-coded colours)', () => {
    expect(levelColor('critical')).toBe(STATUS_COLORS.critical);
    expect(levelColor('warning')).toBe(STATUS_COLORS.warning);
  });
});

describe('formatting', () => {
  it('formats numbers, nulls and tiny values', () => {
    expect(fmt(null)).toBe('–');
    expect(fmt(undefined)).toBe('–');
    expect(fmt(1.23456, 2)).toBe('1.23');
    expect(fmt(0, 3)).toBe('0');
    expect(fmt(0.00000012, 3)).toMatch(/e-/);
  });
  it('round-trips datetime-local values through ISO UTC', () => {
    const iso = '2026-11-11T13:30:00.000Z';
    expect(localInputToIso(isoToLocalInput(iso))).toBe(iso);
    expect(localInputToIso('')).toBeNull();
    expect(isoToLocalInput(null)).toBe('');
  });
});

describe('chart builders', () => {
  const profile: ProfileDto = {
    data_class: 'calculated', feeder_id: 'F1', end_bus: 'B3', min_vm_pu: 0.96, limits: { normal_low: 0.95, normal_high: 1.05, warning_low: 0.9, warning_high: 1.1 },
    points: [
      { bus: 'B1', name: 'B1', distance_km: 0, vm_pu: 1.01, vm_kv: 11.1, level: 'normal' },
      { bus: 'B2', name: 'B2', distance_km: 1.5, vm_pu: 0.97, vm_kv: 10.7, level: 'normal' },
      { bus: 'B3', name: 'B3', distance_km: 3, vm_pu: 0.93, vm_kv: 10.2, level: 'warning' },
    ],
  };
  it('voltage profile carries limit lines and per-point level colours', () => {
    const o = voltageProfileOption(profile, lim) as any;
    expect(o.series[0].data).toHaveLength(3);
    expect(o.series[0].data[2].itemStyle.color).toBe(STATUS_COLORS.warning);
    expect(o.series[0].markLine.data.map((d: any) => d.yAxis)).toEqual([0.95, 1.05]);
    expect(o.yAxis.min).toBeLessThanOrEqual(0.9); // warning band is always visible
  });
  it('loading bars are coloured by level and drop null values, limits come from the thresholds', () => {
    const o = loadingBarOption([{ id: 'T1', v: 95, level: 'high' }, { id: 'T2', v: null, level: 'normal' }, { id: 'T3', v: 120, level: 'critical' }], lim) as any;
    expect(o.yAxis.data).toEqual(['T3', 'T1']);
    expect(o.series[0].markLine.data.map((d: any) => d.xAxis)).toEqual([80, 90, 100]);
  });
  it('time-series option shortens timestamps and supports a secondary axis', () => {
    const o = seriesLineOption(['2026-11-11T10:00:00Z', '2026-11-11T11:00:00Z'], [{ name: 'a', data: [1, 2] }, { name: 'b', data: [3, null], yAxisIndex: 1 }], { y1: 'MW', y2: 'pu' }) as any;
    expect(o.xAxis.data).toHaveLength(2);
    expect(o.yAxis).toHaveLength(2);
    expect(o.series[1].yAxisIndex).toBe(1);
  });
  it('scatter extent pads the data range and handles empty input', () => {
    const [lo, hi] = scatterExtent([{ calculated: 1, measured: 2 }, { calculated: 3, measured: 4 }]);
    expect(lo).toBeLessThan(1);
    expect(hi).toBeGreaterThan(4);
    expect(scatterExtent([])).toEqual([0, 1]);
  });
});

describe('describeMod', () => {
  it('renders an operation and its parameters', () => {
    expect(describeMod({ op: 'scale_load', target: 'all', factor: 1.2 })).toBe('scale_load target=all, factor=1.2');
  });
});
