/** API shapes of /analytics/* (docs/05 §7 ANALYTICS). Fields are optional where the backend may legitimately return null. */
export interface WindowInfo {
  label: string;
  from: string;
  to: string;
  hours: number;
  coverage_pct: number;
  requested_hours?: number;
  warnings: string[];
}
export interface CacheMeta { computed_at: string; age_s: number; cached: boolean; compute_ms?: number }
export type Sev = 'critical' | 'warning' | 'normal' | 'unknown';

export interface LossKpis {
  input_kwh: number; billed_kwh: number | null; delivered_to_meters_kwh: number | null; total_loss_kwh: number | null; total_loss_pct: number | null;
  technical_kwh: number | null; technical_pct: number | null; commercial_kwh: number | null; commercial_pct: number | null; atc_loss_pct: number | null;
  severity: Sev; suspected_cause: string; flags: string[]; technical_breakdown: Record<string, number>;
}
export interface RegionRow {
  id: string; name: string; level: string; n_substations: number; input_kwh: number; billed_kwh: number | null; technical_kwh: number | null;
  total_loss_kwh?: number; total_loss_pct?: number; technical_pct?: number; commercial_kwh?: number; commercial_pct?: number; atc_loss_pct?: number; severity: Sev;
}
export interface StageValidation { measured_kwh: number; estimated_kwh: number; error_pct: number | null; what: string; n_substations?: number; n_feeders?: number; n_dts?: number }
export interface LossSummary {
  data_class: string; scope: { kind: string; id: string; name: string }; window: WindowInfo; kpis: LossKpis;
  by_level: Record<string, { count: number; critical: number; warning: number; normal: number; unknown: number }>;
  regions: Record<'region' | 'zone' | 'circle' | 'division', RegionRow[]>;
  validation: { ptr_stage: StageValidation; line_stage: StageValidation; dt_stage: StageValidation; transformer_loss_data: Record<string, number> };
  billing: { month: string; rows: number; basis: string; ratio_mean: number | null };
  excluded: { id: string; level: string; reason: string }[]; warnings: string[];
  thresholds_pct: Record<string, { warning: number; critical: number }>; atc_basis: string; method: string; compute_ms: number;
}
export interface LossNode {
  id: string; level: string; name: string | null; asset_type?: string; zone?: string | null; substation_id?: string | null; feeder_id?: string | null;
  input_kwh: number; output_kwh: number | null; billed_kwh: number | null; stage_loss_kwh: number | null; stage_loss_pct: number | null;
  technical_own_kwh: number | null; technical_cum_kwh: number | null; technical_breakdown: Record<string, number>;
  cumulative_loss_kwh: number | null; cumulative_loss_pct: number | null; technical_loss_pct: number | null; commercial_loss_kwh: number | null;
  commercial_loss_pct: number | null; atc_loss_pct: number | null; severity: Sev; suspected_cause: string; flags: string[]; evidence: string;
  peak_loading_pct?: number | null; n_consumers?: number; n_dts?: number; rated_kva?: number; lat?: number | null; lon?: number | null;
  dead_hours?: number; capped_to_supply?: boolean; billing_coverage?: number | null;
}
export interface LossRanking { items: LossNode[]; total: number; page: number; page_size: number; facets: Record<Sev, number>; window: WindowInfo; warnings: string[] }
export interface Hotspot {
  id: string; level: string; name: string | null; severity: Sev; loss_kwh: number; loss_pct: number | null; technical_pct: number | null; commercial_pct: number | null;
  excess_kwh_over_warning: number; priority_score: number; suspected_cause: string; evidence: string; recommended_checks: string; rank: number;
  lat?: number | null; lon?: number | null; gis_link: string;
}
export interface SankeyData {
  nodes: { id: string; label: string; kind: string; level: string | null }[]; links: { source: string; target: string; value: number; kind: string }[];
  warnings: string[]; balance_violations: string[]; depth: number; scope: { kind: string; id: string; name: string };
}
export interface TrendPoint {
  t: string; input_kwh: number; delivered_kwh: number; loss_kwh: number; loss_pct: number | null; ptr_stage_kwh: number; ht_line_stage_kwh: number;
  dt_lt_stage_kwh: number; technical_est_kwh: number; technical_est_pct: number | null;
}
export interface LossTrend { bucket: string; points: TrendPoint[]; assets_included: Record<string, number>; note: string }
export interface ScreenRow { severity: string; evidence: string; action: string; [k: string]: unknown }
export interface Screens {
  summary: Record<string, number | null>; thresholds: Record<string, number>; caveat: string; method: string;
  billing_shortfall: ScreenRow[]; dt_unexplained: ScreenRow[]; dt_interrupted: ScreenRow[]; low_consumption: ScreenRow[]; flat_or_dead: ScreenRow[];
}
export interface LoadFactor {
  scope: { kind: string; id: string; name: string }; hours?: number; error?: string;
  metrics?: { peak: number; mean: number; min: number; load_factor: number; loss_load_factor: number; llf_empirical_approx: number; peak_ts?: string;
    load_duration_curve: { percent_time_exceeded: number[]; load: number[] } };
  series?: { t: string; p_kw: number }[]; note?: string;
}
export interface GeoCollection { type: 'FeatureCollection'; features: { type: 'Feature'; geometry: any; properties: Record<string, any> }[] }

export interface EnergyMix {
  scope: { kind: string; id: string; name: string }; window: WindowInfo;
  totals: { grid_kwh: number; solar_kwh: number; bess_discharge_kwh: number; bess_charge_kwh: number; demand_served_kwh: number; renewable_share_pct: number | null; gross_supply_kwh: number };
  mix: { source: string; label: string; kwh: number; share_pct: number | null; rs_per_kwh_assumed: number }[];
  cost: { total_rs: number; blended_rs_per_kwh: number | null; tariffs_assumed: Record<string, number>; note: string };
  timeline: { bucket: string; points: { t: string; grid: number; solar: number; bess_discharge: number; bess_charge: number; demand: number }[] };
  hourly_profile_ist: { hour_ist: number; grid: number; solar: number; bess_discharge: number; bess_charge: number; demand: number }[];
  assets_included: Record<string, number>; warnings: string[];
}
export interface PeriodTable { periods: { period: string; label: string; window?: WindowInfo; totals?: EnergyMix['totals']; cost?: EnergyMix['cost']; warnings?: string[]; error?: string }[]; note: string }
export interface DerPerf {
  items: { asset_id: string; name: string; type: string; feeder_id?: string; capacity_kw?: number | null; energy_kwh: number | null; peak_kw?: number | null; avg_irradiance_wm2?: number | null;
    capacity_factor_pct?: number | null; export_upper_bound_kwh?: number; self_consumption_lower_bound_kwh?: number }[];
  reverse_flow: { feeder_id: string; name: string; reverse_hours: number; reverse_energy_kwh: number; min_p_kw: number; hours_observed: number }[]; warnings: string[]; window?: WindowInfo;
}
export interface Categories { month: string | null; by_category?: { category: string; consumers: number; metered_kwh: number; billed_kwh: number; billing_efficiency_pct: number | null }[];
  totals?: { metered_kwh: number; billed_kwh: number; consumers: number }; warnings: string[] }
export interface LfSources { available: boolean; reason?: string; source_contribution?: { source: string; kind: string; p_mw: number; share_pct?: number }[]; per_source?: any[];
  loads_most_supplied_by_embedded_sources?: { asset_id: string; p_mw: number; non_grid_share_pct: number; sources: { source: string; share_pct: number }[] }[]; note?: string; snapshot?: any }

export interface ForecastResult {
  method: string; model: string; validated: boolean; confidence: string; horizon_h: number; unit: string; metric: string; history_hours: number;
  scope: { id: string; label?: string; n_assets?: number }; train_window: { start: string; end: string; hours?: number; days?: number };
  metrics: Record<string, number | string | null>; contributing_factors: { factor: string; importance?: number; detail?: string }[]; warnings: string[];
  points: { ts: string; yhat: number; lower: number; upper: number }[]; history: { ts: string; value: number }[]; cache?: CacheMeta;
}
export interface OverloadRow {
  asset_id: string; asset_type: string; name: string; rated_kva?: number | null; latest_24h_peak_loading_pct: number; forecast_peak_loading_pct: number; forecast_peak_ts: string;
  first_crossing_ts: string | null; first_risk_ts: string | null; peak_probability: number | null; limit_pct: number; risk_level: string; margin_pct: number; method: string;
  validated: boolean; confidence: string; evidence: string; recommended_action: string; substation_id?: string; feeder_id?: string;
}
export interface Overloads { items: OverloadRow[]; closest_to_limit: OverloadRow[]; counts: Record<string, number>; n_assets_screened: number; history_days: number; horizon_h: number;
  limit_fraction: number; validated_engine_used_for: number; warnings: string[]; cache?: CacheMeta }
export interface AnomalyRow {
  asset_id: string; asset_type: string; name: string; severity: string; anomaly_score: number; summary: string; explanation: string; unit: string; confidence: string;
  contributing_factors: { factor?: string; detail?: string; [k: string]: unknown }[]; n_intervals: number; n_drift: number; history_hours: number;
  top_interval?: { start: string; end: string; direction: string; peak_value: number; expected_at_peak: number } | null;
}
export interface Anomalies { kind: string; items: AnomalyRow[]; n_series: number; n_analysed: number; n_flagged: number; history_days: number; method: string; warnings: string[]; cache?: CacheMeta }
export interface HealthRow {
  asset_id: string; asset_type: string; name: string; rank: number; score: number; risk_class: string; priority_index: number; consumers_affected?: number | null; top_driver?: string | null;
  remaining_life_years_indicative?: number | null; data_completeness_pct?: number; recommendations?: string[]; warnings?: string[]; zone?: string | null; rated_kva?: number | null;
}
export interface Health { items: HealthRow[]; total?: number; n_assessed: number; counts: Record<string, number>; warnings: string[]; cache?: CacheMeta }
export interface HealthDetail {
  summary: HealthRow; assessment: { score: number; risk_class: string; components: { name: string; score: number; weight: number; detail: string; metrics: Record<string, unknown> }[];
    drivers: { component?: string; explanation: string; [k: string]: unknown }[]; recommendations: string[]; remaining_life: Record<string, unknown>; feqa: number | null;
    loss_of_life_pct_of_normal: number | null; warnings: string[]; data_completeness_pct: number }; caveat: string;
}
export interface AnalyticsStatus { forecast_mode: string; ht_history_days: number; forecast_engine_min_days: number; latest_telemetry: string | null;
  data_coverage: Record<string, { first: string; last: string; days: number }>; cached_results: { kind: string; scope: string; status: string; error: string | null; n_items: number | null; computed_at: string; duration_ms: number | null }[];
  refresh_min: number }
