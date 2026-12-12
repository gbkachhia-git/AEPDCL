import { api } from '@/lib/http';
import type {
  ConnCheck, DiagramMeta, DiffResult, DraftInfo, Overlay, Patch, Rules, SldDoc, SldNode, TopologyChange, ValidationReport, VersionMeta,
} from './types';

const d = <T,>(p: Promise<{ data: T }>) => p.then((r) => r.data);

export interface DiagramResponse {
  diagram: DiagramMeta;
  version: VersionMeta & { doc: SldDoc };
  draft?: DraftInfo;
}

export interface OpResult {
  patch: Patch;
  undo_patch: Patch;
  stats: Record<string, number>;
  validation: ValidationReport;
}

export interface ReviewResult {
  diagram: DiagramMeta;
  version: VersionMeta;
  baseline_version: number | null;
  diff: DiffResult;
  topology_changes: TopologyChange[];
  validation: ValidationReport;
  applicability: {
    ok: boolean;
    conflicts: { op: string; asset_id?: string; to_asset_id?: string; code: string; message: string }[];
    applied: { op: string; asset_id?: string; from_asset_id?: string; to_asset_id?: string }[];
    deferred: { op: string; asset_id?: string; from?: string; to?: string; reason: string }[];
    skipped: { op: string; reason: string }[];
  };
  approval: { id: number; decision: string; requested_by: string; reviewer: string | null; comment: string | null } | null;
}

export interface ApprovalRow {
  id: number;
  diagram_id: number;
  diagram_name: string;
  scope_type: string;
  scope_id: string | null;
  version: number;
  requested_by: string;
  requested_at: string;
  decision: string;
  reviewer: string | null;
  decided_at: string | null;
  comment: string | null;
  change_count: number;
}

export interface GenerateBody {
  scope: { type: 'substation' | 'feeder' | 'network'; id?: string | null };
  name?: string;
  description?: string;
  save?: boolean;
  include_dts?: boolean;
  include_loads?: boolean;
  include_meters?: boolean;
  include_der?: boolean;
  max_dts_per_feeder?: number | null;
}

export const sldApi = {
  rules: () => d<Rules>(api.get('/sld/rules')),
  get: (id: number, version?: number) => d<DiagramResponse>(api.get(`/sld/${id}`, { params: version ? { version } : undefined })),
  versions: (id: number) => d<{ diagram: DiagramMeta; items: VersionMeta[] }>(api.get(`/sld/${id}/versions`)),
  version: (id: number, n: number) => d<VersionMeta & { doc: SldDoc }>(api.get(`/sld/${id}/versions/${n}`)),
  compare: (id: number, from: number, to: number) =>
    d<{ from: VersionMeta; to: VersionMeta; diff: DiffResult; topology_changes: TopologyChange[]; summary: Record<string, number | boolean> }>(
      api.get(`/sld/${id}/compare`, { params: { from, to } }),
    ),
  generate: (b: GenerateBody) => d<{ diagram: DiagramMeta; version: VersionMeta; validation: unknown }>(api.post('/sld/generate', b)),
  create: (name: string, description?: string) => d<{ diagram: DiagramMeta; version: VersionMeta }>(api.post('/sld', { name, description })),
  rename: (id: number, name: string) => d<DiagramMeta>(api.put(`/sld/${id}`, { name })),
  remove: (id: number) => api.delete(`/sld/${id}`).then(() => undefined),
  regenerate: (id: number) => d<{ diagram: DiagramMeta; version: VersionMeta }>(api.post(`/sld/${id}/regenerate`)),
  saveVersion: (id: number, comment?: string) => d<{ diagram: DiagramMeta; version: VersionMeta; validation: VersionMeta['validation'] }>(api.post(`/sld/${id}/versions`, { comment })),
  restore: (id: number, n: number) => d<{ diagram: DiagramMeta; version: VersionMeta }>(api.post(`/sld/${id}/versions/${n}/restore`)),
  review: (id: number, n: number) => d<ReviewResult>(api.get(`/sld/${id}/versions/${n}/review`)),
  submit: (id: number, n: number) => d<{ decision: string; changes: number; diagram: DiagramMeta; version: VersionMeta }>(api.post(`/sld/${id}/versions/${n}/submit`)),
  withdraw: (id: number, n: number) => d<{ diagram: DiagramMeta; version: VersionMeta }>(api.post(`/sld/${id}/versions/${n}/withdraw`)),
  approve: (id: number, n: number, comment?: string) =>
    d<{ diagram: DiagramMeta; version: VersionMeta; applied: { applied: unknown[]; deferred: unknown[]; skipped: unknown[]; touched_assets: string[] } }>(
      api.post(`/sld/${id}/versions/${n}/approve`, { comment }),
    ),
  reject: (id: number, n: number, comment: string) => d<{ diagram: DiagramMeta; version: VersionMeta }>(api.post(`/sld/${id}/versions/${n}/reject`, { comment })),
  approvals: (decision = 'pending') => d<{ items: ApprovalRow[]; total: number }>(api.get('/sld/approvals', { params: { decision, page_size: 100 } })),
  validate: (doc: SldDoc) => d<ValidationReport>(api.post('/sld/validate', { doc })),
  checkConnection: (doc: SldDoc, from: SldNode, to: SldNode, fh?: string | null, th?: string | null, normallyOpen = false) =>
    d<ConnCheck>(api.post('/sld/check-connection', { doc, from_node: from, to_node: to, from_handle: fh, to_handle: th, normally_open: normallyOpen })),
  live: (doc: SldDoc) => d<Overlay>(api.post('/sld/live', { doc })),
  draft: (id: number) => d<DraftInfo>(api.get(`/sld/${id}/draft`)),
  putDraft: (id: number, doc: SldDoc, baseVersion?: number, resetHistory = false) =>
    d<DraftInfo>(api.put(`/sld/${id}/draft`, { doc, base_version: baseVersion, reset_history: resetHistory })),
  discardDraft: (id: number) => api.delete(`/sld/${id}/draft`).then(() => undefined),
  pushOp: (id: number, label: string, doit: Patch, undo: Patch) => d<DraftInfo>(api.post(`/sld/${id}/draft/ops`, { label, do: doit, undo })),
  undo: (id: number) => d<DraftInfo & { patch: Patch; label: string }>(api.post(`/sld/${id}/draft/undo`)),
  redo: (id: number) => d<DraftInfo & { patch: Patch; label: string }>(api.post(`/sld/${id}/draft/redo`)),
  insertNode: (doc: SldDoc, edgeId: string, node: SldNode) => d<OpResult>(api.post('/sld/ops/insert-node', { doc, edge_id: edgeId, node })),
  moveCircuit: (doc: SldDoc, nodeId: string, dx: number, dy: number) => d<OpResult>(api.post('/sld/ops/move-circuit', { doc, node_id: nodeId, dx, dy })),
  rotateCircuit: (doc: SldDoc, nodeId: string, degrees: number, rotateNodes: boolean) =>
    d<OpResult>(api.post('/sld/ops/rotate-circuit', { doc, node_id: nodeId, degrees, rotate_nodes: rotateNodes })),
  rotateNode: (doc: SldDoc, nodeId: string, degrees: number) => d<OpResult>(api.post('/sld/ops/rotate-node', { doc, node_id: nodeId, degrees })),
  reportUrl: (id: number, version?: number) => `/sld/${id}/report.pdf${version ? `?version=${version}` : ''}`,
  reportPdf: (id: number, version?: number) => api.get(`/sld/${id}/report.pdf`, { params: version ? { version } : undefined, responseType: 'blob' }).then((r) => r.data as Blob),
};

export interface AssetHit {
  asset_id: string;
  asset_type: string;
  name: string;
  feeder_id?: string | null;
  substation_id?: string | null;
}
export const searchAssets = (q: string, type?: string) => d<{ items: AssetHit[] }>(api.get('/assets/search', { params: { q, limit: 15, type } })).then((r) => r.items);
export const getAsset = (id: string) => d<Record<string, any>>(api.get(`/assets/${encodeURIComponent(id)}`));

export interface SeriesResponse {
  asset_id: string;
  fields: string[];
  points: { ts: string; [k: string]: number | string | null }[];
}
export const telemetrySeries = (assetId: string, fields: string[], range = '1h') =>
  d<SeriesResponse>(api.get('/telemetry/series', { params: { asset_id: assetId, fields: fields.join(','), range, bucket: 'auto' } }));
