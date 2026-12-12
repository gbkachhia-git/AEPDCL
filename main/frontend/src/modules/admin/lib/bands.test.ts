import { describe, expect, it } from 'vitest';
import { classifyLoading } from '@/lib/status';
import { DEFAULT_THRESHOLDS } from '@/lib/thresholds';
import { axisPct, buildPreviews, classifyHealthScore, classifyLoss, sampleBands, thresholdsFromValues } from './bands';

const near = (a: number, b: number, tol: number) => expect(Math.abs(a - b)).toBeLessThanOrEqual(tol);

describe('sampleBands', () => {
  it('tiles the axis exactly with run-length-encoded levels', () => {
    const bands = sampleBands((v) => classifyLoading(v, DEFAULT_THRESHOLDS), 0, 120);
    expect(bands.map((b) => b.level)).toEqual(['normal', 'warning', 'high', 'critical']);
    expect(bands[0]!.from).toBe(0);
    expect(bands.at(-1)!.to).toBe(120);
    for (let i = 1; i < bands.length; i++) expect(bands[i]!.from).toBeCloseTo(bands[i - 1]!.to, 9);
    near(bands[0]!.to, 80, 0.5);
    near(bands[1]!.to, 90, 0.5);
    near(bands[2]!.to, 100, 0.5);
  });

  it('uses the shell colour for each level and returns [] for a degenerate axis', () => {
    const bands = sampleBands(() => 'critical', 0, 10);
    expect(bands).toHaveLength(1);
    expect(bands[0]!.color).toBe('#d64545');
    expect(sampleBands(() => 'normal', 5, 5)).toEqual([]);
  });
});

describe('thresholdsFromValues / buildPreviews', () => {
  it('overlays draft values on the shell defaults and ignores non-numeric entries', () => {
    const t = thresholdsFromValues({ 'threshold.loading.normal_max': 70, 'threshold.voltage.normal_low': 'x', 'threshold.pf.min': 0.95, 'threshold.temp.dt_warn_c': 80 });
    expect(t.loading.normalMax).toBe(70);
    expect(t.voltage.normalLow).toBe(DEFAULT_THRESHOLDS.voltage.normalLow);
    expect(t.pf.min).toBe(0.95);
    expect(t.temp.dtWarnC).toBe(80);
  });

  it('classifies through the draft thresholds, so edits move the colour boundaries', () => {
    const base = buildPreviews({}).find((p) => p.id === 'loading')!;
    const edited = buildPreviews({ 'threshold.loading.normal_max': 60 }).find((p) => p.id === 'loading')!;
    expect(base.classify(70)).toBe('normal');
    expect(edited.classify(70)).toBe('warning');
    const bands = sampleBands(edited.classify, edited.min, edited.max);
    near(bands[0]!.to, 60, 0.5);
  });

  it('provides all seven previews with sensible axes and edges inside the axis', () => {
    const previews = buildPreviews({});
    expect(previews.map((p) => p.id)).toEqual(['loading', 'voltage', 'frequency', 'pf', 'temperature', 'loss', 'health']);
    for (const p of previews) {
      expect(p.max).toBeGreaterThan(p.min);
      for (const e of p.edges) {
        expect(e.value).toBeGreaterThanOrEqual(p.min);
        expect(e.value).toBeLessThanOrEqual(p.max);
      }
    }
  });

  it('widens the axis for extreme draft values', () => {
    const p = buildPreviews({ 'threshold.loading.high_max': 250 }).find((x) => x.id === 'loading')!;
    expect(p.max).toBeGreaterThanOrEqual(300);
  });
});

describe('local classifiers and axis helper', () => {
  it('feeder loss and health bands', () => {
    expect(classifyLoss(5, 10, 15)).toBe('normal');
    expect(classifyLoss(12, 10, 15)).toBe('warning');
    expect(classifyLoss(15, 10, 15)).toBe('critical');
    expect(classifyHealthScore(90, 80, 60, 40)).toBe('normal');
    expect(classifyHealthScore(70, 80, 60, 40)).toBe('warning');
    expect(classifyHealthScore(50, 80, 60, 40)).toBe('high');
    expect(classifyHealthScore(10, 80, 60, 40)).toBe('critical');
  });

  it('maps values to clamped percentages', () => {
    expect(axisPct(50, 0, 100)).toBe(50);
    expect(axisPct(-5, 0, 100)).toBe(0);
    expect(axisPct(500, 0, 100)).toBe(100);
    expect(axisPct(1, 1, 1)).toBe(0);
  });
});
