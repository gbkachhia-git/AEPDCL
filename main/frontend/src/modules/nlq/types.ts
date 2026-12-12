/** Payloads of the AI-CORE NLQ API (docs/05 §7). */
export type ChartType = 'bar' | 'line' | 'pie' | 'table';

export interface ColumnMeta {
  name: string;
  label: string;
  unit: string;
  kind: 'number' | 'time' | 'text';
}

export interface ChartDesc {
  type: ChartType;
  x?: string;
  y?: string[];
  series?: string | null;
  x_label?: string;
  y_label?: string;
  grouped?: boolean;
  time_axis?: boolean;
  alternatives?: ChartType[];
  reason?: string;
  option?: Record<string, unknown> | null;
}

export interface Provenance {
  data_class: string;
  origin?: string;
  sources: string[];
  as_of?: string | null;
  generated_at?: string;
  time_zone?: string;
  mode?: string;
  scope_restricted?: boolean;
}

export interface AnswerError {
  code: string;
  message: string;
  hint?: string | null;
}

export type CellValue = string | number | boolean | null;

export interface NlqAnswer {
  session_id?: string;
  message_id?: number;
  question?: string;
  status: 'ok' | 'empty' | 'clarify' | 'blocked' | 'error';
  mode: string;
  mode_label: string;
  interpretation: string | null;
  refined_from: string | null;
  changes: string[];
  sql: string | null;
  executed_sql: string | null;
  scope_applied: boolean;
  columns: ColumnMeta[];
  rows: CellValue[][];
  row_count: number;
  truncated: boolean;
  exec_ms: number | null;
  chart: ChartDesc | null;
  explanation: string;
  notes: string[];
  provenance: Provenance | null;
  suggestions: string[];
  error: AnswerError | null;
}

export interface SessionMessage {
  id: number;
  role: 'user' | 'assistant' | 'system' | 'tool';
  content: string | null;
  payload: NlqAnswer | null;
  created_at: string;
}

export interface SessionSummary {
  id: string;
  title: string;
  updated_at: string;
  messages: number;
}

/** A rendered turn in the conversation view. */
export type Turn = { kind: 'user'; id: string; text: string } | { kind: 'answer'; id: string; answer: NlqAnswer } | { kind: 'pending'; id: string; text: string };
