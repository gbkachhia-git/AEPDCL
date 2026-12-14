import { describe, expect, it } from 'vitest';
import type { Graph, Step } from './api';
import { actionLabel, alternativeDetail, approvability, confidenceLevel, confidencePct, groupSteps, humanize, impactRows, layoutGraph, parsePlaybook, scheduleText } from './format';

const step = (seq: number, parent: number | null, extra: Partial<Step> = {}): Step => ({ seq, parent_seq: parent, agent: 'orchestrator', tool: 't', kind: 'read', status: 'ok', ...extra });

describe('groupSteps', () => {
  it('nests child steps under their delegation step and keeps order', () => {
    const tree = groupSteps([step(3, 2), step(1, null, { kind: 'plan' }), step(2, null, { kind: 'delegate' }), step(4, 2), step(5, null)]);
    expect(tree.map((n) => n.step.seq)).toEqual([1, 2, 5]);
    expect(tree[1].children.map((c) => c.seq)).toEqual([3, 4]);
  });
  it('treats a step whose parent is unknown as a root (never drops steps)', () => {
    expect(groupSteps([step(9, 4)]).map((n) => n.step.seq)).toEqual([9]);
  });
});

describe('approvability (UI mirror of the server gate)', () => {
  it('requires ai:approve, and ops:switch for switching proposals', () => {
    const sw = { status: 'pending' as const, required_permissions: ['ai:approve', 'ops:switch'] };
    expect(approvability(sw, ['ai:approve']).allowed).toBe(false);
    expect(approvability(sw, ['ai:approve']).reason).toContain('ops:switch');
    expect(approvability(sw, ['ai:approve', 'ops:switch']).allowed).toBe(true);
    expect(approvability({ status: 'pending', required_permissions: ['ai:approve'] }, []).allowed).toBe(false);
    expect(approvability({ status: 'pending', required_permissions: null }, ['ai:approve']).allowed).toBe(true);
  });
  it('never allows deciding a non-pending proposal', () => {
    for (const status of ['approved', 'executing', 'executed', 'rejected', 'failed', 'expired'] as const) {
      const r = approvability({ status, required_permissions: ['ai:approve'] }, ['ai:approve', '*']);
      expect(r.allowed).toBe(false);
      expect(r.reason).toContain(status);
    }
  });
  it('honours the superuser grant', () => {
    expect(approvability({ status: 'pending', required_permissions: ['ai:approve', 'ops:switch'] }, ['*']).allowed).toBe(true);
  });
});

describe('parsePlaybook', () => {
  it('accepts a valid playbook and assigns step ids', () => {
    const r = parsePlaybook('[{"tool":"assets.get","args":{"asset_id":"{{params.asset_id}}"}},{"tool":"assets.consumers","id":"x"}]');
    expect(r.error).toBeNull();
    expect(r.steps.map((s) => s.id)).toEqual(['s1', 'x']);
  });
  it.each([
    ['not json', 'Invalid JSON'],
    ['{"tool":"x"}', 'array'],
    ['[{"args":{}}]', 'needs a "tool"'],
    ['[{"tool":"a","id":"s"},{"tool":"b","id":"s"}]', 'Duplicate'],
    ['[{"tool":"a","args":[1]}]', 'must be an object'],
  ])('rejects %s', (text, msg) => {
    const r = parsePlaybook(text);
    expect(r.error).toContain(msg);
    expect(r.steps).toEqual([]);
  });
  it('treats an empty text as an empty playbook', () => {
    expect(parsePlaybook('').steps).toEqual([]);
  });
});

describe('formatting helpers', () => {
  it('formats confidence honestly (no data is an em dash, not 0 %)', () => {
    expect(confidencePct(null)).toBe('—');
    expect(confidencePct(undefined)).toBe('—');
    expect(confidencePct(0.924)).toBe('92 %');
    expect(confidenceLevel(0.9)).toBe('high');
    expect(confidenceLevel(0.6)).toBe('medium');
    expect(confidenceLevel(0.3)).toBe('low');
    expect(confidenceLevel(null)).toBe('none');
  });
  it('labels actions', () => {
    expect(actionLabel({ type: 'switching', args: { action: 'close', asset_id: 'SW-TIE-001' } })).toBe('Close SW-TIE-001');
    expect(actionLabel({ type: 'publish', args: { kind: 'restoration_plan', targets: ['OMS', 'SCADA'] } })).toBe('Publish "restoration_plan" to OMS + SCADA');
    expect(actionLabel({ type: 'advice', title: 'Schedule upgrade' })).toBe('Schedule upgrade');
  });
  it('turns the impact object into labelled rows and skips empty / nested values', () => {
    const rows = impactRows({ loading_before_pct: 113.689, loading_after_pct: 94.2, restored_dts: ['DT-1', 'DT-2'], warnings: [], note: null, nested: { a: 1 } });
    expect(rows).toEqual([
      ['Loading before (%)', '113.689'],
      ['Loading after (%)', '94.2'],
      ['Restored dts', 'DT-1, DT-2'],
    ]);
    expect(impactRows(null)).toEqual([]);
    expect(humanize('min_voltage_pu')).toBe('Min voltage (pu)');
  });
  it('describes schedules', () => {
    expect(scheduleText({ interval_min: 120 })).toBe('every 2 h');
    expect(scheduleText({ interval_min: 45 })).toBe('every 45 min');
    expect(scheduleText({ daily_at: '07:30' })).toBe('daily at 07:30 IST');
    expect(scheduleText({})).toBe('—');
  });
});

describe('layoutGraph', () => {
  const g: Graph = {
    nodes: [
      { id: 'orchestrator', type: 'orchestrator', label: 'Orchestrator', calls: 0 },
      { id: 'grid_monitoring', type: 'agent', label: 'Grid Monitoring', calls: 2 },
      { id: 'power_loss', type: 'agent', label: 'Power Loss', calls: 1 },
      { id: 'tool:alerts.list', type: 'tool', label: 'alerts.list', calls: 3, kind: 'read' },
    ],
    edges: [
      { from: 'orchestrator', to: 'grid_monitoring', calls: 2 },
      { from: 'grid_monitoring', to: 'tool:alerts.list', calls: 3 },
      { from: 'ghost', to: 'tool:alerts.list', calls: 1 },
    ],
  };
  it('places orchestrator, agents and tools in three ordered columns and drops dangling edges', () => {
    const p = layoutGraph(g);
    const x = (id: string) => p.nodes.find((n) => n.id === id)!.x;
    expect(x('orchestrator')).toBeLessThan(x('grid_monitoring'));
    expect(x('grid_monitoring')).toBeLessThan(x('tool:alerts.list'));
    expect(p.edges).toHaveLength(2);
    expect(p.width).toBeGreaterThan(0);
    expect(p.height).toBeGreaterThan(0);
    const ys = p.nodes.filter((n) => n.type === 'agent').map((n) => n.y);
    expect(new Set(ys).size).toBe(2); // agents do not overlap
  });
});

describe('alternativeDetail', () => {
  it('prefers a description and never dumps raw JSON', () => {
    expect(alternativeDetail({ type: 'capacity_upgrade', description: 'replace DT by 1000 kVA' })).toBe('replace DT by 1000 kVA');
    const t = alternativeDetail({ switch: 'SW-TIE-001', feasible: true, min_vm_pu: 0.9511, restored_pct: 100 });
    expect(t).toBe('restores 100 % of the affected load, predicted min voltage 0.951 pu');
    expect(t).not.toContain('{');
  });
  it('falls back to a dash for an empty option', () => {
    expect(alternativeDetail({ type: 'x' })).toBe('—');
  });
});
