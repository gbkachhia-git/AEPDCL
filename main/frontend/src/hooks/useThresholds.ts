import { useMemo } from 'react';
import { useQuery } from '@tanstack/react-query';
import { api } from '@/lib/http';
import { useAuth } from '@/stores/auth';
import { DEFAULT_THRESHOLDS, parseThresholds, type Thresholds } from '@/lib/thresholds';
import {
  classifyFrequency,
  classifyLoading,
  classifyPowerFactor,
  classifyTemperature,
  classifyVoltage,
  colorForLevel,
  type StatusLevel,
} from '@/lib/status';

export interface ThresholdsApi {
  thresholds: Thresholds;
  /** `server` once /settings/thresholds loaded successfully, otherwise built-in defaults. */
  source: 'server' | 'defaults';
  isLoading: boolean;
  error: Error | null;
  classify: {
    loading: (pct: number | null | undefined) => StatusLevel;
    voltage: (pu: number | null | undefined) => StatusLevel;
    frequency: (hz: number | null | undefined) => StatusLevel;
    powerFactor: (pf: number | null | undefined) => StatusLevel;
    temperature: (c: number | null | undefined) => StatusLevel;
  };
  color: {
    loading: (pct: number | null | undefined) => string;
    voltage: (pu: number | null | undefined) => string;
    frequency: (hz: number | null | undefined) => string;
  };
}

/** Operating limits from `/settings/thresholds` (cached 60 s) with built-in defaults as fallback. */
export function useThresholds(): ThresholdsApi {
  const authed = useAuth((s) => s.status === 'authenticated');
  const q = useQuery({
    queryKey: ['settings', 'thresholds'],
    queryFn: () => api.get('/settings/thresholds').then((r) => r.data as unknown),
    enabled: authed,
    staleTime: 60_000,
    retry: false,
  });
  const thresholds = useMemo(() => (q.isSuccess ? parseThresholds(q.data) : DEFAULT_THRESHOLDS), [q.isSuccess, q.data]);
  return useMemo<ThresholdsApi>(() => {
    const classify = {
      loading: (v: number | null | undefined) => classifyLoading(v, thresholds),
      voltage: (v: number | null | undefined) => classifyVoltage(v, thresholds),
      frequency: (v: number | null | undefined) => classifyFrequency(v, thresholds),
      powerFactor: (v: number | null | undefined) => classifyPowerFactor(v, thresholds),
      temperature: (v: number | null | undefined) => classifyTemperature(v, thresholds),
    };
    return {
      thresholds,
      source: q.isSuccess ? 'server' : 'defaults',
      isLoading: q.isLoading,
      error: (q.error as Error | null) ?? null,
      classify,
      color: {
        loading: (v) => colorForLevel(classify.loading(v)),
        voltage: (v) => colorForLevel(classify.voltage(v)),
        frequency: (v) => colorForLevel(classify.frequency(v)),
      },
    };
  }, [thresholds, q.isSuccess, q.isLoading, q.error]);
}
