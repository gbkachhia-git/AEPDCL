/** Document patches (undo/redo log), graph helpers and id/geometry utilities. Mirrors backend `modules/sld/patch.py`. */
import type { Patch, Rules, SldDoc, SldEdge, SldNode, SldType } from './types';

export const GRID = 20;
export const snap = (v: number, g = GRID) => Math.round(v / g) * g;
export const round2 = (v: number) => Math.round(v * 100) / 100;

export const emptyPatch = (): Patch => ({ nodes: { upsert: [], remove: [] }, edges: { upsert: [], remove: [] } });
export const isEmptyPatch = (p: Patch) => !(p.nodes.upsert.length || p.nodes.remove.length || p.edges.upsert.length || p.edges.remove.length);

const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);

/** Patch that turns `before` into `after` (element granularity). */
export function makePatch(before: Pick<SldDoc, 'nodes' | 'edges'>, after: Pick<SldDoc, 'nodes' | 'edges'>): Patch {
  const bn = new Map(before.nodes.map((n) => [n.id, n]));
  const an = new Map(after.nodes.map((n) => [n.id, n]));
  const be = new Map(before.edges.map((e) => [e.id, e]));
  const ae = new Map(after.edges.map((e) => [e.id, e]));
  return {
    nodes: { upsert: after.nodes.filter((n) => !same(bn.get(n.id), n)), remove: before.nodes.filter((n) => !an.has(n.id)).map((n) => n.id) },
    edges: { upsert: after.edges.filter((e) => !same(be.get(e.id), e)), remove: before.edges.filter((e) => !ae.has(e.id)).map((e) => e.id) },
  };
}

/** NEW doc with the patch applied: removals first, then upserts; an edge whose endpoint vanished is dropped. */
export function applyPatch(doc: Pick<SldDoc, 'nodes' | 'edges'>, patch: Patch): Pick<SldDoc, 'nodes' | 'edges'> {
  const nodes = new Map(doc.nodes.map((n) => [n.id, n]));
  const edges = new Map(doc.edges.map((e) => [e.id, e]));
  patch.nodes.remove.forEach((i) => nodes.delete(i));
  patch.edges.remove.forEach((i) => edges.delete(i));
  patch.nodes.upsert.forEach((n) => nodes.set(n.id, n));
  patch.edges.upsert.forEach((e) => edges.set(e.id, e));
  return { nodes: [...nodes.values()], edges: [...edges.values()].filter((e) => nodes.has(e.source) && nodes.has(e.target)) };
}

/** Elements reachable from `start` moving AWAY from the supply (greater y), never through a normally-open tie. */
export function downstreamIds(doc: Pick<SldDoc, 'nodes' | 'edges'>, start: string): Set<string> {
  const y = new Map(doc.nodes.map((n) => [n.id, n.position.y]));
  const adj = new Map<string, { to: string; e: SldEdge }[]>();
  for (const e of doc.edges) {
    if (!y.has(e.source) || !y.has(e.target)) continue;
    (adj.get(e.source) ?? adj.set(e.source, []).get(e.source)!).push({ to: e.target, e });
    (adj.get(e.target) ?? adj.set(e.target, []).get(e.target)!).push({ to: e.source, e });
  }
  const seen = new Set([start]);
  const q = [start];
  while (q.length) {
    const cur = q.shift()!;
    for (const { to, e } of adj.get(cur) ?? []) {
      if (seen.has(to)) continue;
      if (e.data?.normally_open && e.data?.connection_type === 'tie') continue;
      if ((y.get(to) ?? 0) >= (y.get(cur) ?? 0) - 1e-6 && (y.get(to) ?? 0) > (y.get(start) ?? 0) - 1e-6) {
        seen.add(to);
        q.push(to);
      }
    }
  }
  return seen;
}

export const ID_PREFIX: Record<SldType, string> = {
  grid_source: 'GS', busbar: 'BUS', power_transformer: 'PTR', circuit_breaker: 'CB', isolator: 'ISO', switch: 'SW', feeder: 'FDR',
  distribution_transformer: 'DT', capacitor_bank: 'CAP', generator: 'GEN', solar_pv: 'SOL', battery: 'BESS', load: 'LOAD', meter: 'MTR',
};

export const TYPE_LABEL: Record<SldType, string> = {
  grid_source: 'Grid source', busbar: 'Busbar', power_transformer: 'Power transformer', circuit_breaker: 'Circuit breaker', isolator: 'Isolator',
  switch: 'Switch', feeder: 'Feeder', distribution_transformer: 'Distribution transformer', capacitor_bank: 'Capacitor bank', generator: 'Generator',
  solar_pv: 'Solar PV', battery: 'Battery storage', load: 'Load', meter: 'Meter',
};

/** Unique id of the form CB-NEW-3 that exists neither in the document nor (best effort) in `taken`. */
export function nextAssetId(type: SldType, doc: Pick<SldDoc, 'nodes'>, taken: Iterable<string> = []): string {
  const used = new Set<string>([...taken, ...doc.nodes.flatMap((n) => [n.id, n.data.asset_id ?? ''])]);
  for (let i = 1; i < 10000; i++) {
    const id = `${ID_PREFIX[type]}-NEW-${i}`;
    if (!used.has(id)) return id;
  }
  return `${ID_PREFIX[type]}-NEW-${Date.now()}`;
}

export function defaultSize(rules: Rules | undefined, type: SldType): [number, number] {
  return rules?.default_size?.[type] ?? FALLBACK_SIZE[type];
}

export const FALLBACK_SIZE: Record<SldType, [number, number]> = {
  grid_source: [70, 60], busbar: [200, 14], power_transformer: [60, 80], circuit_breaker: [40, 40], isolator: [40, 40], switch: [40, 40], feeder: [120, 36],
  distribution_transformer: [60, 80], capacitor_bank: [50, 60], generator: [60, 60], solar_pv: [60, 60], battery: [60, 60], load: [70, 50], meter: [40, 40],
};

/** Properties for a node freshly dropped from the palette. */
export function newNodeData(type: SldType, assetId: string): SldNode['data'] {
  const base = { label: assetId, asset_id: assetId, status: 'in_service' } as SldNode['data'];
  switch (type) {
    case 'grid_source': return { ...base, voltage_kv: 33 };
    case 'busbar': return { ...base, voltage_kv: 11 };
    case 'power_transformer': return { ...base, hv_kv: 33, lv_kv: 11, rating: 10, rating_unit: 'MVA' };
    case 'distribution_transformer': return { ...base, hv_kv: 11, lv_kv: 0.433, rating: 315, rating_unit: 'kVA' };
    case 'circuit_breaker':
    case 'isolator':
    case 'switch': return { ...base, voltage_kv: 11, state: 'closed' };
    case 'load': return { ...base, voltage_kv: 0.433, rating: 0, rating_unit: 'kW' };
    case 'meter': return { ...base, voltage_kv: 0.433 };
    default: return { ...base, voltage_kv: 11 };
  }
}

export function makeNode(type: SldType, doc: Pick<SldDoc, 'nodes'>, pos: { x: number; y: number }, rules?: Rules, taken: Iterable<string> = []): SldNode {
  const id = nextAssetId(type, doc, taken);
  const [w, h] = defaultSize(rules, type);
  return { id, type, position: { x: snap(pos.x - w / 2), y: snap(pos.y - h / 2) }, width: w, height: h, rotation: 0, data: newNodeData(type, id) };
}

/** Companion LV load (aggregated consumers) added with a new distribution transformer so it satisfies the transformer rule. */
export function companionLoad(dt: SldNode, rules?: Rules): { node: SldNode; edge: SldEdge } {
  const [w, h] = defaultSize(rules, 'load');
  const id = `LOAD:${dt.id}`;
  return {
    node: { id, type: 'load', position: { x: dt.position.x, y: dt.position.y + (dt.height ?? 80) + 60 }, width: w, height: h, rotation: 0, data: { label: 'Consumers', virtual: true, voltage_kv: 0.433 } },
    edge: { id: `e-${dt.id}-${id}`, source: dt.id, sourceHandle: 'lv', target: id, targetHandle: 'conn', type: 'smoothstep', data: { connection_type: 'lt', voltage_kv: 0.433 } },
  };
}

export function edgeId(s: string, sh: string | null | undefined, t: string, th: string | null | undefined): string {
  return `e-${s}${sh ? ':' + sh : ''}-${t}${th ? ':' + th : ''}`;
}
