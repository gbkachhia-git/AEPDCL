import type { StatusLevel } from '@/lib/status';

export interface Connector {
  key: string;
  name: string;
  system: string;
  protocol: string;
  direction: string;
  description?: string | null;
  enabled: boolean;
  builtin: boolean;
  status: 'connected' | 'degraded' | 'error' | 'disabled' | 'never';
  status_detail?: string | null;
  last_attempt_at?: string | null;
  last_success_at?: string | null;
  last_error?: string | null;
  records_in: number;
  records_failed: number;
  records_out: number;
  avg_latency_ms?: number | null;
  supports: string[];
  config?: Record<string, unknown>;
}

export interface Sample {
  ts: string;
  received: number;
  stored_rows: number;
  failed: number;
  duplicates: number;
  gaps: number;
  queue_depth: number;
  rate_per_s: number;
  api_p50_ms?: number | null;
  api_p95_ms?: number | null;
}

export interface Overview {
  connectors: { total: number; enabled: number; by_status: Record<string, number>; items: Connector[] };
  ingestion: {
    received: number; stored_rows: number; latest_upserts: number; failed: number; invalid: number; duplicates: number; gaps: number;
    late: number; dropped: number; queue_depth: number; rate_per_s: number; last_message_age_s: number | null;
    by_source: Record<string, Record<string, number>>; by_asset_type: Record<string, number>; samples: Sample[];
    mqtt: { connected: boolean; connects: number; disconnects: number; last_error?: string | null };
  };
  api_latency_ms: { p50: number | null; p95: number | null; n: number };
  outbound: { total: number; acked: number; failed: number; pending: number; verified: number; last_24h: Record<string, number> };
  inbound_messages: number;
  records: { processed: number; failed: number; pending: number; dead_letters_open: number; stored_rows: number };
  external_data: Record<string, number>;
  registry?: { removed_at_source: number; connections_removed_at_source: number };
  backfill: { running: boolean; chunks_skipped?: number; chunks_total: number; chunks_done: number; rows: number; lines: number; error?: string | null; range?: string[] | null };
  mqtt: { connected: boolean; healthy: boolean; host: string; port: number; prefix: string };
  sequence: { max_seq: number; gaps: number; restarts: number };
}

export interface Message {
  id: number;
  direction: 'inbound' | 'outbound';
  system: string;
  connector_key?: string | null;
  protocol: string;
  endpoint?: string | null;
  message_id?: string | null;
  correlation_id?: string | null;
  kind?: string | null;
  severity?: string | null;
  asset_id?: string | null;
  title?: string | null;
  status: string;
  attempts: number;
  latency_ms?: number | null;
  http_status?: number | null;
  verified?: boolean | null;
  receipt_id?: string | null;
  error?: string | null;
  created_by?: string | null;
  created_at: string;
  acked_at?: string | null;
  // detail only
  request_body?: unknown;
  response_body?: unknown;
  request_checksum?: string | null;
  ack_checksum?: string | null;
  checksum_match?: boolean;
  attempt_log?: { n: number; at: string; status: string; http?: number; latency_ms?: number; error?: string }[];
}

export interface Run {
  id: number; connector_key?: string | null; kind: string; status: string; started_at: string; finished_at?: string | null;
  duration_ms?: number | null; records_read: number; records_ok: number; records_failed: number; triggered_by?: string | null;
  detail?: unknown; error?: string | null;
}

export interface MappingRule {
  id: number; name: string; connector_key?: string | null; entity: string; source_field: string; target_field: string;
  transform: string; params: Record<string, unknown>; required: boolean; enabled: boolean; position: number;
}

export interface RouteRule {
  id: number; name: string; kind: string; min_severity: string; target_system: string; protocol: string; enabled: boolean;
}

export interface DeadLetter {
  id: number; connector_key?: string | null; system?: string | null; entity: string; reason: string; payload: unknown;
  status: string; attempts: number; created_at: string; resolved_at?: string | null;
}

export const connectorLevel = (s: Connector['status']): StatusLevel =>
  s === 'connected' ? 'normal' : s === 'degraded' ? 'warning' : s === 'error' ? 'critical' : 'nocomms';

export const connectorLabel: Record<Connector['status'], string> = {
  connected: 'Connected', degraded: 'Degraded', error: 'Error', disabled: 'Disabled', never: 'Not yet connected',
};

export const messageLevel = (s: string): StatusLevel =>
  s === 'acked' || s === 'received' ? 'normal' : s === 'failed' || s === 'rejected' ? 'critical' : 'warning';

export const SYSTEM_LABEL: Record<string, string> = {
  gis: 'GIS', scada: 'SCADA', ami: 'AMI / MDMS', oms: 'OMS', billing: 'Billing / CIS', erp: 'ERP', assetmgmt: 'Asset Mgmt',
};
