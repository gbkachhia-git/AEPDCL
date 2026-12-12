import { describe, expect, it } from 'vitest';
import { checkConnectionLocal, closedPath, voltageCompatible } from './rules';
import { applyPatch, companionLoad, downstreamIds, isEmptyPatch, makeNode, makePatch, nextAssetId, snap } from './patch';
import type { PortSpec, Rules, SldDoc, SldEdge, SldNode } from './types';

// Same shape as GET /sld/rules (subset of the engine matrix; handles per node type are the real PORTS)
const P = (side: PortSpec['side'], role: string, max: number | null, v: string): PortSpec => ({ side, role, max, v });
const rules: Rules = {
  schema_version: '1.0',
  voltage_tolerance: 0.12,
  node_types: [],
  default_size: { circuit_breaker: [40, 40], distribution_transformer: [60, 80], load: [70, 50] },
  ports: {
    grid_source: { out: P('bottom', 'out', null, 'voltage_kv') },
    busbar: { top: P('top', 'bus', null, 'voltage_kv'), bottom: P('bottom', 'bus', null, 'voltage_kv') },
    power_transformer: { hv: P('top', 'hv', 1, 'hv_kv'), lv: P('bottom', 'lv', 1, 'lv_kv') },
    distribution_transformer: { hv: P('top', 'hv', 1, 'hv_kv'), lv: P('bottom', 'lv', 1, 'lv_kv') },
    circuit_breaker: { a: P('top', 'a', 1, 'voltage_kv'), b: P('bottom', 'b', 1, 'voltage_kv') },
    isolator: { a: P('top', 'a', 1, 'voltage_kv'), b: P('bottom', 'b', 1, 'voltage_kv') },
    feeder: { in: P('top', 'in', 1, 'voltage_kv'), out: P('bottom', 'out', null, 'voltage_kv') },
    load: { conn: P('top', 'load', 1, 'voltage_kv') },
    meter: { conn: P('top', 'tap', 1, 'voltage_kv') },
  },
  matrix: {
    grid_source: ['busbar', 'power_transformer', 'circuit_breaker'],
    busbar: ['grid_source', 'power_transformer', 'circuit_breaker', 'isolator', 'feeder', 'distribution_transformer'],
    power_transformer: ['grid_source', 'busbar', 'circuit_breaker', 'feeder'],
    distribution_transformer: ['busbar', 'circuit_breaker', 'feeder', 'load', 'meter'],
    circuit_breaker: ['grid_source', 'busbar', 'power_transformer', 'isolator', 'feeder', 'distribution_transformer'],
    isolator: ['busbar', 'circuit_breaker', 'feeder'],
    feeder: ['busbar', 'power_transformer', 'circuit_breaker', 'isolator', 'distribution_transformer', 'feeder', 'load', 'meter'],
    load: ['distribution_transformer', 'feeder', 'busbar', 'circuit_breaker', 'meter'],
    meter: ['busbar', 'distribution_transformer', 'feeder', 'power_transformer', 'load'],
  },
};

const n = (id: string, type: SldNode['type'], data: SldNode['data'] = {}, x = 0, y = 0): SldNode => ({ id, type, position: { x, y }, data: { asset_id: id, ...data } });
const e = (id: string, source: string, sh: string, target: string, th: string, data: SldEdge['data'] = {}): SldEdge => ({ id, source, sourceHandle: sh, target, targetHandle: th, data });

// GS(33) -> BUS33 -> PTR(33/11) -> BUS11 -> CB(11) -> FDR(11) -> DT(11/0.433) -> LOAD
const nodes: SldNode[] = [
  n('GS', 'grid_source', { voltage_kv: 33 }, 0, 0),
  n('BUS33', 'busbar', { voltage_kv: 33 }, 0, 100),
  n('PTR', 'power_transformer', { hv_kv: 33, lv_kv: 11 }, 0, 200),
  n('BUS11', 'busbar', { voltage_kv: 11 }, 0, 300),
  n('CB1', 'circuit_breaker', { voltage_kv: 11, state: 'closed' }, 0, 400),
  n('F1', 'feeder', { voltage_kv: 11 }, 0, 500),
  n('DT1', 'distribution_transformer', { hv_kv: 11, lv_kv: 0.433 }, 0, 600),
  n('L1', 'load', { voltage_kv: 0.433 }, 0, 700),
  n('CB2', 'circuit_breaker', { voltage_kv: 11, state: 'closed' }, 200, 400),
  n('F2', 'feeder', { voltage_kv: 11 }, 200, 500),
  n('DT9', 'distribution_transformer', { hv_kv: 11, lv_kv: 0.433 }, 400, 600),
];
const edges: SldEdge[] = [
  e('1', 'GS', 'out', 'BUS33', 'top'),
  e('2', 'BUS33', 'bottom', 'PTR', 'hv'),
  e('3', 'PTR', 'lv', 'BUS11', 'top'),
  e('4', 'BUS11', 'bottom', 'CB1', 'a'),
  e('5', 'CB1', 'b', 'F1', 'in'),
  e('6', 'F1', 'out', 'DT1', 'hv'),
  e('7', 'DT1', 'lv', 'L1', 'conn'),
  e('8', 'BUS11', 'bottom', 'CB2', 'a'),
  e('9', 'CB2', 'b', 'F2', 'in'),
];
const g = { nodes, edges };

describe('voltageCompatible', () => {
  it('treats LT nominal values as one class and unknown as null', () => {
    expect(voltageCompatible(0.4, 0.433, 0.12)).toBe(true);
    expect(voltageCompatible(11, 11.5, 0.12)).toBe(true);
    expect(voltageCompatible(11, 33, 0.12)).toBe(false);
    expect(voltageCompatible(11, null, 0.12)).toBeNull();
  });
});

describe('checkConnectionLocal (port of engines.sld.check_connection)', () => {
  it('accepts a valid connection and reports no reasons', () => {
    const r = checkConnectionLocal(rules, g, { source: 'F2', sourceHandle: 'out', target: 'DT9', targetHandle: 'hv' });
    expect(r.ok).toBe(true);
    expect(r.reasons.filter((x) => x.severity === 'error')).toEqual([]);
  });

  it('refuses a self connection', () => {
    const r = checkConnectionLocal(rules, g, { source: 'F1', sourceHandle: 'out', target: 'F1', targetHandle: 'in' });
    expect(r.ok).toBe(false);
    expect(r.reasons[0].rule).toBe('SELF_LOOP');
  });

  it('refuses incompatible types (grid source straight onto a DT)', () => {
    const r = checkConnectionLocal(rules, g, { source: 'GS', sourceHandle: 'out', target: 'DT9', targetHandle: 'hv' });
    expect(r.ok).toBe(false);
    expect(r.reasons.map((x) => x.rule)).toContain('CONN_NOT_ALLOWED');
  });

  it('refuses a voltage mismatch and says why', () => {
    const r = checkConnectionLocal(rules, g, { source: 'CB2', sourceHandle: 'a', target: 'PTR', targetHandle: 'hv' }); // 11 kV breaker onto a 33 kV winding
    expect(r.ok).toBe(false);
    expect(r.reasons.find((x) => x.rule === 'VOLTAGE_MISMATCH')?.message).toMatch(/11 kV.*33 kV/);
  });

  it('refuses a second connection on a single-connection port', () => {
    // PTR.lv already feeds BUS11 (max 1)
    const r = checkConnectionLocal(rules, g, { source: 'PTR', sourceHandle: 'lv', target: 'BUS33', targetHandle: 'bottom' });
    expect(r.ok).toBe(false);
    expect(r.reasons.map((x) => x.rule)).toContain('PORT_OVERLOAD');
  });

  it('refuses unknown handles', () => {
    const r = checkConnectionLocal(rules, g, { source: 'F2', sourceHandle: 'nope', target: 'DT9', targetHandle: 'hv' });
    expect(r.reasons.map((x) => x.rule)).toContain('UNKNOWN_HANDLE');
  });

  it('refuses a closed loop through a radial feeder but allows a normally-open tie', () => {
    const loop = checkConnectionLocal(rules, g, { source: 'F2', sourceHandle: 'out', target: 'F1', targetHandle: 'in' }, false);
    // F1 already has an input -> PORT_OVERLOAD; and F2/F1 are already connected through BUS11 -> FEEDER_LOOP
    expect(loop.ok).toBe(false);
    expect(loop.reasons.map((x) => x.rule)).toContain('FEEDER_LOOP');
    const tie = checkConnectionLocal(rules, g, { source: 'F2', sourceHandle: 'out', target: 'F1', targetHandle: 'out' }, true);
    expect(tie.reasons.map((x) => x.rule)).not.toContain('FEEDER_LOOP');
  });

  it('an OPEN breaker breaks the loop path, so the same link is then allowed', () => {
    const open = { nodes: nodes.map((x) => (x.id === 'CB2' ? { ...x, data: { ...x.data, state: 'open' as const } } : x)), edges };
    expect(closedPath(open, 'F2', 'F1')).toBeNull();
    expect(closedPath(g, 'F2', 'F1')).not.toBeNull();
  });

  it('flags duplicates as a warning, and unspecified voltage as info', () => {
    const dup = checkConnectionLocal(rules, g, { source: 'F1', sourceHandle: 'out', target: 'DT1', targetHandle: 'hv' });
    expect(dup.reasons.map((x) => x.rule)).toContain('DUP_EDGE');
    const nov = { nodes: [...nodes, n('X', 'feeder', {})], edges };
    const r = checkConnectionLocal(rules, nov, { source: 'X', sourceHandle: 'out', target: 'DT9', targetHandle: 'hv' });
    expect(r.ok).toBe(true);
    expect(r.severity).toBe('info');
  });

  it('meters are measurement taps: they do not consume port capacity', () => {
    const withMeter = { nodes: [...nodes, n('M1', 'meter', { voltage_kv: 0.433 })], edges: [...edges, e('m1', 'DT1', 'lv', 'M1', 'conn')] };
    const r = checkConnectionLocal(rules, withMeter, { source: 'DT1', sourceHandle: 'lv', target: 'M1', targetHandle: 'conn' });
    expect(r.reasons.map((x) => x.rule)).not.toContain('PORT_OVERLOAD');
  });
});

describe('patches', () => {
  const doc: SldDoc = { nodes, edges };

  it('makePatch/applyPatch round-trip and are element-granular', () => {
    const moved = { nodes: nodes.map((x) => (x.id === 'F1' ? { ...x, position: { x: 40, y: 500 } } : x)), edges };
    const p = makePatch(doc, moved);
    expect(p.nodes.upsert.map((x) => x.id)).toEqual(['F1']);
    expect(p.edges.upsert).toEqual([]);
    expect(applyPatch(doc, p).nodes.find((x) => x.id === 'F1')!.position.x).toBe(40);
    expect(isEmptyPatch(makePatch(doc, doc))).toBe(true);
  });

  it('undo = inverse patch restores the document exactly', () => {
    const added = { nodes: [...nodes, n('NEW', 'isolator', { voltage_kv: 11 })], edges: [...edges, e('x', 'F2', 'out', 'NEW', 'a')] };
    const doP = makePatch(doc, added);
    const undoP = makePatch(added, doc);
    const after = applyPatch(doc, doP);
    expect(after.nodes).toHaveLength(nodes.length + 1);
    const back = applyPatch(after, undoP);
    expect(back.nodes.map((x) => x.id).sort()).toEqual(nodes.map((x) => x.id).sort());
    expect(back.edges.map((x) => x.id).sort()).toEqual(edges.map((x) => x.id).sort());
  });

  it('removing a node drops its edges', () => {
    const p = { nodes: { upsert: [], remove: ['F1'] }, edges: { upsert: [], remove: [] } };
    const after = applyPatch(doc, p);
    expect(after.edges.find((x) => x.source === 'F1' || x.target === 'F1')).toBeUndefined();
  });

  it('downstreamIds follows the circuit away from the supply and not across ties', () => {
    expect([...downstreamIds(doc, 'CB1')].sort()).toEqual(['CB1', 'DT1', 'F1', 'L1']);
    const tied = { nodes, edges: [...edges, e('t', 'F1', 'out', 'F2', 'out', { connection_type: 'tie', normally_open: true })] };
    expect(downstreamIds(tied, 'CB1').has('F2')).toBe(false);
  });
});

describe('node factories', () => {
  it('assigns unique asset ids and snaps to the grid', () => {
    const doc: SldDoc = { nodes: [n('CB-NEW-1', 'circuit_breaker')], edges: [] };
    expect(nextAssetId('circuit_breaker', doc)).toBe('CB-NEW-2');
    expect(nextAssetId('circuit_breaker', doc, ['CB-NEW-2'])).toBe('CB-NEW-3');
    const node = makeNode('distribution_transformer', doc, { x: 133, y: 97 }, rules);
    expect(node.position.x % 20).toBe(0);
    expect(node.position.y % 20).toBe(0);
    expect(node.data.hv_kv).toBe(11);
    expect(snap(31)).toBe(40);
  });

  it('a new DT gets a companion LV load that satisfies the transformer rule', () => {
    const dt = makeNode('distribution_transformer', { nodes: [] }, { x: 0, y: 0 }, rules);
    const { node, edge } = companionLoad(dt, rules);
    expect(node.data.virtual).toBe(true);
    expect(edge.sourceHandle).toBe('lv');
    const r = checkConnectionLocal(rules, { nodes: [dt, node], edges: [] }, { source: dt.id, sourceHandle: 'lv', target: node.id, targetHandle: 'conn' });
    expect(r.ok).toBe(true);
  });
});
