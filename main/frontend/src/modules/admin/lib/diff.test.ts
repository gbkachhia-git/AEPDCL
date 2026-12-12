import { describe, expect, it } from 'vitest';
import { deepEqual, diffJson, formatDiffValue, summarizeDiff } from './diff';

describe('diffJson', () => {
  it('returns nothing for identical documents and for two empty sides', () => {
    expect(diffJson({ a: 1, b: { c: [1, 2] } }, { b: { c: [2, 1] }, a: 1 })).toEqual([]);
    expect(diffJson(null, undefined)).toEqual([]);
  });

  it('reports changed scalar values with dotted paths', () => {
    const d = diffJson({ threshold: { loading: { normal_max: 80 } } }, { threshold: { loading: { normal_max: 75 } } });
    expect(d).toEqual([{ path: 'threshold.loading.normal_max', kind: 'changed', before: 80, after: 75 }]);
  });

  it('distinguishes added, removed and null-valued keys', () => {
    const d = diffJson({ keep: 1, gone: 2, nul: null }, { keep: 1, fresh: 3, nul: 5 });
    expect(d).toEqual([
      { path: 'fresh', kind: 'added', after: 3 },
      { path: 'gone', kind: 'removed', before: 2 },
      { path: 'nul', kind: 'changed', before: null, after: 5 },
    ]);
  });

  it('treats arrays of primitives as sets (order ignored, items listed individually)', () => {
    const d = diffJson({ permissions: ['a:read', 'b:write', 'c:x'] }, { permissions: ['c:x', 'a:read', 'd:new'] });
    expect(d).toEqual([
      { path: 'permissions', kind: 'added', after: 'd:new', item: true },
      { path: 'permissions', kind: 'removed', before: 'b:write', item: true },
    ]);
  });

  it('compares arrays of objects index by index', () => {
    const d = diffJson({ items: [{ n: 1 }, { n: 2 }] }, { items: [{ n: 1 }, { n: 3 }, { n: 4 }] });
    expect(d).toEqual([
      { path: 'items[1].n', kind: 'changed', before: 2, after: 3 },
      { path: 'items[2].n', kind: 'added', after: 4 },
    ]);
  });

  it('flattens a create (before = null) into added leaves and a delete into removed leaves', () => {
    expect(diffJson(null, { username: 'x', roles: ['viewer'] })).toEqual([
      { path: 'username', kind: 'added', after: 'x' },
      { path: 'roles', kind: 'added', after: 'viewer', item: true },
    ]);
    expect(diffJson({ username: 'x' }, null)).toEqual([{ path: 'username', kind: 'removed', before: 'x' }]);
  });

  it('handles a type change as a single change and empty containers as values', () => {
    expect(diffJson({ v: { a: 1 } }, { v: 'text' })).toEqual([{ path: 'v', kind: 'changed', before: { a: 1 }, after: 'text' }]);
    expect(diffJson(null, { empty: {}, list: [] })).toEqual([
      { path: 'empty', kind: 'added', after: {} },
      { path: 'list', kind: 'added', after: [] },
    ]);
  });

  it('diffs two primitive roots', () => {
    expect(diffJson(1, 2)).toEqual([{ path: '(value)', kind: 'changed', before: 1, after: 2 }]);
  });

  it('summarizes entries', () => {
    const s = summarizeDiff(diffJson({ a: 1, b: 2, c: 3 }, { a: 9, d: 4 }));
    expect(s).toEqual({ added: 1, removed: 2, changed: 1, total: 4 });
  });
});

describe('deepEqual / formatDiffValue', () => {
  it('compares structurally', () => {
    expect(deepEqual({ a: [1, { b: 2 }] }, { a: [1, { b: 2 }] })).toBe(true);
    expect(deepEqual({ a: 1 }, { a: 1, b: undefined })).toBe(false);
    expect(deepEqual([1, 2], [2, 1])).toBe(false);
    expect(deepEqual(null, {})).toBe(false);
  });

  it('formats and truncates', () => {
    expect(formatDiffValue('x')).toBe('"x"');
    expect(formatDiffValue(undefined)).toBe('—');
    expect(formatDiffValue({ a: 1 })).toBe('{"a":1}');
    expect(formatDiffValue('y'.repeat(200), 20)).toHaveLength(20);
  });
});
