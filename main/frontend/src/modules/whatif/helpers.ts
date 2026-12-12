import type { GraphDto, Mod, OpDef, ParamDef } from './api';

export const isElementParam = (p: ParamDef): p is ParamDef & { type: `element:${string}` } => p.type.startsWith('element:');
export const elementKind = (p: ParamDef): string => p.type.split(':')[1] ?? '';

export function defaultsFor(op: OpDef): Record<string, unknown> {
  const v: Record<string, unknown> = {};
  op.params.forEach((p) => {
    if (p.default !== undefined) v[p.key] = p.default;
  });
  return v;
}

/** A parameter is required when the catalog gives it no default (element pickers, free text). */
export function missingRequired(op: OpDef, values: Record<string, unknown>): string[] {
  return op.params.filter((p) => p.default === undefined && (values[p.key] === undefined || values[p.key] === '' || values[p.key] === null)).map((p) => p.label);
}

/** Translate the "target" picker value into the engine's target syntax: 'all' | load id | {feeder_id} | {substation_id}. */
export function targetValue(raw: unknown): unknown {
  const s = String(raw ?? 'all');
  if (s === 'all') return 'all';
  if (s.startsWith('FDR-')) return { feeder_id: s };
  if (/^SS\d+$/.test(s)) return { substation_id: s };
  return s;
}

export function buildMod(op: OpDef, values: Record<string, unknown>): Mod {
  const out: Mod = { op: op.op };
  op.params.forEach((p) => {
    const raw = values[p.key];
    if (raw === undefined || raw === '' || raw === null) return;
    out[p.key] = p.type === 'target' ? targetValue(raw) : p.type === 'number' ? Number(raw) : raw;
  });
  return out;
}

/** Layered layout (BFS depth from the changed buses) for the small what-if graph — no external layout lib needed. */
export function layoutGraph(g: GraphDto): { id: string; x: number; y: number }[] {
  const adj = new Map<string, string[]>();
  g.nodes.forEach((n) => adj.set(n.id, []));
  g.edges.forEach((e) => {
    adj.get(e.from)?.push(e.to);
    adj.get(e.to)?.push(e.from);
  });
  const depth = new Map<string, number>();
  const queue = g.nodes.filter((n) => n.changed).map((n) => n.id);
  queue.forEach((id) => depth.set(id, 0));
  for (let i = 0; i < queue.length; i++) {
    const id = queue[i];
    for (const nb of adj.get(id) ?? []) if (!depth.has(nb)) { depth.set(nb, (depth.get(id) as number) + 1); queue.push(nb); }
  }
  const rows = new Map<number, number>();
  return g.nodes.map((n) => {
    const d = depth.get(n.id) ?? 0;
    const r = rows.get(d) ?? 0;
    rows.set(d, r + 1);
    return { id: n.id, x: d * 230, y: r * 74 };
  });
}

/** Turn engine optimiser output into modification edits the user can add to the scenario. */
export function modsFromRecommendation(result: { modifications?: Mod[] } | undefined): Mod[] {
  return Array.isArray(result?.modifications) ? (result!.modifications as Mod[]).filter((m) => m && typeof m.op === 'string') : [];
}

/** Columns for a generic recommendation table: only primitive-valued keys of the first row. */
export function primitiveColumns(rows: Record<string, unknown>[] | undefined, max = 9): string[] {
  const r = rows?.[0];
  if (!r) return [];
  return Object.keys(r).filter((k) => ['string', 'number', 'boolean'].includes(typeof r[k])).slice(0, max);
}
