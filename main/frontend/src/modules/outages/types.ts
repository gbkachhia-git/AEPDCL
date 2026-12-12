export interface OutageRow {
  id: number;
  outage_no: string;
  kind: 'fault' | 'planned' | 'interruption';
  state: 'active' | 'partially_restored' | 'restored';
  active: boolean;
  source: string;
  severity: string;
  asset: { asset_id: string; asset_type: string | null; name: string | null };
  root_asset_id: string;
  feeder_id: string | null;
  substation_id: string | null;
  cause: string | null;
  fault_type: string | null;
  started_at: string;
  detected_at: string;
  restored_at: string | null;
  duration_min: number;
  customers_affected: number;
  dt_count: number;
  meter_count: number;
  lost_load_kw: number | null;
  crew_status: string;
  crew_note: string | null;
  restoration_method: string | null;
  restoration_note: string | null;
  alert_id: number | null;
  data_class: 'measured' | 'calculated' | 'forecast' | 'ai_inferred' | 'simulator';
  links: Record<string, string>;
}

export interface AffectedRow { asset_id: string; asset_type: string | null; name: string | null; consumers: number; restored: boolean; restored_at: string | null; restored_by: string | null }

export interface OutageDetail extends OutageRow {
  affected: { total: number; items: AffectedRow[]; restored: number; customers_restored: number };
  alert: { id: number; severity: string; state: string; title: string } | null;
  restoration_options: { switch_id: string; name: string; state: string | null; note: string }[];
  affected_asset_ids?: string[];
}

export interface Reliability {
  period: { from: string; to: string; minutes: number; min_duration_min: number };
  consumers_served: number;
  indices: { saifi: number | null; saidi_min: number | null; caidi_min: number | null; asai_pct: number | null; mttr_min: number | null };
  totals: { outages: number; customers_interrupted: number; customer_minutes_lost: number; restored_outages_in_period: number };
  worst_feeders: { feeder_id: string; name: string | null; outages: number; customers_interrupted: number; customer_minutes: number; saidi_contribution_min: number | null }[];
  by_day: { day: string; outages: number; customer_minutes: number; customers_interrupted: number }[];
  method: string;
}

export interface Faults {
  total_faults: number;
  by_fault_type: { fault_type: string; count: number }[];
  faulted_feeders: { feeder_id: string; faults: number; total_duration_min: number; avg_duration_min: number | null; mean_time_between_faults_h: number; last_fault_at: string; customers_interrupted: number }[];
  repeat_offenders: { feeder_id: string; faults: number }[];
  recent_faults: OutageRow[];
}

export interface OutageSummary { active_outages: number; customers_without_supply: number; started_24h: number; restored_24h: number; as_of: string }

export const CREW_STATUSES = ['unassigned', 'dispatched', 'on_site', 'completed'];
export const FAULT_LABEL: Record<string, string> = {
  feeder_interruption: 'Feeder interruption', transformer_failure: 'Transformer failure', supply_loss: 'Supply loss', planned: 'Planned shutdown', reported: 'Reported by external system',
};
