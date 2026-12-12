/** Shapes of the Reports API (docs/05 §7 REPORTS). */
export type ReportFormat = 'pdf' | 'xlsx' | 'csv';

export interface OptionSpec {
  key: string;
  label: string;
  type: 'number' | 'select' | 'boolean' | 'text';
  default?: unknown;
  min?: number;
  max?: number;
  options?: string[];
}

export interface CatalogItem {
  id: string;
  title: string;
  domain: string;
  description: string;
  scope_types: string[];
  options: OptionSpec[];
  default_range: string;
  ranges: string[];
  formats: string[];
  data_sources: string[];
  heavy: boolean;
}

export interface ReportParams {
  range: string;
  from?: string;
  to?: string;
  scope_type: string;
  scope_id?: string | null;
  options: Record<string, unknown>;
}

export interface Provenance {
  data_class: string;
  source: string;
  as_of?: string | null;
  note?: string | null;
}

export interface Kpi {
  metric: string;
  value: string | number | boolean | null;
  unit: string;
  basis: string;
}

export interface PreviewColumn {
  key: string;
  label: string;
  format?: string | null;
  align?: string | null;
}

export type PreviewSection =
  | { type: 'table'; title: string; description?: string | null; columns: PreviewColumn[]; rows: Record<string, unknown>[]; total_rows: number; truncated: boolean; totals?: unknown[] | null; provenance?: Provenance | null }
  | { type: 'chart'; title: string; chart_type: string; x_label?: string; y_label?: string; description?: string | null; series: { name: string; x: (string | number)[]; y: (number | null)[] }[]; sankey?: { nodes: { id: string; label: string }[]; links: { source: string; target: string; value: number }[] } | null; provenance?: Provenance | null }
  | { type: 'text'; title: string; paragraphs: string[]; provenance?: Provenance | null };

export interface Preview {
  report_id: string;
  title: string;
  domain: string;
  subtitle: string;
  generated_at: string;
  generated_by?: string | null;
  empty: boolean;
  filters: Record<string, string>;
  kpis: Kpi[];
  sections: PreviewSection[];
  data_classes: string[];
  disclaimer?: string | null;
  window: { from: string; to: string; range: string; hours: number };
  scope: { type: string; id?: string | null; label: string };
  compute_ms: number;
}

export interface RunRow {
  run_id: string;
  report_id: string;
  title: string;
  format: string;
  status: 'queued' | 'running' | 'done' | 'failed';
  error?: string | null;
  params?: ReportParams | null;
  file_name?: string | null;
  size_bytes?: number | null;
  checksum?: string | null;
  row_counts?: Record<string, number> | null;
  window_from?: string | null;
  window_to?: string | null;
  duration_ms?: number | null;
  requested_by?: string | null;
  schedule_id?: number | null;
  created_at: string;
  finished_at?: string | null;
  downloadable: boolean;
}

export interface SavedReport {
  id: number;
  name: string;
  report_id: string;
  params: ReportParams;
  format: ReportFormat;
  shared: boolean;
  owner?: string | null;
}

export interface Schedule {
  id: number;
  name: string;
  report_id: string;
  params: ReportParams;
  format: ReportFormat;
  frequency: 'hourly' | 'daily' | 'weekly' | 'monthly';
  hour: number;
  minute: number;
  weekday?: number | null;
  day_of_month?: number | null;
  enabled: boolean;
  recipients: string[];
  owner?: string | null;
  last_run_at?: string | null;
  next_run_at?: string | null;
  last_run_id?: string | null;
  last_status?: string | null;
  last_error?: string | null;
}

export interface ScheduleForm {
  name: string;
  report_id: string;
  params: ReportParams;
  format: ReportFormat;
  frequency: Schedule['frequency'];
  hour: number;
  minute: number;
  weekday: number | null;
  day_of_month: number | null;
  enabled: boolean;
  recipients: string[];
}
