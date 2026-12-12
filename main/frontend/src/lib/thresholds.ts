/**
 * Operating-limit thresholds (docs/05 §5). Defaults match the seeded `app_settings`; the live values are read
 * from `GET /settings/thresholds`. The backend response shape is not fixed by the contract, so the parser is
 * deliberately tolerant: flat dotted keys, nested objects, `[{key,value}]` arrays and `{value: x}` wrappers.
 */

export interface Thresholds {
  voltage: { normalLow: number; normalHigh: number; warningLow: number; warningHigh: number };
  loading: { normalMax: number; warningMax: number; highMax: number };
  frequency: { low: number; high: number; criticalLow: number; criticalHigh: number };
  pf: { min: number };
  loss: { feederWarnPct: number; feederCriticalPct: number };
  temp: { dtWarnC: number; dtCriticalC: number };
  staleAfterS: number;
}

export const DEFAULT_THRESHOLDS: Thresholds = {
  voltage: { normalLow: 0.95, normalHigh: 1.05, warningLow: 0.9, warningHigh: 1.1 },
  loading: { normalMax: 80, warningMax: 90, highMax: 100 },
  frequency: { low: 49.5, high: 50.5, criticalLow: 49.0, criticalHigh: 51.0 },
  pf: { min: 0.9 },
  loss: { feederWarnPct: 10, feederCriticalPct: 15 },
  temp: { dtWarnC: 85, dtCriticalC: 95 },
  staleAfterS: 120,
};

type Setter = (t: Thresholds, v: number) => void;

/** Canonical dotted key (without the optional `threshold.` prefix) -> setter. */
const KEY_MAP: Record<string, Setter> = {
  'voltage.normal_low': (t, v) => (t.voltage.normalLow = v),
  'voltage.normal_high': (t, v) => (t.voltage.normalHigh = v),
  'voltage.warning_low': (t, v) => (t.voltage.warningLow = v),
  'voltage.warning_high': (t, v) => (t.voltage.warningHigh = v),
  'loading.normal_max': (t, v) => (t.loading.normalMax = v),
  'loading.warning_max': (t, v) => (t.loading.warningMax = v),
  'loading.high_max': (t, v) => (t.loading.highMax = v),
  'frequency.low': (t, v) => (t.frequency.low = v),
  'frequency.high': (t, v) => (t.frequency.high = v),
  'frequency.critical_low': (t, v) => (t.frequency.criticalLow = v),
  'frequency.critical_high': (t, v) => (t.frequency.criticalHigh = v),
  'pf.min': (t, v) => (t.pf.min = v),
  'power_factor.min': (t, v) => (t.pf.min = v), // real backend group name (verified against MAIN-PLAT /settings/thresholds)
  'loss.feeder_warn_pct': (t, v) => (t.loss.feederWarnPct = v),
  'loss.feeder_critical_pct': (t, v) => (t.loss.feederCriticalPct = v),
  'temp.dt_warn_c': (t, v) => (t.temp.dtWarnC = v),
  'temp.dt_critical_c': (t, v) => (t.temp.dtCriticalC = v),
  'temperature.dt_warn_c': (t, v) => (t.temp.dtWarnC = v), // real backend group name
  'temperature.dt_critical_c': (t, v) => (t.temp.dtCriticalC = v),
  'telemetry.stale_after_s': (t, v) => (t.staleAfterS = v),
  'stale_after_s': (t, v) => (t.staleAfterS = v),
};

function isPlainObject(x: unknown): x is Record<string, unknown> {
  return typeof x === 'object' && x !== null && !Array.isArray(x);
}

function unwrapValue(x: unknown): unknown {
  // {value: 0.95, ...meta}  -> 0.95
  if (isPlainObject(x) && 'value' in x) return x.value;
  return x;
}

function toNumber(x: unknown): number | null {
  const v = unwrapValue(x);
  if (typeof v === 'number') return Number.isFinite(v) ? v : null;
  if (typeof v === 'string' && v.trim() !== '') {
    const n = Number(v);
    return Number.isFinite(n) ? n : null;
  }
  return null;
}

/** Flatten any supported raw shape into a map of lower-cased dotted keys -> raw value. */
export function flattenSettings(raw: unknown): Map<string, unknown> {
  const out = new Map<string, unknown>();
  const walk = (node: unknown, prefix: string) => {
    if (Array.isArray(node)) {
      for (const item of node) {
        if (isPlainObject(item) && typeof item.key === 'string') out.set(item.key.toLowerCase(), item.value);
        else walk(item, prefix);
      }
      return;
    }
    if (!isPlainObject(node)) return;
    for (const [k, v] of Object.entries(node)) {
      if ((k === 'items' || k === 'settings' || k === 'data') && (Array.isArray(v) || isPlainObject(v)) && prefix === '') {
        walk(v, prefix);
        continue;
      }
      const key = (prefix ? `${prefix}.${k}` : k).toLowerCase();
      if (isPlainObject(v) && !('value' in v)) walk(v, key);
      else out.set(key, v);
    }
  };
  walk(raw, '');
  return out;
}

/** Parse a backend thresholds payload over the defaults. Unknown / non-numeric entries are ignored. */
export function parseThresholds(raw: unknown, base: Thresholds = DEFAULT_THRESHOLDS): Thresholds {
  const t: Thresholds = JSON.parse(JSON.stringify(base));
  if (raw == null) return t;
  for (const [fullKey, value] of flattenSettings(raw)) {
    const key = fullKey.replace(/^thresholds?\./, '');
    const setter = KEY_MAP[key];
    if (!setter) continue;
    const n = toNumber(value);
    if (n !== null) setter(t, n);
  }
  return t;
}

/** True when the parsed thresholds differ from the defaults (i.e. server values were actually applied). */
export function differsFromDefaults(t: Thresholds): boolean {
  return JSON.stringify(t) !== JSON.stringify(DEFAULT_THRESHOLDS);
}
