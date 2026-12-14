/** Pure helpers for the agents UI (unit-tested in format.test.ts). */
import type { Graph, GraphNode, PlaybookStep, Proposal, ProposalAction, RunStatus, Step } from './api';

export type ChipColor = 'default' | 'info' | 'warning' | 'success' | 'error';

export const RUN_STATUS: Record<RunStatus, { label: string; color: ChipColor }> = {
  queued: { label: 'Queued', color: 'default' },
  running: { label: 'Running', color: 'info' },
  awaiting_approval: { label: 'Awaiting approval', color: 'warning' },
  completed: { label: 'Completed', color: 'success' },
  failed: { label: 'Failed', color: 'error' },
  cancelled: { label: 'Cancelled', color: 'default' },
};

export const PROPOSAL_STATUS: Record<string, { label: string; color: ChipColor }> = {
  pending: { label: 'Pending approval', color: 'warning' },
  approved: { label: 'Approved', color: 'info' },
  executing: { label: 'Executing…', color: 'info' },
  executed: { label: 'Executed', color: 'success' },
  rejected: { label: 'Rejected', color: 'default' },
  failed: { label: 'Failed', color: 'error' },
  expired: { label: 'Expired', color: 'default' },
};

export const confidencePct = (c: number | null | undefined): string => (c === null || c === undefined || Number.isNaN(c) ? '—' : `${Math.round(c * 100)} %`);

export function confidenceLevel(c: number | null | undefined): 'high' | 'medium' | 'low' | 'none' {
  if (c === null || c === undefined || Number.isNaN(c)) return 'none';
  return c >= 0.8 ? 'high' : c >= 0.5 ? 'medium' : 'low';
}

export const humanize = (k: string): string => {
  const unit = /_(pct|pu)$/i.exec(k); // restored_pct -> "Restored (%)", min_voltage_pu -> "Min voltage (pu)"
  const base = (unit ? k.slice(0, unit.index) : k).replace(/_/g, ' ').replace(/\b(pct|pu|mw|kva|kw|mvar)\b/gi, (m) => m.toUpperCase()).replace(/^./, (c) => c.toUpperCase());
  return unit ? `${base} (${unit[1].toLowerCase() === 'pct' ? '%' : 'pu'})` : base;
};

/** Steps grouped by parent for the nested timeline: roots are steps without a parent (plan / delegate / orchestrator tools). */
export interface StepNode {
  step: Step;
  children: Step[];
}
export function groupSteps(steps: Step[]): StepNode[] {
  const roots: StepNode[] = [];
  const bySeq = new Map<number, StepNode>();
  for (const s of [...steps].sort((a, b) => a.seq - b.seq)) {
    if (s.parent_seq != null && bySeq.has(s.parent_seq)) {
      bySeq.get(s.parent_seq)!.children.push(s);
    } else {
      const n = { step: s, children: [] };
      roots.push(n);
      bySeq.set(s.seq, n);
    }
  }
  return roots;
}

export function agentLabel(key: string): string {
  return key === 'orchestrator' ? 'Orchestrator' : key === 'execution' ? 'Approved execution' : humanize(key);
}

export function actionLabel(a: ProposalAction): string {
  const args = a.args ?? {};
  if (a.type === 'switching') return `${humanize(String(args.action ?? 'operate'))} ${String(args.asset_id ?? '')}`.trim();
  if (a.type === 'publish') {
    const t = Array.isArray(args.targets) ? (args.targets as string[]).join(' + ') : 'configured systems';
    return `Publish "${String(args.kind ?? 'insight')}" to ${t}`;
  }
  return a.title || 'Advice';
}

export function impactRows(impact: Record<string, unknown> | null | undefined): [string, string][] {
  if (!impact) return [];
  const rows: [string, string][] = [];
  for (const [k, v] of Object.entries(impact)) {
    if (v === null || v === undefined || v === '' || (Array.isArray(v) && v.length === 0)) continue;
    if (typeof v === 'object' && !Array.isArray(v)) continue;
    const text = Array.isArray(v) ? v.join(', ') : typeof v === 'number' ? String(Math.round(v * 1000) / 1000) : String(v);
    rows.push([humanize(k), text]);
  }
  return rows;
}

export interface Approvability {
  allowed: boolean;
  reason?: string;
}
export function approvability(p: Pick<Proposal, 'status' | 'required_permissions'>, perms: readonly string[]): Approvability {
  if (p.status !== 'pending') return { allowed: false, reason: `This proposal is ${p.status}.` };
  const need = p.required_permissions?.length ? p.required_permissions : ['ai:approve'];
  const missing = need.filter((x) => !perms.includes(x) && !perms.includes('*'));
  return missing.length ? { allowed: false, reason: `You need the permission${missing.length > 1 ? 's' : ''}: ${missing.join(', ')}` } : { allowed: true };
}

export function parsePlaybook(text: string): { steps: PlaybookStep[]; error: string | null } {
  let data: unknown;
  try {
    data = JSON.parse(text || '[]');
  } catch (e) {
    return { steps: [], error: `Invalid JSON: ${(e as Error).message}` };
  }
  if (!Array.isArray(data)) return { steps: [], error: 'The playbook must be a JSON array of steps.' };
  const ids = new Set<string>();
  const steps: PlaybookStep[] = [];
  for (let i = 0; i < data.length; i += 1) {
    const s = data[i] as PlaybookStep;
    if (!s || typeof s !== 'object' || typeof s.tool !== 'string' || !s.tool) return { steps: [], error: `Step ${i + 1} needs a "tool".` };
    const id = s.id ?? `s${i + 1}`;
    if (ids.has(id)) return { steps: [], error: `Duplicate step id "${id}".` };
    ids.add(id);
    if (s.args !== undefined && (typeof s.args !== 'object' || s.args === null || Array.isArray(s.args))) return { steps: [], error: `Step ${id}: "args" must be an object.` };
    steps.push({ ...s, id });
  }
  return { steps, error: null };
}

/** Layered layout for the delegation graph: orchestrator | agents | tools. Pure so it can be tested without a DOM. */
export interface PlacedNode extends GraphNode {
  x: number;
  y: number;
  w: number;
  h: number;
}
export interface PlacedGraph {
  nodes: PlacedNode[];
  edges: { from: PlacedNode; to: PlacedNode; calls: number }[];
  width: number;
  height: number;
}
export function layoutGraph(g: Graph, colW = 230, rowH = 44, nodeW = 190, nodeH = 32): PlacedGraph {
  const cols: GraphNode[][] = [[], [], []];
  for (const n of g.nodes) {
    if (n.type === 'orchestrator') cols[0].push(n);
    else if (n.type === 'tool') cols[2].push(n);
    else cols[1].push(n);
  }
  cols.forEach((c) => c.sort((a, b) => a.label.localeCompare(b.label)));
  const rows = Math.max(1, ...cols.map((c) => c.length));
  const height = rows * rowH + 16;
  const placed = new Map<string, PlacedNode>();
  cols.forEach((col, ci) => {
    const offset = ((rows - col.length) * rowH) / 2 + 8;
    col.forEach((n, i) => placed.set(n.id, { ...n, x: 8 + ci * colW, y: offset + i * rowH, w: nodeW, h: nodeH }));
  });
  const edges = g.edges.flatMap((e) => {
    const from = placed.get(e.from);
    const to = placed.get(e.to);
    return from && to ? [{ from, to, calls: e.calls }] : [];
  });
  return { nodes: [...placed.values()], edges, width: 3 * colW - (colW - nodeW) + 8, height };
}

export function scheduleText(s: { interval_min?: number | null; daily_at?: string | null }): string {
  if (s.interval_min) return s.interval_min % 60 === 0 ? `every ${s.interval_min / 60} h` : `every ${s.interval_min} min`;
  if (s.daily_at) return `daily at ${s.daily_at} IST`;
  return '—';
}

/** Human-readable detail for one "alternative considered" (never a raw JSON dump): description/detail when present, else the known numeric fields. */
export function alternativeDetail(a: Record<string, unknown>): string {
  if (typeof a.description === 'string' && a.description) return a.description;
  if (typeof a.detail === 'string' && a.detail) return a.detail;
  const parts: string[] = [];
  const num = (v: unknown): number | null => (typeof v === 'number' && Number.isFinite(v) ? v : null);
  const restored = num(a.restored_pct);
  if (restored !== null) parts.push(`restores ${Math.round(restored)} % of the affected load`);
  const vm = num(a.min_vm_pu);
  if (vm !== null) parts.push(`predicted min voltage ${vm.toFixed(3)} pu`);
  const load = num(a.max_loading_pct);
  if (load !== null) parts.push(`max loading ${load.toFixed(1)} %`);
  if (parts.length) return parts.join(', ');
  const rest = Object.entries(a)
    .filter(([k, v]) => !['type', 'switch', 'feasible'].includes(k) && (typeof v === 'string' || typeof v === 'number'))
    .map(([k, v]) => `${humanize(k)}: ${v}`);
  return rest.join(', ') || '—';
}
