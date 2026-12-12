import { create } from 'zustand';
import { persist, createJSONStorage } from 'zustand/middleware';

export type RangeKey = '15m' | '1h' | '24h' | '7d' | '30d' | 'custom';

export const RANGE_OPTIONS: { key: RangeKey; label: string }[] = [
  { key: '15m', label: 'Last 15 minutes' },
  { key: '1h', label: 'Last hour' },
  { key: '24h', label: 'Last 24 hours' },
  { key: '7d', label: 'Last 7 days' },
  { key: '30d', label: 'Last 30 days' },
  { key: 'custom', label: 'Custom range' },
];

export const RANGE_MS: Record<Exclude<RangeKey, 'custom'>, number> = {
  '15m': 15 * 60_000,
  '1h': 60 * 60_000,
  '24h': 24 * 60 * 60_000,
  '7d': 7 * 24 * 60 * 60_000,
  '30d': 30 * 24 * 60 * 60_000,
};

export interface TimeRangeValue {
  range: RangeKey;
  /** ISO UTC; only meaningful when range === 'custom' */
  from: string | null;
  to: string | null;
}

interface TimeRangeState extends TimeRangeValue {
  setRange: (r: Exclude<RangeKey, 'custom'>) => void;
  setCustom: (from: string, to: string) => void;
}

export const useTimeRange = create<TimeRangeState>()(
  persist(
    (set) => ({
      range: '24h',
      from: null,
      to: null,
      setRange: (range) => set({ range, from: null, to: null }),
      setCustom: (from, to) => set({ range: 'custom', from, to }),
    }),
    {
      name: 'discom.timerange',
      storage: createJSONStorage(() => localStorage),
      partialize: (s) => ({ range: s.range, from: s.from, to: s.to }),
    },
  ),
);

/** Concrete [from,to] window for a range value. Custom ranges fall back to 24 h if incomplete/invalid. */
export function resolveTimeRange(v: TimeRangeValue, now: number = Date.now()): { from: Date; to: Date } {
  if (v.range === 'custom' && v.from && v.to) {
    const f = new Date(v.from);
    const t = new Date(v.to);
    if (!Number.isNaN(f.getTime()) && !Number.isNaN(t.getTime()) && f < t) return { from: f, to: t };
  }
  const span = v.range === 'custom' ? RANGE_MS['24h'] : RANGE_MS[v.range];
  return { from: new Date(now - span), to: new Date(now) };
}

/** Query-string params understood by every module API (docs/05 §3): `range` and, for custom, `from`/`to`. */
export function timeRangeParams(v: TimeRangeValue): Record<string, string> {
  if (v.range === 'custom' && v.from && v.to) return { range: 'custom', from: v.from, to: v.to };
  return { range: v.range === 'custom' ? '24h' : v.range };
}

export const rangeLabel = (v: TimeRangeValue): string =>
  v.range === 'custom' && v.from && v.to
    ? `${new Date(v.from).toLocaleString()} – ${new Date(v.to).toLocaleString()}`
    : RANGE_OPTIONS.find((o) => o.key === v.range)?.label ?? v.range;
