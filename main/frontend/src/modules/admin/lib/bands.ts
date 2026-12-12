/**
 * Live colour preview of operating thresholds. The colour bands are NOT computed by duplicating the rules: the axis is
 * sampled through the shell's own classification functions (`classifyLoading`, `classifyVoltage`, …) with the DRAFT
 * thresholds injected, so the preview is exactly what GIS/SLD/RMS would show once the values are saved.
 */
import { DEFAULT_THRESHOLDS, parseThresholds, type Thresholds } from '@/lib/thresholds';
import {
  STATUS_COLORS,
  classifyFrequency,
  classifyLoading,
  classifyPowerFactor,
  classifyTemperature,
  classifyVoltage,
  type StatusLevel,
} from '@/lib/status';

export interface Band {
  level: StatusLevel;
  color: string;
  from: number;
  to: number;
}

/** Run-length encode `classify` sampled over [min, max]. Bands tile the axis exactly (no gaps). */
export function sampleBands(classify: (v: number) => StatusLevel, min: number, max: number, steps = 600): Band[] {
  if (!(max > min) || steps < 2) return [];
  const bands: Band[] = [];
  const dx = (max - min) / steps;
  let current: Band | null = null;
  for (let i = 0; i < steps; i++) {
    const mid = min + (i + 0.5) * dx; // classify the centre of each slice
    const level = classify(mid);
    if (current && current.level === level) {
      current.to = min + (i + 1) * dx;
    } else {
      current = { level, color: STATUS_COLORS[level], from: min + i * dx, to: min + (i + 1) * dx };
      bands.push(current);
    }
  }
  if (bands.length) {
    bands[0]!.from = min;
    bands[bands.length - 1]!.to = max;
  }
  return bands;
}

/** Build a `Thresholds` object from the draft values (flat `threshold.*` keys) over the shell defaults. */
export function thresholdsFromValues(values: Record<string, unknown>): Thresholds {
  const flat: Record<string, number> = {};
  for (const [k, v] of Object.entries(values)) if (typeof v === 'number' && Number.isFinite(v)) flat[k] = v;
  return parseThresholds(flat, DEFAULT_THRESHOLDS);
}

export interface PreviewDef {
  id: string;
  title: string;
  unit: string;
  min: number;
  max: number;
  /** probe-input step + decimals used when printing boundaries */
  step: number;
  decimals: number;
  classify: (v: number) => StatusLevel;
  /** threshold edges to print under the strip (value + which setting key it belongs to) */
  edges: { value: number; key: string }[];
}

const clamp = (v: number, lo: number, hi: number) => Math.min(hi, Math.max(lo, v));

/** Feeder loss % (no shell classifier exists for it): below warn = normal, to critical = warning, above = critical. */
export const classifyLoss = (pct: number, warn: number, critical: number): StatusLevel =>
  pct < warn ? 'normal' : pct < critical ? 'warning' : 'critical';

/** Health score: ≥ good normal · ≥ fair warning · ≥ poor high · below critical. */
export const classifyHealthScore = (score: number, good: number, fair: number, poor: number): StatusLevel =>
  score >= good ? 'normal' : score >= fair ? 'warning' : score >= poor ? 'high' : 'critical';

/** All threshold previews for the draft. Axis ranges widen automatically when the user types an extreme value. */
export function buildPreviews(values: Record<string, unknown>): PreviewDef[] {
  const t = thresholdsFromValues(values);
  const num = (k: string, fallback: number) => (typeof values[k] === 'number' && Number.isFinite(values[k] as number) ? (values[k] as number) : fallback);
  const out: PreviewDef[] = [];

  out.push({
    id: 'loading',
    title: 'Loading',
    unit: '%',
    min: 0,
    max: Math.max(120, Math.ceil((t.loading.highMax * 1.2) / 10) * 10),
    step: 1,
    decimals: 0,
    classify: (v) => classifyLoading(v, t),
    edges: [
      { value: t.loading.normalMax, key: 'threshold.loading.normal_max' },
      { value: t.loading.warningMax, key: 'threshold.loading.warning_max' },
      { value: t.loading.highMax, key: 'threshold.loading.high_max' },
    ],
  });

  const vLo = Math.min(0.8, t.voltage.warningLow - 0.05);
  const vHi = Math.max(1.2, t.voltage.warningHigh + 0.05);
  out.push({
    id: 'voltage',
    title: 'Voltage',
    unit: 'pu',
    min: round(vLo, 2),
    max: round(vHi, 2),
    step: 0.01,
    decimals: 3,
    classify: (v) => classifyVoltage(v, t),
    edges: [
      { value: t.voltage.warningLow, key: 'threshold.voltage.warning_low' },
      { value: t.voltage.normalLow, key: 'threshold.voltage.normal_low' },
      { value: t.voltage.normalHigh, key: 'threshold.voltage.normal_high' },
      { value: t.voltage.warningHigh, key: 'threshold.voltage.warning_high' },
    ],
  });

  out.push({
    id: 'frequency',
    title: 'Frequency',
    unit: 'Hz',
    min: round(Math.min(48.5, t.frequency.criticalLow - 0.5), 1),
    max: round(Math.max(51.5, t.frequency.criticalHigh + 0.5), 1),
    step: 0.1,
    decimals: 2,
    classify: (v) => classifyFrequency(v, t),
    edges: [
      { value: t.frequency.criticalLow, key: 'threshold.frequency.critical_low' },
      { value: t.frequency.low, key: 'threshold.frequency.low' },
      { value: t.frequency.high, key: 'threshold.frequency.high' },
      { value: t.frequency.criticalHigh, key: 'threshold.frequency.critical_high' },
    ],
  });

  out.push({
    id: 'pf',
    title: 'Power factor',
    unit: '',
    min: 0.5,
    max: 1,
    step: 0.01,
    decimals: 2,
    classify: (v) => classifyPowerFactor(v, t),
    edges: [{ value: t.pf.min, key: 'threshold.pf.min' }],
  });

  out.push({
    id: 'temperature',
    title: 'Transformer temperature',
    unit: '°C',
    min: 40,
    max: Math.max(120, Math.ceil((t.temp.dtCriticalC * 1.2) / 10) * 10),
    step: 1,
    decimals: 0,
    classify: (v) => classifyTemperature(v, t),
    edges: [
      { value: t.temp.dtWarnC, key: 'threshold.temp.dt_warn_c' },
      { value: t.temp.dtCriticalC, key: 'threshold.temp.dt_critical_c' },
    ],
  });

  out.push({
    id: 'loss',
    title: 'Feeder losses',
    unit: '%',
    min: 0,
    max: Math.max(25, Math.ceil((t.loss.feederCriticalPct * 1.5) / 5) * 5),
    step: 0.5,
    decimals: 1,
    classify: (v) => classifyLoss(v, t.loss.feederWarnPct, t.loss.feederCriticalPct),
    edges: [
      { value: t.loss.feederWarnPct, key: 'threshold.loss.feeder_warn_pct' },
      { value: t.loss.feederCriticalPct, key: 'threshold.loss.feeder_critical_pct' },
    ],
  });

  const good = num('health.good_min', 80);
  const fair = num('health.fair_min', 60);
  const poor = num('health.poor_min', 40);
  out.push({
    id: 'health',
    title: 'Asset health score',
    unit: '',
    min: 0,
    max: 100,
    step: 1,
    decimals: 0,
    classify: (v) => classifyHealthScore(v, good, fair, poor),
    edges: [
      { value: poor, key: 'health.poor_min' },
      { value: fair, key: 'health.fair_min' },
      { value: good, key: 'health.good_min' },
    ],
  });

  return out.map((p) => ({ ...p, min: Math.min(p.min, ...p.edges.map((e) => e.value - (p.max - p.min) * 0.02)), max: Math.max(p.max, ...p.edges.map((e) => e.value + (p.max - p.min) * 0.02)) }));
}

function round(v: number, d: number): number {
  const f = 10 ** d;
  return Math.round(v * f) / f;
}

/** Percent position of `v` on an axis (clamped 0–100). */
export const axisPct = (v: number, min: number, max: number): number => (max > min ? clamp(((v - min) / (max - min)) * 100, 0, 100) : 0);
