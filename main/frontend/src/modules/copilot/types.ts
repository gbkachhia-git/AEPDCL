import type { DataClass } from '@/components/DataClassBadge';

/** Rich-message cards produced by the backend (docs/05 §7 "COPILOT"). */
export interface TableColumn {
  key: string;
  label: string;
  format: string; // text | int | float:N | pct:N | datetime
  link?: 'asset' | null;
}
export interface TableCard {
  type: 'table';
  title: string;
  columns: TableColumn[];
  rows: Record<string, unknown>[];
  total_rows: number;
  truncated: boolean;
  note?: string | null;
  export_name?: string;
}
export interface ChartCard {
  type: 'chart';
  title: string;
  chart_type: string;
  option: Record<string, unknown>;
  note?: string | null;
}
export interface KpiItem {
  label: string;
  value: number | string | null;
  unit?: string | null;
  status?: string | null;
  route?: string | null;
  key?: string;
}
export interface KpiCard {
  type: 'kpis';
  title: string;
  items: KpiItem[];
}
export interface AssetsCard {
  type: 'assets';
  title: string;
  items: { asset_id: string; asset_type?: string | null; name?: string | null }[];
}
export interface Citation {
  doc_id: number;
  key: string;
  title: string;
  section?: string | null;
  page?: number | null;
  snippet: string;
  scope: 'kb' | 'chat';
  synthetic?: boolean;
  untrusted?: boolean;
  score?: number;
}
export interface CitationsCard {
  type: 'citations';
  title: string;
  items: Citation[];
}
export interface SqlCard {
  type: 'sql';
  sql: string | null;
  exec_ms?: number | null;
  row_count?: number | null;
  mode?: string | null;
  scope_applied?: boolean;
}
export interface AgentStepLite {
  seq: number;
  parent_seq?: number | null;
  agent?: string | null;
  tool?: string | null;
  kind?: string | null;
  title?: string | null;
  summary?: string | null;
  confidence?: number | null;
  data_class?: string | null;
  status?: string | null;
  duration_ms?: number | null;
}
export interface AgentRunCard {
  type: 'agent_run';
  run_id: string;
  workflow?: string | null;
  status: string;
  objective?: string;
  summary?: string | null;
  confidence?: number | null;
  confidence_basis?: string | null;
  steps: AgentStepLite[];
  n_steps: number;
  link: string;
}
export interface ProposalLite {
  id: string;
  title: string;
  summary?: string | null;
  severity?: string | null;
  status: string;
  target_asset_id?: string | null;
  can_decide: boolean;
  has_switching?: boolean;
  confidence?: number | null;
}
export interface ProposalsCard {
  type: 'proposals';
  title: string;
  items: ProposalLite[];
}
export interface ReportFile {
  format: 'pdf' | 'xlsx' | 'csv';
  name?: string | null;
  size?: number | null;
  url: string;
  sha256?: string | null;
}
export interface ReportCard {
  type: 'report';
  title: string;
  kind: 'standard' | 'critical_events';
  files: ReportFile[];
  report_id?: string;
  run_id?: string;
  artifact_id?: string;
  params?: Record<string, unknown>;
  other_formats?: string[];
}
export interface TextCard {
  type: 'text';
  title: string;
  text: string;
}
export type Card = TableCard | ChartCard | KpiCard | AssetsCard | CitationsCard | SqlCard | AgentRunCard | ProposalsCard | ReportCard | TextCard;

export interface ToolTrace {
  tool: string;
  kind?: string;
  status: string;
  duration_ms?: number;
  summary?: string;
  origin?: string;
}
export interface Provenance {
  sources: string[];
  as_of?: string | null;
  data_class?: DataClass | string | null;
  method?: string | null;
  tools: ToolTrace[];
  generated_at?: string;
  mode: string;
  mode_label: string;
  intent?: string;
  total_ms?: number;
}
export interface AssistantPayload {
  answer: string;
  status: 'ok' | 'empty' | 'error' | 'denied' | 'clarify';
  ok: boolean;
  intent: string;
  cards: Card[];
  notes: string[];
  followups: string[];
  provenance: Provenance;
  tool_calls: ToolTrace[];
  mode: string;
  mode_label: string;
  error?: string | null;
  message_id?: number;
  session_id?: string;
}

export interface LiveState {
  status?: string;
  tools: { tool: string; status: string; summary?: string; duration_ms?: number }[];
  steps: AgentStepLite[];
  runId?: string;
  text: string;
}
export interface UiMessage {
  key: string;
  id?: number;
  role: 'user' | 'assistant';
  content: string;
  payload?: AssistantPayload;
  pending?: boolean;
  live?: LiveState;
  error?: string;
}

export interface SessionLite {
  id: string;
  title: string;
  messages: number;
  updated_at?: string;
}
export interface Suggestion {
  text: string;
  tool: string;
  available: boolean;
  requires?: string[] | null;
}
export interface CopilotStatus {
  mode: string;
  mode_label: string;
  can_approve: boolean;
  can_run_agents: boolean;
  tools: { name: string; kind: string; description: string }[];
  denied_tools: { name: string; requires_any: string[] }[];
}
export interface ChatDoc {
  id: number;
  title: string;
  filename?: string;
  n_chunks?: number;
}
