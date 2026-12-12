import type { DataClass } from '@/components';

export type ViewKey = 'executive' | 'operational' | 'engineering';
export type KpiStatus = 'normal' | 'warning' | 'critical' | null;

export interface Drilldown {
  route: string;
  query: Record<string, string | number | boolean>;
  /** Tried in order when `route` is not a registered page of this build. */
  fallback?: Drilldown[];
}

export interface Kpi {
  id: string;
  label: string;
  value: number | string | null;
  unit: string | null;
  data_class: DataClass;
  status: KpiStatus;
  drilldown: Drilldown | null;
  detail: Record<string, any>;
  stale: boolean;
  method?: string;
  as_of?: string;
  hint?: string;
}

export interface AssetRow {
  asset_id: string;
  asset_type: string;
  name: string;
  feeder_id?: string | null;
  substation_id?: string | null;
  loading_pct?: number;
  rated_kva?: number | null;
  s_kva?: number | null;
  temp_c?: number | null;
  v_pu?: number;
  class?: string;
  age_s?: number | null;
  reason?: string;
  consumers?: number;
  ts?: string;
  last_seen_at?: string;
  due_date?: string | null;
  kind?: string;
  status?: string;
  description?: string | null;
}

export interface Summary {
  as_of: string;
  range: { key: string; from: string; to: string; bucket: string; hours: number };
  default_view: ViewKey;
  views: ViewKey[];
  stale: boolean;
  coverage: { first_ts: string | null; last_ts: string | null; rows: number; covered_pct: number | null; partial: boolean };
  kpis: Record<string, Kpi>;
  groups: Record<'infrastructure' | 'electrical' | 'operational', string[]>;
  lists: {
    overloaded_transformers: AssetRow[];
    high_loaded_transformers: AssetRow[];
    low_voltage: AssetRow[];
    high_voltage: AssetRow[];
    comm_failures: AssetRow[];
    faulty_feeders: AssetRow[];
    outages: AssetRow[];
    maintenance: AssetRow[];
  };
  definitions: Record<string, string>;
  thresholds: { loading: { normal_max: number; warning_max: number; high_max: number }; voltage: Record<string, number>; frequency: Record<string, number> };
  data_class: DataClass;
  source: string;
}

export interface Bin {
  label: string;
  count: number;
  class: 'normal' | 'warning' | 'high' | 'critical';
}

export interface Timeseries {
  range: Summary['range'];
  demand_generation: { ts: string; demand_mw: number; generation_mw: number; solar_mw: number; bess_mw: number; gross_mw: number }[];
  energy_by_source: { ts: string; grid_mwh: number; solar_mwh: number; bess_mwh: number }[];
  loading_distribution: Record<'transformers' | 'feeders', { bins: Bin[]; n: number }>;
  voltage_distribution: Record<'distribution_transformers' | 'feeders' | 'substations' | 'meters', { bins: Bin[]; n: number }>;
  alarms_over_time: { available: boolean; points: ({ ts: string } & Record<string, number | string>)[] };
  coverage: Summary['coverage'];
  notes: Record<string, string>;
}

export interface InsightAction {
  label: string;
  route: string;
  query: Record<string, string | number | boolean>;
}

export interface Insight {
  id: string;
  kind: 'predicted_overload' | 'abnormal_consumption' | 'equipment_health' | 'voltage_prediction' | 'loss_hotspot' | 'recommendation';
  severity: 'critical' | 'high' | 'medium' | 'low' | 'info';
  title: string;
  summary: string;
  asset: { asset_id: string; asset_type: string; name: string } | null;
  data_class: DataClass;
  method: string;
  confidence: number | null;
  evidence: Record<string, any>;
  recommendation: { text: string; actions: InsightAction[] } | null;
  horizon_h: number | null;
}

export interface Insights {
  status: 'ready' | 'computing' | 'pending' | 'error';
  refreshing: boolean;
  generated_at: string | null;
  data_as_of: string | null;
  duration_s: number | null;
  items: Insight[];
  count_by_kind: Record<string, number>;
  producers: Record<string, { status: string; count?: number; ms?: number; error?: string }>;
  error: string | null;
  disclaimer: string;
}
