import { describe, expect, it } from 'vitest';
import {
  diffPermissionSets, domainState, groupPermissions, hasChanges, isSensitive, permissionAction, permissionDomain,
  roleLabel, setDomain, slugifyRoleName, validateRoleName,
} from './permissions';

const P = (...names: string[]) => names.map((name) => ({ name }));

describe('groupPermissions', () => {
  const groups = groupPermissions(P('audit:read', 'alerts:ack', 'ai:agents:read', 'dashboard:read', 'alerts:read', 'zzz:new', 'admin:users', 'alerts:assign', 'aaa:first'));

  it('orders domains by the standard order, unknown domains alphabetically at the end', () => {
    expect(groups.map((g) => g.domain)).toEqual(['dashboard', 'alerts', 'ai', 'admin', 'audit', 'aaa', 'zzz']);
  });

  it('puts read permissions first inside a domain, then alphabetical', () => {
    expect(groups.find((g) => g.domain === 'alerts')!.permissions.map((p) => p.name)).toEqual(['alerts:read', 'alerts:ack', 'alerts:assign']);
  });

  it('labels domains (known to friendly, unknown to title-cased)', () => {
    expect(groups.find((g) => g.domain === 'ai')!.label).toBe('AI & agents');
    expect(groups.find((g) => g.domain === 'zzz')!.label).toBe('Zzz');
  });

  it('splits multi-colon names at the first colon', () => {
    expect(permissionDomain('ai:agents:read')).toBe('ai');
    expect(permissionAction('ai:agents:read')).toBe('agents:read');
    expect(permissionDomain('plain')).toBe('plain');
  });
});

describe('permission set helpers', () => {
  it('diffs saved vs draft sets (sorted)', () => {
    const c = diffPermissionSets(['a', 'b', 'c'], ['c', 'd', 'a', 'e']);
    expect(c).toEqual({ added: ['d', 'e'], removed: ['b'] });
    expect(hasChanges(c)).toBe(true);
    expect(hasChanges(diffPermissionSets(['a'], ['a']))).toBe(false);
  });

  it('toggles a whole domain and reports its tri-state', () => {
    const [g] = groupPermissions(P('alerts:read', 'alerts:ack', 'alerts:assign'));
    expect(domainState(new Set(), g!)).toBe('none');
    const all = setDomain(new Set(), g!, true);
    expect(domainState(all, g!)).toBe('all');
    all.delete('alerts:ack');
    expect(domainState(all, g!)).toBe('some');
    expect(domainState(setDomain(all, g!, false), g!)).toBe('none');
  });

  it('flags sensitive permissions', () => {
    expect(isSensitive('admin:roles')).toBe(true);
    expect(isSensitive('ops:switch')).toBe(true);
    expect(isSensitive('dashboard:read')).toBe(false);
  });
});

describe('role names', () => {
  it('validates like the server pattern and rejects duplicates', () => {
    expect(validateRoleName('', [])).toMatch(/required/);
    expect(validateRoleName('Shift', [])).toMatch(/lowercase/);
    expect(validateRoleName('ab', [])).toMatch(/3–48/);
    expect(validateRoleName('1abc', [])).toMatch(/starting with a letter/);
    expect(validateRoleName('operator_x', ['operator_x'])).toMatch(/already exists/);
    expect(validateRoleName('shift_supervisor', ['operator_x'])).toBeNull();
  });

  it('slugifies a title and humanises names', () => {
    expect(slugifyRoleName('  Shift Supervisor (Night) ')).toBe('shift_supervisor_night');
    expect(slugifyRoleName('123 Role')).toBe('role');
    expect(roleLabel('control_room_operator')).toBe('Control Room Operator');
  });
});
