import { useMemo } from 'react';
import { useApiQuery } from '@/hooks/useApi';

/** Organisation levels of the utility (MSEDCL structure): DISCOM → Region → Zone → Circle → Division → Sub-division (→ Substation = asset). */
export const ORG_LEVELS = ['discom', 'region', 'zone', 'circle', 'division', 'subdivision'] as const;
export type OrgLevel = (typeof ORG_LEVELS)[number];

/** Fallback labels; the API's `level_labels` (from the simulator / GIS sync) override them when present. */
export const DEFAULT_LEVEL_LABELS: Record<string, string> = {
  discom: 'DISCOM', region: 'Region', zone: 'Zone', circle: 'Circle', division: 'Division', subdivision: 'Sub-division', substation: 'Substation',
};

/** Level order incl. the substation asset level, used to sort pickers. */
export const LEVEL_ORDER: string[] = [...ORG_LEVELS, 'substation'];

export const levelRank = (level: string): number => {
  const i = LEVEL_ORDER.indexOf(level);
  return i === -1 ? 99 : i;
};

export const levelLabel = (level: string, labels?: Record<string, string> | null): string =>
  labels?.[level] ?? DEFAULT_LEVEL_LABELS[level] ?? (level ? level.charAt(0).toUpperCase() + level.slice(1) : level);

/** Hierarchy order (DISCOM > region > zone > …), then unit id (numeric-aware). */
export function sortByLevel<T extends { level: string; unit_id: string }>(units: T[]): T[] {
  return [...units].sort((a, b) => levelRank(a.level) - levelRank(b.level) || a.unit_id.localeCompare(b.unit_id, undefined, { numeric: true }));
}

/** Level labels as served by `/org-units` (`level_labels`), merged over the defaults. */
export function useLevelLabels(): Record<string, string> {
  const q = useApiQuery<{ items: unknown[]; level_labels?: Record<string, string> }>('/org-units', undefined, { staleTime: 60_000, retry: false });
  return useMemo(() => ({ ...DEFAULT_LEVEL_LABELS, ...(q.data?.level_labels ?? {}) }), [q.data]);
}
