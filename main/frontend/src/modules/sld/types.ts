/** Types shared by the SLD editor. They mirror the backend/engine document schema (engines/sld/schema.py, React-Flow compatible). */

export type SldType =
  | 'grid_source'
  | 'busbar'
  | 'power_transformer'
  | 'circuit_breaker'
  | 'isolator'
  | 'switch'
  | 'feeder'
  | 'distribution_transformer'
  | 'capacitor_bank'
  | 'generator'
  | 'solar_pv'
  | 'battery'
  | 'load'
  | 'meter';

export const SLD_TYPES: SldType[] = [
  'grid_source', 'busbar', 'power_transformer', 'circuit_breaker', 'isolator', 'switch', 'feeder',
  'distribution_transformer', 'capacitor_bank', 'generator', 'solar_pv', 'battery', 'load', 'meter',
];

export const SWITCHING: SldType[] = ['circuit_breaker', 'isolator', 'switch'];

export interface SldNodeData {
  label?: string;
  asset_id?: string | null;
  voltage_kv?: number | null;
  hv_kv?: number | null;
  lv_kv?: number | null;
  rating?: number | null;
  rating_unit?: string | null;
  state?: 'open' | 'closed' | null;
  status?: string | null;
  normally_open?: boolean;
  stub?: boolean;
  virtual?: boolean;
  junction?: boolean;
  [k: string]: unknown;
}

export interface SldNode {
  id: string;
  type: SldType;
  position: { x: number; y: number };
  width?: number | null;
  height?: number | null;
  rotation?: number;
  data: SldNodeData;
  [k: string]: unknown;
}

export interface SldEdgeData {
  connection_type?: string;
  voltage_kv?: number | null;
  asset_id?: string | null;
  normally_open?: boolean;
  conductor_type?: string | null;
  length_km?: number | null;
  [k: string]: unknown;
}

export interface SldEdge {
  id: string;
  source: string;
  target: string;
  sourceHandle?: string | null;
  targetHandle?: string | null;
  type?: string;
  animated?: boolean;
  data?: SldEdgeData;
  [k: string]: unknown;
}

export interface SldDoc {
  schema_version?: string;
  id?: string;
  name?: string;
  nodes: SldNode[];
  edges: SldEdge[];
  meta?: Record<string, unknown>;
}

export interface Patch {
  nodes: { upsert: SldNode[]; remove: string[] };
  edges: { upsert: SldEdge[]; remove: string[] };
}

export interface PortSpec {
  side: 'top' | 'bottom' | 'left' | 'right';
  role: string;
  max: number | null;
  v: string;
}

export interface Rules {
  schema_version: string;
  matrix: Record<string, string[]>;
  ports: Record<string, Record<string, PortSpec>>;
  node_types: string[];
  default_size: Record<string, [number, number]>;
  voltage_tolerance: number;
}

export type Severity = 'error' | 'warning' | 'info';
export interface Reason {
  severity: Severity;
  rule: string;
  message: string;
}
export interface ConnCheck {
  ok: boolean;
  severity: 'ok' | Severity;
  reasons: Reason[];
  suggested_source_handle?: string | null;
  suggested_target_handle?: string | null;
}

export interface Issue extends Reason {
  nodes: string[];
  edges: string[];
}
export interface ValidationReport {
  valid: boolean;
  stats: Record<string, number>;
  issues: Issue[];
}

export type Level = 'normal' | 'warning' | 'high' | 'critical' | 'no_comms' | 'de_energised' | 'stub' | 'unknown';

export interface NodeLive {
  asset_id: string | null;
  type: string;
  level: Level;
  values: Record<string, number | boolean | null>;
  has_telemetry: boolean;
  gap: boolean;
  stale: boolean;
  energised: boolean;
  registered?: boolean;
  state?: string | null;
  inferred?: boolean;
  age_s?: number | null;
  ts?: string;
  loading_class?: string;
  voltage_class?: string;
  temp_class?: string;
  alarm?: { count: number; severity: string };
}

export interface Overlay {
  as_of: string;
  data_class: string;
  topology_has_source: boolean;
  alerts_available: boolean;
  nodes: Record<string, NodeLive>;
  summary: { nodes: number; with_telemetry: number; levels: Record<string, number>; gaps: string[]; unregistered: string[]; de_energised: number };
}

export interface DiagramMeta {
  id: number;
  name: string;
  description: string | null;
  scope: { type: string; id?: string | null } | null;
  scope_type: string;
  scope_id: string | null;
  status: 'draft' | 'pending_approval' | 'approved';
  current_version: number;
  published_version: number | null;
  created_by: string | null;
  created_at: string;
  updated_at: string;
}

export interface VersionMeta {
  version: number;
  status: 'draft' | 'pending_approval' | 'approved' | 'rejected' | 'superseded';
  source: string;
  comment: string | null;
  author: string | null;
  parent_version: number | null;
  node_count: number;
  edge_count: number;
  validation: { valid: boolean; errors: number; warnings: number; infos: number } | null;
  created_at: string;
  submitted_at: string | null;
  submitted_by: string | null;
}

export interface DraftInfo {
  exists: boolean;
  base_version?: number;
  cursor?: number;
  can_undo?: boolean;
  can_redo?: boolean;
  doc?: SldDoc;
  history?: { seq: number; label: string; ts: string; applied: boolean }[];
}

export interface TopologyChange {
  op: string;
  asset_id?: string;
  from_asset_id?: string;
  to_asset_id?: string;
  asset_type?: string;
  label?: string;
  risk: 'low' | 'medium' | 'high';
  requires_approval: boolean;
  changes?: Record<string, { before: unknown; after: unknown }>;
  note?: string;
  implied_by_asset_change?: boolean;
}

export interface DiffResult {
  summary: Record<string, number | boolean>;
  nodes: {
    added: { id: string; type: string; label: string; asset_id: string | null }[];
    removed: { id: string; type: string; label: string; asset_id: string | null }[];
    moved: { id: string; from: { x: number; y: number }; to: { x: number; y: number } }[];
    rotated: { id: string; from: number; to: number }[];
    changed: { id: string; changes: Record<string, { before: unknown; after: unknown }>; electrical: boolean }[];
  };
  edges: {
    added: { id: string; source: string; target: string }[];
    removed: { id: string; source: string; target: string }[];
    changed: { id: string; changes: Record<string, { before: unknown; after: unknown }> }[];
  };
}
