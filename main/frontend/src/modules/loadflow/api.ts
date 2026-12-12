import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api } from '@/lib/http';

/* ------------------------------------------------------------------ types (shapes of /loadflow/*, all `calculated`) */
export interface Snapshot {
  mode: 'latest' | 'historical';
  requested_ts: string | null;
  tolerance_min: number;
  telemetry_assets: number;
  oldest_sample: string | null;
  newest_sample: string | null;
  dt_loads_measured: number;
  dt_loads_total: number;
}
export interface BusRow {
  bus: string; name: string; asset_id: string | null; vn_kv: number; kind: string; vm_pu: number | null; va_deg: number | null;
  vm_kv: number | null; p_mw: number | null; q_mvar: number | null; status: string; level: string; in_focus?: boolean;
  substation_id?: string | null; proposed?: boolean;
}
export interface LineRow {
  line: string; asset_id: string | null; feeder_id: string | null; from_bus: string; to_bus: string; p_from_mw: number | null; q_from_mvar: number | null;
  p_to_mw: number | null; q_to_mvar: number | null; pl_mw: number | null; ql_mvar: number | null; i_ka: number | null; loading_percent: number | null;
  vm_from_pu: number | null; vm_to_pu: number | null; status: string; level: string; length_km: number; in_focus?: boolean; proposed?: boolean;
}
export interface TrafoRow {
  trafo: string; asset_id: string | null; kind: 'power' | 'distribution'; feeder_id: string | null; hv_bus: string; lv_bus: string; sn_mva: number;
  tap_pos: number; p_hv_mw: number | null; q_hv_mvar: number | null; p_lv_mw: number | null; q_lv_mvar: number | null; pl_mw: number | null;
  ql_mvar: number | null; loading_percent: number | null; status: string; level: string; in_focus?: boolean; proposed?: boolean;
}
export interface LoadRow { load: string; asset_id: string | null; bus: string; feeder_id: string | null; p_mw: number; q_mvar: number; served: boolean; requested_p_mw: number; in_focus?: boolean }
export interface SourceRow { source: string; kind: string; asset_id: string | null; p_mw: number; q_mvar: number; share_pct: number; served_load_mw: number | null; loss_mw: number | null }
export interface LoadAttribution { load: string; asset_id: string | null; bus: string; p_mw: number; sources: { source: string; p_mw: number; share_pct: number }[] }
export interface Violation { element: string; element_kind: string; asset_id: string | null; type: string; value: number; limit: number; level: string; unit: string }
export interface PowerBalance {
  generation_mw: number; load_mw: number; losses_mw: number; mismatch_mw: number; generation_mvar: number; load_mvar: number; losses_mvar: number;
  mismatch_mvar: number; unserved_load_mw: number; loss_pct_of_generation: number | null;
}
export interface LfSummary {
  n_buses: number; n_energized_buses: number; n_de_energized_buses: number; n_lines: number; n_trafos: number; total_load_mw: number; total_load_mvar: number;
  total_generation_mw: number; losses_mw: number; losses_mvar: number; unserved_load_mw: number; min_vm_pu: number | null; max_vm_pu: number | null;
  avg_vm_pu: number | null; max_line_loading_pct: number | null; max_trafo_loading_pct: number | null; n_violations: number; n_critical: number;
}
export interface FeederLoss { feeder_id: string; p_mw: number; q_mvar: number; line_p_mw: number; trafo_p_mw: number; load_mw: number; loss_pct: number | null }
export interface LfResult {
  data_class: 'calculated'; converged: boolean; iterations: number | null; runtime_ms: number | null; warnings: string[]; errors: { code: string; message: string }[];
  options: Record<string, unknown>; limits: LimitsDto; summary: LfSummary; bus_results: BusRow[]; line_results: LineRow[]; trafo_results: TrafoRow[];
  load_results: LoadRow[]; der_results: { der: string; asset_id: string | null; kind: string; bus: string; p_mw: number; q_mvar: number; in_service: boolean }[];
  ext_grid_results: { ext_grid: string; bus: string; asset_id: string | null; p_mw: number; q_mvar: number; energized: boolean }[];
  source_contribution: SourceRow[]; power_balance: PowerBalance; violations: Violation[]; load_attribution: LoadAttribution[];
  losses: { total_p_mw: number; total_q_mvar: number; by_feeder: FeederLoss[]; by_trafo: { trafo: string; kind: string; p_mw: number; q_mvar: number; loading_percent: number | null }[] };
  diagnostics?: unknown;
}
export interface LimitsDto {
  voltage_normal_low: number; voltage_normal_high: number; voltage_warning_low: number; voltage_warning_high: number;
  loading_normal_max: number; loading_warning_max: number; loading_high_max: number; colours: Record<string, string>;
  [k: string]: unknown;
}
export interface StudyOut {
  study_id: string; name: string; description: string | null; kind: string; scope: string; scope_id: string | null; snapshot_ts: string | null; status: string;
  converged: boolean; is_baseline: boolean; parent_study_id: string | null; summary: Record<string, number | null> | null; mods: unknown[] | null;
  runtime_ms: number | null; created_by: string | null; created_at: string;
}
export interface RunView {
  study_id: string | null; data_class: 'calculated'; converged: boolean; scope: { scope: string; scope_id: string | null; substation_id?: string };
  snapshot: Snapshot; fallbacks: { element: string; reason: string }[]; assumptions: string[]; warnings: string[]; timings_ms: Record<string, number>;
  mods: Record<string, unknown>[]; diff: Record<string, unknown>[]; proposed: Record<string, string[]>; focus_counts: Record<string, number>;
  result: LfResult; study?: StudyOut;
}
export interface ScopesDto {
  substations: { asset_id: string; name: string; rated_kva: number | null; feeders: { asset_id: string; name: string; substation_id: string; rated_a: number | null }[] }[];
  feeders: { asset_id: string; name: string; substation_id: string; rated_a: number | null }[];
  network_scope_allowed: boolean;
  telemetry_coverage: { from: string | null; to: string | null; rows: number; assets_reporting: number };
  limits: LimitsDto; snapshot_tolerance_min: number;
}
export interface RunRequest {
  scope: 'network' | 'substation' | 'feeder'; scope_id?: string | null; ts?: string | null; name?: string; description?: string; save?: boolean; baseline?: boolean;
  options?: Record<string, unknown>; limits?: Record<string, unknown>; build_options?: Record<string, unknown>; include_tracing?: boolean;
}
export interface ProfilePoint { bus: string; name: string; distance_km: number | null; vm_pu: number | null; vm_kv: number | null; level: string }
export interface ProfileDto { data_class: 'calculated'; feeder_id: string; end_bus: string; points: ProfilePoint[]; min_vm_pu: number | null; limits: { normal_low: number; normal_high: number; warning_low: number; warning_high: number } }
export interface TimeseriesDto {
  data_class: 'calculated'; mode: 'measured' | 'fast'; scope: { scope: string; scope_id: string | null }; step_min: number; timestamps: string[]; converged: boolean[];
  errors: (string | null)[]; study_id: string | null; runtime_ms: number;
  series: Record<'load_mw' | 'generation_mw' | 'losses_mw' | 'min_vm_pu' | 'max_vm_pu' | 'max_line_loading_pct' | 'max_trafo_loading_pct' | 'n_violations' | 'unserved_load_mw' | 'grid_import_mw' | 'der_mw', (number | null)[]>;
  bus_vm_pu: Record<string, (number | null)[]>; trafo_loading_pct: Record<string, (number | null)[]>; line_loading_pct: Record<string, (number | null)[]>;
  source_p_mw: Record<string, (number | null)[]>;
  measured: { data_class: 'measured'; ptr_lv_p_mw: (number | null)[]; dt_p_mw: (number | null)[]; calculated_ptr_lv_p_mw: (number | null)[] | null; note: string };
  element_names: Record<string, string>; fallback_steps: number[]; limits: LimitsDto;
}
export interface ValidationMetric {
  metric: string; unit: string; n: number; independent: boolean; bias?: number; mae?: number; rmse?: number; max_abs_error?: number; mean_abs_measured?: number;
  mae_pct_of_measured?: number | null; note?: string; worst?: { asset_id: string; calculated: number; measured: number; error: number }[];
  points?: { asset_id: string; calculated: number; measured: number }[];
}
export interface ValidationDto { data_class: 'calculated'; compared_with: 'measured'; reference_ts: string | null; telemetry_assets: number; metrics: ValidationMetric[]; summary: { n_metrics: number; worst_relative_mae_pct: number | null }; notes: string[] }
export interface CompareDto {
  data_class: 'calculated'; labels: string[]; study_ids: string[]; converged: boolean[]; baseline: string;
  headline: { metric: string; values: (number | null)[]; delta_vs_base: (number | null)[] }[];
  buses: CmpRow[]; lines: CmpRow[]; trafos: CmpRow[]; loads: CmpRow[]; sources: CmpRow[];
}
export type CmpRow = { id: string; asset_id: string | null; in_all: boolean } & Record<string, unknown>;
export interface FaultsDto {
  data_class: 'calculated'; case: string; result: { buses: Record<string, unknown>[]; duty_violations?: Record<string, unknown>[]; warnings?: string[]; assumptions?: string[]; standard?: string }; note: string;
}

/* ------------------------------------------------------------------ hooks */
export const useScopes = () => useQuery({ queryKey: ['lf', 'scopes'], queryFn: () => api.get<ScopesDto>('/loadflow/scopes').then((r) => r.data), staleTime: 60_000 });

export const useRunLoadFlow = () => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (req: RunRequest) => api.post<RunView>('/loadflow/run', req).then((r) => r.data),
    onSuccess: (r) => {
      if (r.study?.is_baseline || r.study?.status) qc.invalidateQueries({ queryKey: ['lf', 'studies'] });
    },
  });
};

export const useStudies = (kind?: string) =>
  useQuery({ queryKey: ['lf', 'studies', kind ?? 'all'], queryFn: () => api.get<{ items: StudyOut[]; total: number }>('/loadflow/studies', { params: { kind, limit: 200 } }).then((r) => r.data) });

export function useStudyMutations() {
  const qc = useQueryClient();
  const inval = () => qc.invalidateQueries({ queryKey: ['lf', 'studies'] });
  return {
    patch: useMutation({ mutationFn: ({ id, ...body }: { id: string; name?: string; is_baseline?: boolean; saved?: boolean; description?: string }) => api.patch<StudyOut>(`/loadflow/studies/${id}`, body).then((r) => r.data), onSuccess: inval }),
    remove: useMutation({ mutationFn: (id: string) => api.delete(`/loadflow/studies/${id}`), onSuccess: inval }),
  };
}

export const loadStudy = (id: string) => api.get<RunView & { timeseries?: TimeseriesDto }>(`/loadflow/studies/${id}`).then((r) => r.data);
export const useProfile = (studyId: string | null | undefined, feederId: string | null | undefined) =>
  useQuery({ queryKey: ['lf', 'profile', studyId, feederId], enabled: !!studyId && !!feederId, queryFn: () => api.get<ProfileDto>(`/loadflow/studies/${studyId}/profile`, { params: { feeder_id: feederId } }).then((r) => r.data) });
export const useValidation = (studyId: string | null | undefined, enabled = true) =>
  useQuery({ queryKey: ['lf', 'validation', studyId], enabled: !!studyId && enabled, queryFn: () => api.get<ValidationDto>(`/loadflow/studies/${studyId}/validation`).then((r) => r.data), retry: false });
export const useCompare = () => useMutation({ mutationFn: (b: { study_ids: string[]; labels?: string[] }) => api.post<CompareDto>('/loadflow/compare', b).then((r) => r.data) });
export const useTimeseries = () =>
  useMutation({ mutationFn: (b: { scope: string; scope_id?: string | null; from: string; to: string; step_min: number; mode: 'measured' | 'fast'; name?: string; save?: boolean; limits?: Record<string, unknown> }) => api.post<TimeseriesDto>('/loadflow/timeseries', b, { timeout: 180_000 }).then((r) => r.data) });
export const useFaults = () => useMutation({ mutationFn: (p: { scope: string; scope_id?: string | null; case: 'max' | 'min' }) => api.get<FaultsDto>('/loadflow/faults', { params: p }).then((r) => r.data) });

/** Authenticated file download (PDF / XLSX / CSV / ZIP / JSON) through the shared axios client. */
export async function downloadFile(url: string, params?: Record<string, unknown>): Promise<void> {
  const r = await api.get(url, { params, responseType: 'blob', timeout: 120_000 });
  const cd = String(r.headers['content-disposition'] ?? '');
  const m = /filename="?([^";]+)"?/i.exec(cd);
  const a = document.createElement('a');
  a.href = URL.createObjectURL(r.data as Blob);
  a.download = m?.[1] ?? 'export';
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 2000);
}
