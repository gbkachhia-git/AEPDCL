/** Shared operating-condition colours and classification (docs/05 §5). */

export const STATUS_COLORS = {
  normal: '#2e9e5b',
  warning: '#e6c229',
  high: '#f08a24',
  critical: '#d64545',
  nocomm: '#8b95a1',
  deenergised: '#4b5563',
} as const

export type Level = keyof typeof STATUS_COLORS

export interface Thresholds {
  voltage: { normalLow: number; normalHigh: number; warningLow: number; warningHigh: number }
  loading: { normalMax: number; warningMax: number; highMax: number }
  frequency: { low: number; high: number; criticalLow: number; criticalHigh: number }
  pfMin: number
  tempWarnC: number
  tempCriticalC: number
}

export const DEFAULT_THRESHOLDS: Thresholds = {
  voltage: { normalLow: 0.95, normalHigh: 1.05, warningLow: 0.9, warningHigh: 1.1 },
  loading: { normalMax: 80, warningMax: 90, highMax: 100 },
  frequency: { low: 49.5, high: 50.5, criticalLow: 49.0, criticalHigh: 51.0 },
  pfMin: 0.9,
  tempWarnC: 85,
  tempCriticalC: 95,
}

const isNum = (v: unknown): v is number => typeof v === 'number' && Number.isFinite(v)

/** <80 normal · 80–90 warning · 90–100 high · >100 critical. */
export function loadingLevel(pct: number | null | undefined, t: Thresholds = DEFAULT_THRESHOLDS): Level {
  if (!isNum(pct)) return 'nocomm'
  if (pct > t.loading.highMax) return 'critical'
  if (pct > t.loading.warningMax) return 'high'
  if (pct >= t.loading.normalMax) return 'warning'
  return 'normal'
}

/** 0.95–1.05 normal · 0.90–0.95 / 1.05–1.10 warning · outside critical. ~0 pu = de-energised. */
export function voltageLevel(pu: number | null | undefined, t: Thresholds = DEFAULT_THRESHOLDS): Level {
  if (!isNum(pu)) return 'nocomm'
  if (pu < 0.05) return 'deenergised'
  const v = t.voltage
  if (pu < v.warningLow || pu > v.warningHigh) return 'critical'
  if (pu < v.normalLow || pu > v.normalHigh) return 'warning'
  return 'normal'
}

export function frequencyLevel(hz: number | null | undefined, t: Thresholds = DEFAULT_THRESHOLDS): Level {
  if (!isNum(hz)) return 'nocomm'
  const f = t.frequency
  if (hz < f.criticalLow || hz > f.criticalHigh) return 'critical'
  if (hz < f.low || hz > f.high) return 'warning'
  return 'normal'
}

export function pfLevel(pf: number | null | undefined, t: Thresholds = DEFAULT_THRESHOLDS): Level {
  if (!isNum(pf)) return 'nocomm'
  if (pf < t.pfMin - 0.1) return 'critical'
  if (pf < t.pfMin) return 'warning'
  return 'normal'
}

export function tempLevel(c: number | null | undefined, t: Thresholds = DEFAULT_THRESHOLDS): Level {
  if (!isNum(c)) return 'nocomm'
  if (c >= t.tempCriticalC) return 'critical'
  if (c >= t.tempWarnC) return 'warning'
  return 'normal'
}

export const colorForLevel = (l: Level): string => STATUS_COLORS[l]

/** Severity strings used by events / alarms / scenarios / insights. */
export function severityLevel(sev: string | null | undefined): Level {
  switch ((sev || '').toLowerCase()) {
    case 'critical':
      return 'critical'
    case 'major':
    case 'high':
      return 'high'
    case 'warning':
    case 'medium':
    case 'minor':
      return 'warning'
    case 'info':
    case 'low':
      return 'normal'
    default:
      return 'nocomm'
  }
}

export const severityColor = (sev: string | null | undefined): string => STATUS_COLORS[severityLevel(sev)]

/** Switch/breaker state colour: closed = green, open = red, anything else grey. */
export function switchStateColor(state: string | null | undefined): string {
  if (state === 'closed') return STATUS_COLORS.normal
  if (state === 'open') return STATUS_COLORS.critical
  return STATUS_COLORS.nocomm
}
