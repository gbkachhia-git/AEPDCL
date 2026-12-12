/**
 * Operational-condition classification + colours (docs/05 §5). One implementation shared by every module so the
 * GIS, SLD, RMS and load-flow views always agree. Thresholds are injected (configurable in /admin/config).
 */
import { DEFAULT_THRESHOLDS, type Thresholds } from './thresholds';

export type StatusLevel = 'normal' | 'warning' | 'high' | 'critical' | 'nocomms' | 'deenergised';

export const STATUS_COLORS: Record<StatusLevel, string> = {
  normal: '#2e9e5b',
  warning: '#e6c229',
  high: '#f08a24',
  critical: '#d64545',
  nocomms: '#8b95a1',
  deenergised: '#4b5563',
};

export const STATUS_LABELS: Record<StatusLevel, string> = {
  normal: 'Normal',
  warning: 'Warning',
  high: 'High',
  critical: 'Critical',
  nocomms: 'No comms',
  deenergised: 'De-energised',
};

/** Severity order, low -> high. Used for "worst-of" roll-ups. */
export const STATUS_RANK: Record<StatusLevel, number> = {
  normal: 0,
  nocomms: 1,
  deenergised: 1,
  warning: 2,
  high: 3,
  critical: 4,
};

const isBad = (v: number | null | undefined): v is null | undefined => v == null || !Number.isFinite(v);

/** Loading % : <80 normal · 80–90 warning · 90–100 high · >100 critical (overloaded). */
export function classifyLoading(pct: number | null | undefined, t: Thresholds = DEFAULT_THRESHOLDS): StatusLevel {
  if (isBad(pct)) return 'nocomms';
  const l = t.loading;
  if (pct < l.normalMax) return 'normal';
  if (pct < l.warningMax) return 'warning';
  if (pct <= l.highMax) return 'high';
  return 'critical';
}

/** Voltage (pu): normal inside [normalLow, normalHigh]; warning inside [warningLow, warningHigh]; else critical. */
export function classifyVoltage(pu: number | null | undefined, t: Thresholds = DEFAULT_THRESHOLDS): StatusLevel {
  if (isBad(pu)) return 'nocomms';
  const v = t.voltage;
  if (pu >= v.normalLow && pu <= v.normalHigh) return 'normal';
  if (pu >= v.warningLow && pu <= v.warningHigh) return 'warning';
  return 'critical';
}

/** Frequency (Hz): normal inside [low, high]; warning inside the critical band; else critical. */
export function classifyFrequency(hz: number | null | undefined, t: Thresholds = DEFAULT_THRESHOLDS): StatusLevel {
  if (isBad(hz)) return 'nocomms';
  const f = t.frequency;
  if (hz >= f.low && hz <= f.high) return 'normal';
  if (hz >= f.criticalLow && hz <= f.criticalHigh) return 'warning';
  return 'critical';
}

/** Power factor magnitude (0–1): below the configured minimum is a warning. */
export function classifyPowerFactor(pf: number | null | undefined, t: Thresholds = DEFAULT_THRESHOLDS): StatusLevel {
  if (isBad(pf)) return 'nocomms';
  return Math.abs(pf) >= t.pf.min ? 'normal' : 'warning';
}

/** Transformer oil temperature (°C). */
export function classifyTemperature(c: number | null | undefined, t: Thresholds = DEFAULT_THRESHOLDS): StatusLevel {
  if (isBad(c)) return 'nocomms';
  if (c >= t.temp.dtCriticalC) return 'critical';
  if (c >= t.temp.dtWarnC) return 'high';
  return 'normal';
}

export const colorForLevel = (level: StatusLevel): string => STATUS_COLORS[level];
export const colorForLoading = (pct: number | null | undefined, t?: Thresholds): string =>
  STATUS_COLORS[classifyLoading(pct, t)];
export const colorForVoltage = (pu: number | null | undefined, t?: Thresholds): string =>
  STATUS_COLORS[classifyVoltage(pu, t)];
export const colorForFrequency = (hz: number | null | undefined, t?: Thresholds): string =>
  STATUS_COLORS[classifyFrequency(hz, t)];

/** Worst-of roll-up of several levels. */
export function worstLevel(levels: StatusLevel[]): StatusLevel {
  return levels.reduce<StatusLevel>((w, l) => (STATUS_RANK[l] > STATUS_RANK[w] ? l : w), 'normal');
}

/** Alert / event severity strings (backend vocabulary varies) -> status level. */
export function severityToLevel(sev: string | null | undefined): StatusLevel {
  switch ((sev || '').toLowerCase()) {
    case 'critical':
    case 'major':
      return 'critical';
    case 'high':
      return 'high';
    case 'medium':
    case 'warning':
    case 'minor':
      return 'warning';
    case 'low':
    case 'info':
    case 'normal':
    case 'ok':
      return 'normal';
    default:
      return 'nocomms';
  }
}
