import { useApiQuery } from '@/hooks/useApi';
import { api } from '@/lib/http';
import { timeRangeParams, useTimeRange } from '@/stores/timeRange';
import type { Insights, Summary, Timeseries } from './types';

/** Refresh period: `dashboard.refresh_s` (admin setting) — fetched once, falls back to 5 s. */
export function useRefreshMs(): number {
  const q = useApiQuery<{ key: string; value: unknown }[]>('/settings', { category: 'dashboard' }, { staleTime: 60_000, retry: false });
  const row = (Array.isArray(q.data) ? q.data : (q.data as any)?.items ?? []).find?.((r: any) => r.key === 'dashboard.refresh_s');
  const s = Number(row?.value);
  return (Number.isFinite(s) && s >= 1 ? s : 5) * 1000;
}

export function useRangeParams() {
  const { range, from, to } = useTimeRange();
  return timeRangeParams({ range, from, to });
}

export function useDashboardSummary() {
  const params = useRangeParams();
  const refetchInterval = useRefreshMs();
  return useApiQuery<Summary>('/dashboard/summary', params, { refetchInterval, placeholderData: (p) => p });
}

export function useDashboardSeries() {
  const params = useRangeParams();
  const refetchInterval = useRefreshMs() * 4;
  return useApiQuery<Timeseries>('/dashboard/timeseries', params, { refetchInterval, placeholderData: (p) => p });
}

export function useDashboardInsights() {
  return useApiQuery<Insights>('/dashboard/insights', undefined, {
    // poll quickly while the first computation runs, then every minute
    refetchInterval: (q) => (q.state.data && q.state.data.status === 'ready' && !q.state.data.refreshing ? 60_000 : 4_000),
    placeholderData: (p) => p,
  });
}

/** Download a snapshot (PDF / XLSX / CSV) of the dashboard for the selected range + view. */
export async function downloadSnapshot(format: 'pdf' | 'xlsx' | 'csv', params: Record<string, string>, view: string): Promise<void> {
  const res = await api.get('/dashboard/export', { params: { ...params, format, view }, responseType: 'blob' });
  const cd = String(res.headers['content-disposition'] ?? '');
  const name = /filename="?([^";]+)"?/.exec(cd)?.[1] ?? `dashboard.${format}`;
  const url = URL.createObjectURL(res.data as Blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = name;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}
