import { describe, expect, it } from 'vitest';
import { DEFAULT_THRESHOLDS, differsFromDefaults, flattenSettings, parseThresholds } from './thresholds';

describe('parseThresholds', () => {
  it('returns defaults for null / empty / garbage', () => {
    expect(parseThresholds(null)).toEqual(DEFAULT_THRESHOLDS);
    expect(parseThresholds({})).toEqual(DEFAULT_THRESHOLDS);
    expect(parseThresholds('nope')).toEqual(DEFAULT_THRESHOLDS);
    expect(parseThresholds(42)).toEqual(DEFAULT_THRESHOLDS);
  });

  it('parses flat dotted app_settings keys', () => {
    const t = parseThresholds({
      'threshold.voltage.normal_low': 0.96,
      'threshold.voltage.warning_high': 1.12,
      'threshold.loading.normal_max': 70,
      'threshold.frequency.critical_low': 48.5,
      'threshold.pf.min': 0.92,
      'telemetry.stale_after_s': 300,
    });
    expect(t.voltage.normalLow).toBe(0.96);
    expect(t.voltage.warningHigh).toBe(1.12);
    expect(t.voltage.normalHigh).toBe(1.05); // untouched default
    expect(t.loading.normalMax).toBe(70);
    expect(t.frequency.criticalLow).toBe(48.5);
    expect(t.pf.min).toBe(0.92);
    expect(t.staleAfterS).toBe(300);
  });

  it('parses nested objects', () => {
    const t = parseThresholds({ threshold: { voltage: { normal_high: 1.04 }, loading: { warning_max: 85, high_max: 95 } } });
    expect(t.voltage.normalHigh).toBe(1.04);
    expect(t.loading.warningMax).toBe(85);
    expect(t.loading.highMax).toBe(95);
  });

  it('parses a [{key,value}] array, with or without an items wrapper', () => {
    const arr = [
      { key: 'threshold.loading.normal_max', value: 75 },
      { key: 'threshold.temp.dt_warn_c', value: 80 },
    ];
    expect(parseThresholds(arr).loading.normalMax).toBe(75);
    expect(parseThresholds({ items: arr, total: 2 }).temp.dtWarnC).toBe(80);
  });

  it('unwraps {value: x} setting objects and numeric strings', () => {
    const t = parseThresholds({
      'threshold.voltage.normal_low': { value: '0.94', category: 'threshold', description: 'x' },
      'threshold.loading.high_max': '105',
    });
    expect(t.voltage.normalLow).toBe(0.94);
    expect(t.loading.highMax).toBe(105);
  });

  it('ignores unknown keys and non-numeric values', () => {
    const t = parseThresholds({ 'threshold.loading.normal_max': 'abc', 'threshold.unknown.key': 5, 'alerts.dedupe_window_s': 300 });
    expect(t).toEqual(DEFAULT_THRESHOLDS);
  });

  it('does not mutate the defaults', () => {
    parseThresholds({ 'threshold.loading.normal_max': 10 });
    expect(DEFAULT_THRESHOLDS.loading.normalMax).toBe(80);
  });

  it('differsFromDefaults detects applied server values', () => {
    expect(differsFromDefaults(parseThresholds({}))).toBe(false);
    expect(differsFromDefaults(parseThresholds({ 'threshold.pf.min': 0.95 }))).toBe(true);
  });
});

describe('real backend payload (captured from MAIN-PLAT GET /settings/thresholds, 2026-11-11)', () => {
  const REAL = {
    voltage: { normal_low: 0.93, normal_high: 1.06, warning_low: 0.88, warning_high: 1.12 },
    loading: { normal_max: 75, warning_max: 88, high_max: 105 },
    frequency: { low: 49.6, high: 50.4, critical_low: 49.1, critical_high: 50.9 },
    power_factor: { min: 0.95 },
    loss: { feeder_warn_pct: 11, feeder_critical_pct: 16 },
    temperature: { dt_warn_c: 80, dt_critical_c: 90 },
    health: { good_min: 80, fair_min: 60, poor_min: 40 },
    telemetry: { stale_after_s: 200 },
    colors: { normal: '#2e9e5b', warning: '#e6c229', high: '#f08a24', critical: '#d64545', no_comms: '#8b95a1', de_energised: '#4b5563' },
    data_class: 'configuration',
  };

  it('maps every group, including the real names power_factor.* and temperature.*', () => {
    const t = parseThresholds(REAL);
    expect(t.voltage).toEqual({ normalLow: 0.93, normalHigh: 1.06, warningLow: 0.88, warningHigh: 1.12 });
    expect(t.loading).toEqual({ normalMax: 75, warningMax: 88, highMax: 105 });
    expect(t.frequency).toEqual({ low: 49.6, high: 50.4, criticalLow: 49.1, criticalHigh: 50.9 });
    expect(t.pf.min).toBe(0.95);
    expect(t.loss).toEqual({ feederWarnPct: 11, feederCriticalPct: 16 });
    expect(t.temp).toEqual({ dtWarnC: 80, dtCriticalC: 90 });
    expect(t.staleAfterS).toBe(200);
  });

  it('ignores the non-threshold groups (health, colors, data_class) without error', () => {
    const t = parseThresholds({ ...REAL, voltage: undefined, loading: undefined, frequency: undefined, power_factor: undefined, loss: undefined, temperature: undefined, telemetry: undefined });
    expect(t).toEqual(DEFAULT_THRESHOLDS);
  });
});

describe('flattenSettings', () => {
  it('lower-cases keys and keeps wrapped values', () => {
    const m = flattenSettings({ 'Threshold.Loading.Normal_Max': { value: 1 } });
    expect(m.get('threshold.loading.normal_max')).toEqual({ value: 1 });
  });
});
