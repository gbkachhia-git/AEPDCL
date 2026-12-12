import { useMutation, useQueryClient } from '@tanstack/react-query';
import { api } from '@/lib/http';
import { useApiQuery } from '@/hooks/useApi';

export interface Live {
  ts: string;
  age_s: number | null;
  stale: boolean;
  de_energised: boolean;
  loading_pct: number | null;
  v_pu: number | null;
  p_kw: number | null;
  q_kvar: number | null;
  pf: number | null;
  temp_c: number | null;
  comm_ok: boolean | null;
  loading_class: string | null;
  voltage_class: string | null;
}

export interface AssetItem {
  asset_id: string;
  asset_type: string;
  name: string;
  status: string;
  org_unit: string | null;
  org_unit_name: string | null;
  substation_id: string | null;
  feeder_id: string | null;
  parent_asset_id: string | null;
  voltage_kv: number | null;
  rated_kva: number | null;
  rated_a: number | null;
  rated_kw: number | null;
  switch_state: string | null;
  health_score: number | null;
  health_class: string;
  comm: 'ok' | 'stale' | 'never' | 'n/a';
  live: Live | null;
  attrs: Record<string, any>;
  lat: number | null;
  lon: number | null;
  commissioned_on: string | null;
  source_system: string | null;
}

export interface Neighbour {
  asset_id: string;
  asset_type: string;
  name: string;
  connection_id: number;
  connection_type: string;
  state: string;
  normally_open: boolean;
  switch_state: string | null;
}

export interface AssetDetail extends Omit<AssetItem, 'live' | 'comm' | 'health_class'> {
  health_status: string;
  org_path: { unit_id: string; name: string; level: string }[];
  upstream: Neighbour[];
  downstream: Neighbour[];
  contained_counts: Record<string, number>;
  consumer_count: number;
  latest_telemetry: { values: Record<string, number>; stale: boolean; age_s: number | null } | null;
  open_maintenance: number;
}

export interface TreeNode {
  node_id: string;
  kind: 'org' | 'asset';
  type: string;
  label: string;
  counts?: Record<string, number>;
  child_count: number;
  children: TreeNode[] | null;
  status?: string;
}

export interface Maintenance {
  id: number;
  asset_id: string;
  ts: string;
  kind: string;
  description: string | null;
  status: 'planned' | 'in_progress' | 'completed' | 'cancelled';
  cost: number | null;
  performed_by: string | null;
  due_date: string | null;
  completed_at: string | null;
}

export interface OrgUnit {
  unit_id: string;
  name: string;
  level: string;
  parent_unit_id: string | null;
}

export const useOrgUnits = () => useApiQuery<{ items: OrgUnit[] }>('/org-units', undefined, { staleTime: 60_000 });
export const useAssetDetail = (id: string | null) => useApiQuery<AssetDetail>(`/assets/${encodeURIComponent(id ?? '')}`, undefined, { enabled: !!id });

const keyOf = (u: string) => (q: { queryKey: readonly unknown[] }) => String(q.queryKey[0]).startsWith(u);

/** Invalidate everything an asset change can affect (lists, detail, tree, dashboard). */
export function useInvalidateAssets() {
  const qc = useQueryClient();
  return () =>
    Promise.all(['/dashboard', '/assets', '/hierarchy', '/connections', '/maintenance', '/consumers'].map((p) => qc.invalidateQueries({ predicate: keyOf(p) })));
}

export function useAssetMutations() {
  const inv = useInvalidateAssets();
  const done = () => inv();
  return {
    create: useMutation({ mutationFn: (body: Record<string, any>) => api.post('/assets', body).then((r) => r.data), onSuccess: done }),
    update: useMutation({ mutationFn: ({ id, body }: { id: string; body: Record<string, any> }) => api.put(`/assets/${encodeURIComponent(id)}`, body).then((r) => r.data), onSuccess: done }),
    remove: useMutation({ mutationFn: ({ id, force }: { id: string; force?: boolean }) => api.delete(`/assets/${encodeURIComponent(id)}`, { params: { force } }).then((r) => r.data), onSuccess: done }),
    connect: useMutation({ mutationFn: (body: Record<string, any>) => api.post('/connections', body).then((r) => r.data), onSuccess: done }),
    disconnect: useMutation({ mutationFn: (id: number) => api.delete(`/connections/${id}`).then((r) => r.data), onSuccess: done }),
    switchAsset: useMutation({ mutationFn: ({ id, action, reason }: { id: string; action: 'open' | 'close'; reason?: string }) => api.post(`/assets/${encodeURIComponent(id)}/switch`, { action, reason }).then((r) => r.data), onSuccess: done }),
    addMaintenance: useMutation({ mutationFn: ({ id, body }: { id: string; body: Record<string, any> }) => api.post(`/assets/${encodeURIComponent(id)}/maintenance`, body).then((r) => r.data), onSuccess: done }),
    updateMaintenance: useMutation({ mutationFn: ({ id, body }: { id: number; body: Record<string, any> }) => api.put(`/maintenance/${id}`, body).then((r) => r.data), onSuccess: done }),
    deleteMaintenance: useMutation({ mutationFn: (id: number) => api.delete(`/maintenance/${id}`).then((r) => r.data), onSuccess: done }),
  };
}

export async function downloadCsv(url: string, params: Record<string, unknown>, fallbackName: string) {
  const res = await api.get(url, { params, responseType: 'blob' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(res.data as Blob);
  a.download = fallbackName;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(a.href);
}
