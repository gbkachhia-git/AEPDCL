import { describe, expect, it } from 'vitest';
import type { GraphDto, OpDef } from './api';
import { buildMod, defaultsFor, layoutGraph, missingRequired, modsFromRecommendation, primitiveColumns, targetValue } from './helpers';

const addCap: OpDef = { op: 'add_capacitor', label: 'Add capacitor', group: 'Reactive power / voltage', params: [{ key: 'bus', label: 'At bus', type: 'element:bus' }, { key: 'q_mvar', label: 'Size', type: 'number', default: 0.3 }] };
const scale: OpDef = { op: 'scale_load', label: 'Scale load', group: 'Load', params: [{ key: 'target', label: 'Target', type: 'target', default: 'all' }, { key: 'factor', label: 'Factor', type: 'number', default: 1.2 }] };

describe('modification building', () => {
  it('takes defaults from the catalog and reports missing required parameters', () => {
    expect(defaultsFor(addCap)).toEqual({ q_mvar: 0.3 });
    expect(missingRequired(addCap, defaultsFor(addCap))).toEqual(['At bus']);
    expect(missingRequired(addCap, { ...defaultsFor(addCap), bus: 'BUS-SS01-A' })).toEqual([]);
  });
  it('coerces numbers and keeps element ids', () => {
    expect(buildMod(addCap, { bus: 'BUS-SS01-A', q_mvar: '0.6' })).toEqual({ op: 'add_capacitor', bus: 'BUS-SS01-A', q_mvar: 0.6 });
  });
  it('maps the target picker onto the engine target syntax', () => {
    expect(targetValue('all')).toBe('all');
    expect(targetValue('FDR-SS01-02')).toEqual({ feeder_id: 'FDR-SS01-02' });
    expect(targetValue('SS04')).toEqual({ substation_id: 'SS04' });
    expect(targetValue('LOAD-DT-0001')).toBe('LOAD-DT-0001');
    expect(buildMod(scale, { target: 'FDR-SS01-01', factor: 1.5 })).toEqual({ op: 'scale_load', target: { feeder_id: 'FDR-SS01-01' }, factor: 1.5 });
  });
  it('drops empty optional values', () => {
    expect(buildMod(scale, { target: 'all', factor: '' })).toEqual({ op: 'scale_load', target: 'all' });
  });
});

describe('graph layout', () => {
  const g: GraphDto = {
    nodes: [
      { id: 'A', name: 'A', vn_kv: 11, proposed: false, changed: true, vm_pu: 1, vm_pu_base: 1, level: 'normal' },
      { id: 'B', name: 'B', vn_kv: 11, proposed: false, changed: false, vm_pu: 1, vm_pu_base: 1, level: 'normal' },
      { id: 'C', name: 'C', vn_kv: 11, proposed: true, changed: true, vm_pu: 1, vm_pu_base: null, level: 'normal' },
      { id: 'D', name: 'D', vn_kv: 0.4, proposed: false, changed: false, vm_pu: 1, vm_pu_base: 1, level: 'normal' },
    ],
    edges: [{ id: 'e1', from: 'A', to: 'B', kind: 'line', proposed: false, closed: true }, { id: 'e2', from: 'B', to: 'D', kind: 'trafo', proposed: false, closed: true }],
  };
  it('places changed buses at depth 0 and their neighbours further right, without overlapping rows', () => {
    const pos = Object.fromEntries(layoutGraph(g).map((p) => [p.id, p]));
    expect(pos.A.x).toBe(0);
    expect(pos.C.x).toBe(0);
    expect(pos.A.y).not.toBe(pos.C.y);
    expect(pos.B.x).toBeGreaterThan(pos.A.x);
    expect(pos.D.x).toBeGreaterThan(pos.B.x);
  });
});

describe('optimiser result helpers', () => {
  it('extracts applicable modifications and ignores malformed entries', () => {
    expect(modsFromRecommendation({ modifications: [{ op: 'add_capacitor', bus: 'X', q_mvar: 0.3 }, { nope: 1 } as never] })).toHaveLength(1);
    expect(modsFromRecommendation(undefined)).toEqual([]);
  });
  it('selects primitive columns for the generic table', () => {
    expect(primitiveColumns([{ bus: 'B1', size: 0.3, nested: { a: 1 }, ok: true }])).toEqual(['bus', 'size', 'ok']);
    expect(primitiveColumns([])).toEqual([]);
  });
});
