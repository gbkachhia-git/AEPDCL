/** Operational level helpers for the live overlay. Colours come from the shell palette (docs/05 §5), never hard-coded here. */
import { STATUS_COLORS, STATUS_RANK, type StatusLevel } from '@/lib/status';
import type { Level, NodeLive } from './types';

const TO_STATUS: Record<Level, StatusLevel | null> = {
  normal: 'normal', warning: 'warning', high: 'high', critical: 'critical', no_comms: 'nocomms', de_energised: 'deenergised', stub: null, unknown: null,
};

export const LEVEL_LABEL: Record<Level, string> = {
  normal: 'Normal', warning: 'Warning', high: 'High loading', critical: 'Critical / overloaded', no_comms: 'No communication', de_energised: 'De-energised',
  stub: 'Outside diagram', unknown: 'No data',
};

export function levelColor(level: Level | undefined, fallback: string): string {
  const s = level ? TO_STATUS[level] : null;
  return s ? STATUS_COLORS[s] : fallback;
}

export const isDead = (l?: Level) => l === 'de_energised';

/** Level of the link between two elements: dead if either end is dead, otherwise the downstream (target) element's level. */
export function edgeLevel(s?: NodeLive, t?: NodeLive): Level | undefined {
  if (!s && !t) return undefined;
  if (s?.level === 'de_energised' || t?.level === 'de_energised') return 'de_energised';
  const usable = (n?: NodeLive) => (n && n.level !== 'unknown' && n.level !== 'stub' ? n.level : undefined);
  return usable(t) ?? usable(s) ?? t?.level ?? s?.level;
}

interface Classifier {
  loading: (v: number | null | undefined) => StatusLevel;
  voltage: (v: number | null | undefined) => StatusLevel;
  temperature: (v: number | null | undefined) => StatusLevel;
}
const FROM_STATUS: Partial<Record<StatusLevel, Level>> = { normal: 'normal', warning: 'warning', high: 'high', critical: 'critical' };

/** Re-grade an element from a fresh telemetry frame without a server round-trip (energisation/staleness stay server-side). */
export function reclassify(prev: NodeLive, patch: Record<string, number | boolean | null>, c: Classifier): NodeLive {
  const values = { ...prev.values, ...patch };
  const next: NodeLive = { ...prev, values, has_telemetry: true, stale: false, gap: false };
  if (prev.level === 'de_energised') return next; // topology decides; the full refresh will lift it
  const num = (k: string) => (typeof values[k] === 'number' ? (values[k] as number) : null);
  const parts: StatusLevel[] = [];
  if (num('loading_pct') != null) parts.push(c.loading(num('loading_pct')));
  if (num('v_pu') != null) parts.push(c.voltage(num('v_pu')));
  if (num('temp_c') != null) parts.push(c.temperature(num('temp_c')));
  const real = parts.filter((p) => p in FROM_STATUS);
  next.level = real.length ? FROM_STATUS[real.reduce((a, b) => (STATUS_RANK[b] > STATUS_RANK[a] ? b : a))]! : 'normal';
  if (values.supply_ok === false) next.level = 'de_energised';
  return next;
}
