import { useQuery } from '@tanstack/react-query';
import { api } from '@/lib/http';
import { useApiQuery } from '@/hooks/useApi';

export interface RmsThresholds {
  voltage_pu: { normal: [number, number]; warning: [number, number] };
  loading_pct: { normal_max: number; warning_max: number; high_max: number };
  frequency_hz: { normal: [number, number]; critical: [number, number] };
  pf_min: number; temp_c: { warn: number; critical: number }; thd_v_pct: { warn: number; critical: number };
  unbalance_pct: { warn: number; critical: number; voltage_warn: number; voltage_critical: number }; stale_after_s: number; colours: Record<string, string>;
}
export interface RmsField { key: string; label?: string; unit?: string }
export interface RmsConfig { refresh_interval_s: number; refresh_options_s: number[]; stale_after_s: number; thresholds: RmsThresholds; fields: RmsField[] }
export interface RmsItem {
  asset_id: string; asset_type: string; name?: string | null; ts: string; last_seen_at: string; age_s: number; stale: boolean; quality: string; origin: string;
  values: Record<string, number | boolean | Record<string, unknown>>; derived: Record<string, number>; classes: Record<string, string>; level: string; color: string;
  feeder_id?: string | null; substation_id?: string | null; data_class: 'measured';
}
export interface RmsLatest { items: RmsItem[]; total: number; counts_by_level: Record<string, number>; as_of: string; stale_after_s: number; thresholds: RmsThresholds }
export interface Band { label: string; value: number; color: string }
export interface TrendDto { asset_id: string; fields: string[]; bucket: string; count: number; points: ({ ts: string } & Record<string, number | null | string>)[]; bands: Record<string, Band[]>; meta: Record<string, { label?: string; unit?: string }> }
export interface CompareDto { field: string; bucket: string; series: { asset_id: string; name?: string; points: [string, number | null][] }[]; bands: Band[]; meta: { label?: string; unit?: string } }
export interface RankDto { field: string; asset_type: string; group_by: string; aggregation: string; items: { id: string; value: number; n: number; class: string; color: string }[]; meta: { label?: string; unit?: string } }
export interface AssetDetail extends RmsItem {
  asset: { asset_id: string; asset_type: string; name: string; feeder_id: string | null; substation_id: string | null; rated_kva: number | null; rated_a: number | null; voltage_kv: number | null };
  fields: RmsField[]; thresholds: RmsThresholds;
}

export const useRmsConfig = () => useQuery({ queryKey: ['rms', 'config'], queryFn: () => api.get<RmsConfig>('/rms/config').then((r) => r.data), staleTime: 60_000 });

export function useRmsLatest(params: { asset_type?: string; substation_id?: string; feeder_id?: string; q?: string; only_violations?: boolean }, refetchMs: number | false) {
  return useApiQuery<RmsLatest>('/rms/latest', { ...params, limit: 500 }, { refetchInterval: refetchMs, placeholderData: (p) => p });
}
export const useAssetDetail = (id: string | null, refetchMs: number | false) =>
  useQuery({ queryKey: ['rms', 'asset', id], enabled: !!id, queryFn: () => api.get<AssetDetail>(`/rms/asset/${encodeURIComponent(id as string)}`).then((r) => r.data), refetchInterval: refetchMs, placeholderData: (p) => p });
export const useTrend = (assetId: string | null, fields: string[], tr: Record<string, unknown>) =>
  useApiQuery<TrendDto>('/rms/trend', { asset_id: assetId, fields: fields.join(','), ...tr }, { enabled: !!assetId && fields.length > 0 });
export const useRmsCompare = (field: string, ids: string[], tr: Record<string, unknown>) =>
  useApiQuery<CompareDto>('/rms/compare', { field, asset_ids: ids.join(','), ...tr }, { enabled: ids.length > 0 });
export const useRank = (field: string, assetType: string, groupBy: string) => useApiQuery<RankDto>('/rms/rank', { field, asset_type: assetType, group_by: groupBy, limit: 20 });
export const useAssetsLookup = (type: string, substation?: string) =>
  useApiQuery<{ items: { asset_id: string; name: string }[] }>('/assets', { type, substation_id: substation || undefined, page_size: 100, sort: 'asset_id' }, { staleTime: 120_000 });
