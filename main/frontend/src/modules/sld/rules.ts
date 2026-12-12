/**
 * Client-side grid rules for INSTANT feedback while dragging a connection. This is a faithful port of the engine's
 * `check_connection` (engines/sld/rules.py) driven by the matrix/ports served by `GET /sld/rules`; the server stays
 * authoritative (it is called again before the edge is accepted and on every save/validate).
 */
import { SWITCHING, type ConnCheck, type Reason, type Rules, type SldEdge, type SldNode } from './types';

export interface Conn {
  source: string;
  target: string;
  sourceHandle?: string | null;
  targetHandle?: string | null;
}

interface GraphLike {
  nodes: Pick<SldNode, 'id' | 'type' | 'data'>[];
  edges: Pick<SldEdge, 'id' | 'source' | 'target' | 'sourceHandle' | 'targetHandle' | 'data'>[];
}

export function voltageCompatible(a: number | null | undefined, b: number | null | undefined, tol: number): boolean | null {
  if (a == null || b == null) return null;
  if (a < 1 && b < 1) return true; // LT nominal values (0.400/0.415/0.433 kV) are one class
  return Math.abs(a - b) / Math.max(Math.abs(a), Math.abs(b), 1e-9) <= tol;
}

const label = (n: Pick<SldNode, 'id' | 'data'>) => n.data.asset_id || n.data.label || n.id;

function nodeVoltage(rules: Rules, n: Pick<SldNode, 'type' | 'data'>, handle: string): number | null {
  const spec = rules.ports[n.type]?.[handle];
  if (!spec) return null;
  const v = n.data[spec.v];
  return typeof v === 'number' ? v : null;
}

/** Connections per (node, handle); meters are measurement taps and don't use port capacity. */
export function portUse(g: GraphLike): Map<string, number> {
  const nm = new Map(g.nodes.map((n) => [n.id, n]));
  const use = new Map<string, number>();
  for (const e of g.edges) {
    const s = nm.get(e.source);
    const t = nm.get(e.target);
    if (!s || !t || s.type === 'meter' || t.type === 'meter') continue;
    for (const [n, h] of [[s, e.sourceHandle], [t, e.targetHandle]] as const) {
      if (h) use.set(`${n.id}\u0000${h}`, (use.get(`${n.id}\u0000${h}`) ?? 0) + 1);
    }
  }
  return use;
}

/** Shortest path (node ids) between a and b through CLOSED devices/links, or null. */
export function closedPath(g: GraphLike, a: string, b: string): string[] | null {
  const nm = new Map(g.nodes.map((n) => [n.id, n]));
  const adj = new Map<string, string[]>();
  for (const e of g.edges) {
    const s = nm.get(e.source);
    const t = nm.get(e.target);
    if (!s || !t) continue;
    if ((SWITCHING.includes(s.type) && s.data.state === 'open') || (SWITCHING.includes(t.type) && t.data.state === 'open')) continue;
    if (e.data?.normally_open && e.data?.connection_type === 'tie' && !SWITCHING.includes(s.type) && !SWITCHING.includes(t.type)) continue;
    (adj.get(s.id) ?? adj.set(s.id, []).get(s.id)!).push(t.id);
    (adj.get(t.id) ?? adj.set(t.id, []).get(t.id)!).push(s.id);
  }
  if (!nm.has(a) || !nm.has(b)) return null;
  const prev = new Map<string, string | null>([[a, null]]);
  const q = [a];
  while (q.length) {
    const cur = q.shift()!;
    if (cur === b) {
      const path: string[] = [];
      for (let x: string | null = b; x != null; x = prev.get(x) ?? null) path.unshift(x);
      return path;
    }
    for (const nb of adj.get(cur) ?? []) {
      if (!prev.has(nb)) {
        prev.set(nb, cur);
        q.push(nb);
      }
    }
  }
  return null;
}

export function checkConnectionLocal(rules: Rules, g: GraphLike, c: Conn, normallyOpen = false): ConnCheck {
  const nm = new Map(g.nodes.map((n) => [n.id, n]));
  const s = nm.get(c.source);
  const t = nm.get(c.target);
  const reasons: Reason[] = [];
  const fail = (rule: string, message: string, severity: Reason['severity'] = 'error') => reasons.push({ severity, rule, message });
  if (!s || !t) return { ok: false, severity: 'error', reasons: [{ severity: 'error', rule: 'UNKNOWN_NODE', message: 'unknown node' }] };
  if (s.id === t.id) return { ok: false, severity: 'error', reasons: [{ severity: 'error', rule: 'SELF_LOOP', message: 'a node cannot be connected to itself' }] };
  const sh = c.sourceHandle ?? '';
  const th = c.targetHandle ?? '';
  if (!rules.ports[s.type]?.[sh]) fail('UNKNOWN_HANDLE', `${s.type} has no handle '${sh}' (valid: ${Object.keys(rules.ports[s.type] ?? {}).join(', ')})`);
  if (!rules.ports[t.type]?.[th]) fail('UNKNOWN_HANDLE', `${t.type} has no handle '${th}' (valid: ${Object.keys(rules.ports[t.type] ?? {}).join(', ')})`);
  if (!(rules.matrix[s.type] ?? []).includes(t.type)) fail('CONN_NOT_ALLOWED', `${s.type.replace(/_/g, ' ')} cannot be connected to ${t.type.replace(/_/g, ' ')}`);
  if (!reasons.length) {
    const va = nodeVoltage(rules, s, sh);
    const vb = nodeVoltage(rules, t, th);
    const comp = voltageCompatible(va, vb, rules.voltage_tolerance);
    if (comp === false) fail('VOLTAGE_MISMATCH', `voltage mismatch: ${label(s)}.${sh} is ${va} kV but ${label(t)}.${th} is ${vb} kV (insert a transformer)`);
    else if (comp === null) fail('VOLTAGE_UNSPECIFIED', `voltage of ${label(s)}.${sh} or ${label(t)}.${th} is not specified - compatibility not checked`, 'info');
  }
  if (s.type !== 'meter' && t.type !== 'meter') {
    const use = portUse(g);
    for (const [n, h] of [[s, sh], [t, th]] as const) {
      const max = rules.ports[n.type]?.[h]?.max;
      if (max != null && (use.get(`${n.id}\u0000${h}`) ?? 0) >= max) fail('PORT_OVERLOAD', `${label(n)}.${h} already has ${max} connection(s) (max ${max})`);
    }
  }
  if (g.edges.some((e) => (e.source === s.id && e.target === t.id) || (e.source === t.id && e.target === s.id))) fail('DUP_EDGE', 'these two nodes are already connected', 'warning');
  if (!normallyOpen) {
    const path = closedPath(g, s.id, t.id);
    if (path && (path.some((p) => nm.get(p)?.type === 'feeder') || s.type === 'feeder' || t.type === 'feeder')) {
      fail('FEEDER_LOOP', `this connection would close a loop in a radially operated feeder (already connected via ${path.slice(0, 6).map((p) => label(nm.get(p)!)).join(' - ')}${path.length > 6 ? ' ...' : ''})`);
    }
  }
  const severity = reasons.some((r) => r.severity === 'error') ? 'error' : reasons.some((r) => r.severity === 'warning') ? 'warning' : reasons.length ? 'info' : 'ok';
  return { ok: severity !== 'error', severity, reasons };
}
