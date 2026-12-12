import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api } from '@/lib/http';
import type { LfSummary, PowerBalance, Snapshot } from '../loadflow/api';

export interface ParamDef { key: string; label: string; type: 'number' | 'boolean' | 'select' | 'text' | 'target' | `element:${string}`; default?: unknown; min?: number; max?: number; options?: string[]; help?: string }
export interface OpDef { op: string; label: string; group: string; params: ParamDef[] }
export interface CatEl { id: string; name: string; asset_id?: string | null; vn_kv?: number; p_mw?: number; sn_mva?: number; kind?: string; tap_pos?: number; closed?: boolean; normally_open?: boolean; line?: string }
export interface CatalogDto { mode: 'analysis'; ops: OpDef[]; scope: { scope: string; scope_id: string | null }; snapshot: Snapshot; elements: Record<'bus' | 'load' | 'trafo' | 'switch' | 'feeder' | 'der', CatEl[]> }
export type Mod = Record<string, unknown> & { op: string };

export interface GraphDto { nodes: { id: string; name: string; vn_kv: number; proposed: boolean; changed: boolean; vm_pu: number | null; vm_pu_base: number | null; level: string | null }[]; edges: { id: string; from: string; to: string; kind: string; proposed: boolean; closed: boolean }[] }
export interface ImpactDto {
  loss_delta_mw: number; loss_delta_pct: number | null; annual_loss_energy_delta_mwh: number; annual_loss_value_change_inr: number; annual_saving_inr: number;
  min_voltage_delta_pu: number | null; max_voltage_delta_pu: number | null; max_line_loading_delta_pct: number | null; max_trafo_loading_delta_pct: number | null;
  violations_resolved: number; violations_created: number; unserved_load_delta_mw: number; assumptions: Record<string, number>;
}
export interface CostDto { capex_inr: number; items?: { op: string; id?: string; cost_inr: number; basis?: string }[]; simple_payback_years?: number | null; [k: string]: unknown }
export interface ViolationRef { element: string; type?: string; level?: string; value?: number; [k: string]: unknown }
export interface PreviewDto {
  mode: 'analysis'; data_class: 'calculated'; scope: { scope: string; scope_id: string | null }; snapshot: Snapshot; mods: Mod[]; diff: Record<string, unknown>[]; proposed: Record<string, string[]>;
  warnings: string[]; base: { converged: boolean; summary: LfSummary; power_balance: PowerBalance }; scenario: { converged: boolean; summary: LfSummary; power_balance: PowerBalance };
  comparison: { comparable?: boolean; reason?: string; violations?: { new: ViolationRef[]; resolved: ViolationRef[] }; [k: string]: unknown } | null;
  impact: ImpactDto | null; cost: CostDto | null; graph: GraphDto; fallbacks: { element: string; reason: string }[]; assumptions: string[]; note: string;
  base_study_id?: string; scenario_study_id?: string; study?: WhatIfStudyOut;
}
export interface WhatIfStudyOut {
  study_id: string; name: string; description: string | null; scope: string; scope_id: string | null; snapshot_ts: string | null; mods: Mod[]; n_mods: number; base_study_id: string | null;
  scenario_study_id: string | null; impact: { impact: ImpactDto | null; cost: CostDto | null } | null; summary: { base: LfSummary; scenario: LfSummary; converged: boolean } | null;
  status: string; created_by: string | null; created_at: string; updated_at: string; mode: 'analysis';
}
export interface OptimiseDto { kind: string; data_class: 'calculated'; requires_human_approval?: boolean; snapshot?: Snapshot; result: Record<string, unknown> & { recommendations?: Record<string, unknown>[]; modifications?: Mod[]; warnings?: string[]; options?: Record<string, unknown>[] } }
export interface GrowthDto { data_class: 'calculated'; growth_rate: number; discount_rate: number; years: number; equivalent_load_factor: number; trajectory: number[]; note: string;
  rows: { year: number; factor: number; converged: boolean; load_mw: number | null; losses_mw: number | null; min_vm_pu: number | null; max_line_loading_pct: number | null; max_trafo_loading_pct: number | null; n_violations: number | null; n_critical: number | null; worst: { element: string; type: string; value: number } | null }[] }

export interface ScenarioReq { name?: string; description?: string; scope: string; scope_id?: string | null; ts?: string | null; mods: Mod[]; energy_price_inr_per_kwh?: number; loss_load_factor?: number; limits?: Record<string, unknown> }

export const useWhatIfMode = () => useQuery({ queryKey: ['wi', 'mode'], queryFn: () => api.get<{ statement: string; mode: string; actual_data_modifiable_here: boolean }>('/whatif/mode').then((r) => r.data), staleTime: 600_000 });
export const useCatalog = (scope: string, scopeId: string | null) =>
  useQuery({ queryKey: ['wi', 'catalog', scope, scopeId], enabled: scope === 'network' || !!scopeId, queryFn: () => api.get<CatalogDto>('/whatif/catalog', { params: { scope, scope_id: scopeId } }).then((r) => r.data), staleTime: 30_000 });
export const usePreview = () => useMutation({ mutationFn: (b: ScenarioReq) => api.post<PreviewDto>('/whatif/preview', b, { timeout: 120_000 }).then((r) => r.data) });
export const useWhatIfStudies = () => useQuery({ queryKey: ['wi', 'studies'], queryFn: () => api.get<{ items: WhatIfStudyOut[]; total: number }>('/whatif/studies', { params: { limit: 200 } }).then((r) => r.data) });
export function useWhatIfMutations() {
  const qc = useQueryClient();
  const inval = () => { qc.invalidateQueries({ queryKey: ['wi', 'studies'] }); qc.invalidateQueries({ queryKey: ['lf', 'studies'] }); };
  return {
    create: useMutation({ mutationFn: (b: ScenarioReq) => api.post<PreviewDto>('/whatif/studies', b, { timeout: 120_000 }).then((r) => r.data), onSuccess: inval }),
    update: useMutation({ mutationFn: ({ id, ...b }: ScenarioReq & { id: string }) => api.put<PreviewDto>(`/whatif/studies/${id}`, b, { timeout: 120_000 }).then((r) => r.data), onSuccess: inval }),
    remove: useMutation({ mutationFn: (id: string) => api.delete(`/whatif/studies/${id}`), onSuccess: inval }),
    duplicate: useMutation({ mutationFn: ({ id, name }: { id: string; name: string }) => api.post<PreviewDto>(`/whatif/studies/${id}/duplicate`, { name }).then((r) => r.data), onSuccess: inval }),
    merge: useMutation({ mutationFn: (b: { study_ids: string[]; name: string; policy: 'first' | 'last' }) => api.post<PreviewDto & { merge: { n_input: number[]; n_merged: number; conflicts: unknown[]; policy: string } }>('/whatif/studies/merge', b).then((r) => r.data), onSuccess: inval }),
  };
}
export const useOptimise = () => useMutation({ mutationFn: (b: { kind: string; scope: string; scope_id?: string | null; ts?: string | null; params?: Record<string, unknown> }) => api.post<OptimiseDto>('/whatif/optimise', b, { timeout: 180_000 }).then((r) => r.data) });
export const useGrowth = () => useMutation({ mutationFn: (b: { scope: string; scope_id?: string | null; ts?: string | null; growth_rate: number; years: number; discount_rate: number }) => api.post<GrowthDto>('/whatif/growth', b, { timeout: 180_000 }).then((r) => r.data) });
