import { useQueryClient } from '@tanstack/react-query';
import { useCallback } from 'react';
import { useApiQuery } from '@/hooks/useApi';
import { api } from '@/lib/http';

export type RunStatus = 'queued' | 'running' | 'awaiting_approval' | 'completed' | 'failed' | 'cancelled';
export type ProposalStatus = 'pending' | 'approved' | 'rejected' | 'executing' | 'executed' | 'failed' | 'expired';

export interface AgentSpec {
  key: string;
  kind: 'builtin' | 'custom';
  name: string;
  description?: string | null;
  objective?: string | null;
  instructions?: string | null;
  business_rules?: string[] | null;
  responsibilities?: string[];
  allowed_tools: string[];
  permission_level: 'read' | 'analyse' | 'propose';
  skills?: string[];
  playbook?: PlaybookStep[] | null;
  enabled: boolean;
  version?: number;
  last_run_at?: string | null;
  created_by?: string | null;
}

export interface WorkflowParam {
  key: string;
  label: string;
  type: 'asset' | 'number' | 'string';
  default?: number | string;
}
export interface WorkflowDef {
  key: string;
  name: string;
  scenario: number;
  description: string;
  params: WorkflowParam[];
}
export interface Catalog {
  agents: AgentSpec[];
  custom_agents: AgentSpec[];
  workflows: WorkflowDef[];
  ai: { mode: 'deterministic' | 'llm'; provider: string; model: string };
  governance: { auto_investigate: boolean; proposal_ttl_min: number; autonomous_execution: boolean };
}

export interface PlaybookStep {
  id?: string;
  tool: string;
  title?: string;
  args?: Record<string, unknown>;
  if?: string;
  required?: boolean;
}

export interface ToolSpec {
  name: string;
  description: string;
  kind: 'read' | 'analyse' | 'propose' | 'execute';
  permission?: string | null;
  timeout_s: number;
  parameters: { properties?: Record<string, { type?: string; title?: string; default?: unknown }>; required?: string[] };
}

export interface Step {
  seq: number;
  parent_seq: number | null;
  agent: string;
  tool: string;
  kind: 'read' | 'analyse' | 'propose' | 'execute' | 'plan' | 'delegate';
  title?: string | null;
  summary?: string | null;
  confidence?: number | null;
  data_class?: string | null;
  status: 'running' | 'ok' | 'error' | 'skipped' | 'denied';
  error?: string | null;
  duration_ms?: number | null;
  started_at?: string | null;
  input?: unknown;
  output?: unknown;
  evidence?: unknown;
}

export interface GraphNode {
  id: string;
  type: 'orchestrator' | 'agent' | 'tool' | 'execution';
  label: string;
  calls: number;
  kind?: string;
  errors?: number;
}
export interface Graph {
  nodes: GraphNode[];
  edges: { from: string; to: string; calls: number }[];
}

export interface Artifact {
  id: number;
  name: string;
  mime: string;
  size: number;
}

export interface Proposal {
  id: string;
  run_id?: string | null;
  type: string;
  title: string;
  summary?: string | null;
  severity: string;
  target_asset_id?: string | null;
  target_asset_type?: string | null;
  status: ProposalStatus;
  data_class: string;
  confidence?: number | null;
  confidence_basis?: string | null;
  required_permissions?: string[] | null;
  created_by?: string | null;
  created_at?: string | null;
  expires_at?: string | null;
  decided_at?: string | null;
  decided_by?: string | null;
  decision_comment?: string | null;
  approval_ref?: string | null;
  executed_at?: string | null;
  has_switching: boolean;
  action_count: number;
  payload?: { actions: ProposalAction[]; verify?: Record<string, unknown> };
  payload_hash?: string;
  expected_impact?: Record<string, unknown> | null;
  alternatives?: Record<string, unknown>[] | null;
  evidence?: Record<string, unknown> | null;
  execution?: Execution | null;
  approvals?: { id: number; approver: string; decision: string; comment?: string | null; approval_ref?: string | null; ts: string; consumed_at?: string | null }[];
}

export interface ProposalAction {
  type: 'switching' | 'publish' | 'advice';
  title?: string;
  detail?: string;
  args?: Record<string, unknown>;
}

export interface ActionResult {
  index: number;
  type: string;
  status: 'ok' | 'failed' | 'skipped' | 'noted';
  error?: string;
  detail?: string;
  result?: Record<string, unknown>;
}
export interface Execution {
  status: string;
  approval_ref?: string;
  approved_by?: string;
  actions: ActionResult[];
  verification?: { ok?: boolean; waited_s?: number; checks?: Record<string, unknown>[]; error?: string } | null;
  finished_at?: string;
  reason?: string;
}

export interface Run {
  id: string;
  workflow: string;
  agent_key?: string | null;
  objective?: string | null;
  params?: Record<string, unknown> | null;
  trigger: string;
  status: RunStatus;
  summary?: string | null;
  confidence?: number | null;
  confidence_basis?: string | null;
  error?: string | null;
  user?: string | null;
  asset_id?: string | null;
  llm_used?: boolean;
  n_steps: number;
  plan?: { agent: string; task: string }[] | null;
  created_at?: string | null;
  started_at?: string | null;
  finished_at?: string | null;
  duration_s?: number | null;
  steps?: Step[];
  graph?: Graph;
  proposals?: Proposal[];
  artifacts?: Artifact[];
  result?: Record<string, unknown> | null;
}

export interface Schedule {
  id: number;
  name: string;
  workflow?: string | null;
  agent_key?: string | null;
  objective?: string | null;
  params?: Record<string, unknown> | null;
  interval_min?: number | null;
  daily_at?: string | null;
  enabled: boolean;
  next_run_at?: string | null;
  last_run_at?: string | null;
  last_run_id?: string | null;
  created_by?: string | null;
}

export const isActive = (s?: string) => s === 'queued' || s === 'running';

export function useRun(id: string | null) {
  return useApiQuery<Run>(id ? `/agents/runs/${id}` : '/agents/runs/none', undefined, {
    enabled: Boolean(id),
    refetchInterval: (q) => (isActive((q.state.data as Run | undefined)?.status) ? 1500 : false),
  });
}

export function useAgentsInvalidate() {
  const qc = useQueryClient();
  return useCallback(() => qc.invalidateQueries({ predicate: (q) => String(q.queryKey[0]).startsWith('/agents') }), [qc]);
}

/** Authenticated download (the API needs the bearer token, so a plain <a href> would 401). */
export async function downloadArtifact(runId: string, a: Artifact): Promise<void> {
  const res = await api.get(`/agents/runs/${runId}/artifacts/${a.id}`, { responseType: 'blob' });
  const url = URL.createObjectURL(res.data as Blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = a.name;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}
