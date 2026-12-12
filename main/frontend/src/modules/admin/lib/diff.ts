/**
 * Structural JSON diff used by the audit "before / after" viewer.
 *
 * Rules (kept deliberately simple so the output is explainable to an auditor):
 *  - objects are compared key by key, paths are dotted (`settings.threshold.loading.normal_max`);
 *  - arrays of primitives are compared as SETS (order is not a change; added/removed items are listed once each);
 *  - arrays containing objects are compared index by index (`items[2].name`);
 *  - a key that exists on one side only is `added` / `removed`; a value present on both sides that differs is `changed`;
 *  - `null` is a value, not "absent" (`null -> 5` is `changed`).
 */

export type DiffKind = 'added' | 'removed' | 'changed';

export interface DiffEntry {
  path: string;
  kind: DiffKind;
  before?: unknown;
  after?: unknown;
  /** true when the entry is one member of a primitive array compared as a set */
  item?: boolean;
}

const isObj = (v: unknown): v is Record<string, unknown> => typeof v === 'object' && v !== null && !Array.isArray(v);
const isPrim = (v: unknown): boolean => v === null || ['string', 'number', 'boolean', 'undefined'].includes(typeof v);
const isPrimArray = (v: unknown): v is unknown[] => Array.isArray(v) && v.every(isPrim);

const join = (base: string, key: string): string => (base ? `${base}.${key}` : key);

/** Every leaf under `value` reported as added (or removed) — used when one side has no counterpart. */
function leaves(value: unknown, path: string, kind: 'added' | 'removed', out: DiffEntry[]): void {
  const put = (p: string, v: unknown, item = false): void => {
    out.push(kind === 'added' ? { path: p, kind, after: v, ...(item ? { item } : {}) } : { path: p, kind, before: v, ...(item ? { item } : {}) });
  };
  if (isObj(value)) {
    const keys = Object.keys(value);
    if (keys.length === 0) return put(path, {});
    for (const k of keys) leaves(value[k], join(path, k), kind, out);
  } else if (isPrimArray(value)) {
    if (value.length === 0) return put(path, []);
    for (const v of value) put(path, v, true);
  } else if (Array.isArray(value)) {
    if (value.length === 0) return put(path, []);
    value.forEach((v, i) => leaves(v, `${path}[${i}]`, kind, out));
  } else {
    put(path, value);
  }
}

function walk(a: unknown, b: unknown, path: string, out: DiffEntry[]): void {
  if (isObj(a) && isObj(b)) {
    const keys = [...new Set([...Object.keys(a), ...Object.keys(b)])].sort();
    for (const k of keys) {
      const p = join(path, k);
      const inA = Object.prototype.hasOwnProperty.call(a, k);
      const inB = Object.prototype.hasOwnProperty.call(b, k);
      if (inA && !inB) leaves(a[k], p, 'removed', out);
      else if (!inA && inB) leaves(b[k], p, 'added', out);
      else walk(a[k], b[k], p, out);
    }
    return;
  }
  if (isPrimArray(a) && isPrimArray(b)) {
    const key = (v: unknown) => JSON.stringify(v ?? null);
    const sa = new Map(a.map((v) => [key(v), v]));
    const sb = new Map(b.map((v) => [key(v), v]));
    for (const [k, v] of sb) if (!sa.has(k)) out.push({ path, kind: 'added', after: v, item: true });
    for (const [k, v] of sa) if (!sb.has(k)) out.push({ path, kind: 'removed', before: v, item: true });
    return;
  }
  if (Array.isArray(a) && Array.isArray(b)) {
    const n = Math.max(a.length, b.length);
    for (let i = 0; i < n; i++) {
      const p = `${path}[${i}]`;
      if (i >= a.length) leaves(b[i], p, 'added', out);
      else if (i >= b.length) leaves(a[i], p, 'removed', out);
      else walk(a[i], b[i], p, out);
    }
    return;
  }
  // primitives, or a type change (object <-> array <-> primitive)
  if (!deepEqual(a, b)) out.push({ path: path || '(value)', kind: 'changed', before: a, after: b });
}

export function deepEqual(a: unknown, b: unknown): boolean {
  if (a === b) return true;
  if (typeof a !== typeof b || a === null || b === null) return false;
  if (Array.isArray(a) || Array.isArray(b)) {
    if (!Array.isArray(a) || !Array.isArray(b) || a.length !== b.length) return false;
    return a.every((v, i) => deepEqual(v, b[i]));
  }
  if (isObj(a) && isObj(b)) {
    const ka = Object.keys(a);
    if (ka.length !== Object.keys(b).length) return false;
    return ka.every((k) => Object.prototype.hasOwnProperty.call(b, k) && deepEqual(a[k], b[k]));
  }
  return false;
}

/** Diff two JSON values. `undefined`/`null` roots mean "there was nothing" (create / delete events). */
export function diffJson(before: unknown, after: unknown): DiffEntry[] {
  const out: DiffEntry[] = [];
  const noA = before === undefined || before === null;
  const noB = after === undefined || after === null;
  if (noA && noB) return out;
  if (noA) leaves(after, '', 'added', out);
  else if (noB) leaves(before, '', 'removed', out);
  else walk(before, after, '', out);
  return out.map((e) => (e.path === '' ? { ...e, path: '(value)' } : e));
}

export interface DiffSummary {
  added: number;
  removed: number;
  changed: number;
  total: number;
}

export function summarizeDiff(entries: readonly DiffEntry[]): DiffSummary {
  const s = { added: 0, removed: 0, changed: 0, total: entries.length };
  for (const e of entries) s[e.kind] += 1;
  return s;
}

/** Compact, single-line rendering of a value for diff tables (long strings/objects are truncated). */
export function formatDiffValue(v: unknown, max = 80): string {
  if (v === undefined) return '—';
  let s: string;
  if (typeof v === 'string') s = JSON.stringify(v);
  else {
    try {
      s = JSON.stringify(v) ?? String(v);
    } catch {
      s = String(v);
    }
  }
  return s.length > max ? `${s.slice(0, max - 1)}…` : s;
}
