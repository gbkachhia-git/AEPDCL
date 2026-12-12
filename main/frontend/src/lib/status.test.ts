import { describe, expect, it } from 'vitest';
import {
  STATUS_COLORS,
  classifyFrequency,
  classifyLoading,
  classifyPowerFactor,
  classifyTemperature,
  classifyVoltage,
  colorForFrequency,
  colorForLoading,
  colorForVoltage,
  severityToLevel,
  worstLevel,
} from './status';
import { DEFAULT_THRESHOLDS, type Thresholds } from './thresholds';

describe('loading classification (<80 normal · 80–90 warning · 90–100 high · >100 critical)', () => {
  it.each([
    [0, 'normal'],
    [79.99, 'normal'],
    [80, 'warning'],
    [89.99, 'warning'],
    [90, 'high'],
    [95, 'high'],
    [100, 'high'],
    [100.01, 'critical'],
    [110, 'critical'],
    [250, 'critical'],
  ])('%s %% -> %s', (pct, level) => {
    expect(classifyLoading(pct)).toBe(level);
  });

  it('treats missing / non-finite values as no comms, never as normal', () => {
    expect(classifyLoading(null)).toBe('nocomms');
    expect(classifyLoading(undefined)).toBe('nocomms');
    expect(classifyLoading(Number.NaN)).toBe('nocomms');
  });

  it('uses the task examples: 95% orange, 110% red', () => {
    expect(colorForLoading(95)).toBe('#f08a24');
    expect(colorForLoading(110)).toBe('#d64545');
  });

  it('honours configured thresholds', () => {
    const t: Thresholds = { ...DEFAULT_THRESHOLDS, loading: { normalMax: 60, warningMax: 75, highMax: 90 } };
    expect(classifyLoading(70, t)).toBe('warning');
    expect(classifyLoading(80, t)).toBe('high');
    expect(classifyLoading(91, t)).toBe('critical');
  });
});

describe('voltage classification (pu)', () => {
  it.each([
    [1.0, 'normal'],
    [0.95, 'normal'],
    [1.05, 'normal'],
    [0.949, 'warning'],
    [0.9, 'warning'],
    [1.051, 'warning'],
    [1.1, 'warning'],
    [0.899, 'critical'],
    [1.101, 'critical'],
    [0, 'critical'],
  ])('%s pu -> %s', (pu, level) => {
    expect(classifyVoltage(pu)).toBe(level);
  });

  it('missing -> nocomms', () => {
    expect(classifyVoltage(null)).toBe('nocomms');
    expect(colorForVoltage(undefined)).toBe(STATUS_COLORS.nocomms);
  });

  it('honours configured thresholds', () => {
    const t: Thresholds = { ...DEFAULT_THRESHOLDS, voltage: { normalLow: 0.97, normalHigh: 1.03, warningLow: 0.94, warningHigh: 1.06 } };
    expect(classifyVoltage(0.96, t)).toBe('warning');
    expect(classifyVoltage(0.93, t)).toBe('critical');
  });
});

describe('frequency / power factor / temperature', () => {
  it('frequency bands', () => {
    expect(classifyFrequency(50)).toBe('normal');
    expect(classifyFrequency(49.5)).toBe('normal');
    expect(classifyFrequency(49.4)).toBe('warning');
    expect(classifyFrequency(49.0)).toBe('warning');
    expect(classifyFrequency(48.9)).toBe('critical');
    expect(classifyFrequency(51.2)).toBe('critical');
    expect(colorForFrequency(50.0)).toBe(STATUS_COLORS.normal);
  });

  it('power factor uses the configured minimum and the magnitude', () => {
    expect(classifyPowerFactor(0.95)).toBe('normal');
    expect(classifyPowerFactor(-0.92)).toBe('normal');
    expect(classifyPowerFactor(0.85)).toBe('warning');
  });

  it('transformer temperature', () => {
    expect(classifyTemperature(60)).toBe('normal');
    expect(classifyTemperature(85)).toBe('high');
    expect(classifyTemperature(95)).toBe('critical');
  });
});

describe('roll-ups and severity mapping', () => {
  it('worstLevel picks the most severe', () => {
    expect(worstLevel([])).toBe('normal');
    expect(worstLevel(['normal', 'warning', 'high'])).toBe('high');
    expect(worstLevel(['normal', 'critical', 'warning'])).toBe('critical');
  });

  it('maps backend severity vocabulary', () => {
    expect(severityToLevel('Critical')).toBe('critical');
    expect(severityToLevel('major')).toBe('critical');
    expect(severityToLevel('high')).toBe('high');
    expect(severityToLevel('medium')).toBe('warning');
    expect(severityToLevel('low')).toBe('normal');
    expect(severityToLevel('???')).toBe('nocomms');
    expect(severityToLevel(null)).toBe('nocomms');
  });

  it('palette matches docs/05 §5', () => {
    expect(STATUS_COLORS).toEqual({
      normal: '#2e9e5b',
      warning: '#e6c229',
      high: '#f08a24',
      critical: '#d64545',
      nocomms: '#8b95a1',
      deenergised: '#4b5563',
    });
  });
});
