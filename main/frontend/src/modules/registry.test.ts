import { describe, expect, it } from 'vitest';
import { hasAllPermissions, hasAnyPermission } from '@/lib/permissions';
import { accessibleModules, buildNavGroups, defaultLanding, findModuleForPath, getModules, registerModule, sortModules, type ModuleDef } from './registry';

const page = () => Promise.resolve({ default: () => null });
const mod = (o: Partial<ModuleDef> & Pick<ModuleDef, 'id' | 'path' | 'title'>): ModuleDef => ({ component: page, ...o });

const MODS: ModuleDef[] = [
  mod({ id: 'dash', path: '/', title: 'Dashboard', group: 'Overview', permission: 'dashboard:read' }),
  mod({ id: 'gis', path: '/gis', title: 'GIS Map', group: 'Network', permission: 'gis:read', order: 10 }),
  mod({ id: 'assets', path: '/assets', title: 'Assets', group: 'Network', permission: 'assets:read', order: 5 }),
  mod({ id: 'asset-detail', path: '/assets/:assetId', title: 'Asset', group: 'Network', permission: 'assets:read', nav: false }),
  mod({ id: 'lf', path: '/loadflow', title: 'Load Flow', group: 'Analysis', permission: ['loadflow:read', 'loadflow:run'] }),
  mod({ id: 'users', path: '/admin/users', title: 'Users', group: 'Administration', permission: 'admin:users' }),
  mod({ id: 'sys', path: '/system', title: 'System Status', group: 'System' }),
  mod({ id: 'custom', path: '/custom', title: 'Custom Group Thing', group: 'Zeta' }),
];

describe('permission helpers', () => {
  it('any-of semantics, undefined requirement = allowed, wildcard', () => {
    expect(hasAnyPermission([], undefined)).toBe(true);
    expect(hasAnyPermission(undefined, 'a:b')).toBe(false);
    expect(hasAnyPermission(['a:b'], 'a:b')).toBe(true);
    expect(hasAnyPermission(['x:y'], ['a:b', 'x:y'])).toBe(true);
    expect(hasAnyPermission(['x:y'], ['a:b', 'c:d'])).toBe(false);
    expect(hasAnyPermission(['*'], 'anything:at-all')).toBe(true);
    expect(hasAnyPermission(['a:b'], [])).toBe(true);
  });
  it('all-of', () => {
    expect(hasAllPermissions(['a', 'b'], ['a', 'b'])).toBe(true);
    expect(hasAllPermissions(['a'], ['a', 'b'])).toBe(false);
  });
});

describe('registry permission filtering', () => {
  it('a viewer without admin/assets permissions only sees permitted modules', () => {
    const ids = accessibleModules(MODS, ['dashboard:read', 'gis:read']).map((m) => m.id);
    expect(ids).toEqual(['dash', 'gis', 'sys', 'custom']);
  });

  it('array permission means any-of', () => {
    expect(accessibleModules(MODS, ['loadflow:run']).some((m) => m.id === 'lf')).toBe(true);
    expect(accessibleModules(MODS, ['loadflow:read']).some((m) => m.id === 'lf')).toBe(true);
    expect(accessibleModules(MODS, ['gis:read']).some((m) => m.id === 'lf')).toBe(false);
  });

  it('no permissions at all: only modules without a requirement', () => {
    expect(accessibleModules(MODS, []).map((m) => m.id)).toEqual(['sys', 'custom']);
    expect(accessibleModules(MODS, undefined).map((m) => m.id)).toEqual(['sys', 'custom']);
  });

  it('superuser wildcard sees everything', () => {
    expect(accessibleModules(MODS, ['*'])).toHaveLength(MODS.length);
  });
});

describe('navigation structure', () => {
  const perms = ['dashboard:read', 'gis:read', 'assets:read', 'admin:users'];

  it('groups follow the standard order, unknown groups last; detail routes (nav:false) are hidden', () => {
    const groups = buildNavGroups(MODS, perms);
    expect(groups.map((g) => g.group)).toEqual(['Overview', 'Network', 'Administration', 'System', 'Zeta']);
    const network = groups.find((g) => g.group === 'Network')!;
    expect(network.items.map((m) => m.id)).toEqual(['assets', 'gis']); // order 5 before order 10
    expect(groups.flatMap((g) => g.items).some((m) => m.id === 'asset-detail')).toBe(false);
  });

  it('sortModules is stable by group, order, then title', () => {
    const sorted = sortModules([mod({ id: 'b', path: '/b', title: 'B', group: 'Network' }), mod({ id: 'a', path: '/a', title: 'A', group: 'Network' })]);
    expect(sorted.map((m) => m.id)).toEqual(['a', 'b']);
  });

  it('empty groups never appear', () => {
    expect(buildNavGroups(MODS, ['gis:read']).map((g) => g.group)).toEqual(['Network', 'System', 'Zeta']);
  });
});

describe('path matching and landing', () => {
  it('matches parameterised routes', () => {
    expect(findModuleForPath('/assets/DT-0042', MODS)?.id).toBe('asset-detail');
    expect(findModuleForPath('/assets', MODS)?.id).toBe('assets');
    expect(findModuleForPath('/nope', MODS)).toBeUndefined();
  });

  it('landing page: "/" when permitted, else the first accessible nav module', () => {
    expect(defaultLanding(MODS, ['dashboard:read'])).toBe('/');
    expect(defaultLanding(MODS, ['gis:read'])).toBe('/gis');
    expect(defaultLanding([], [])).toBeNull();
  });
});

describe('auto-discovery', () => {
  it('finds the built-in System Status module without any shell edit', () => {
    expect(getModules().some((m) => m.id === 'system-status' && m.path === '/system')).toBe(true);
  });

  it('registerModule adds programmatically and replaces by id', () => {
    registerModule(mod({ id: 'test-prog', path: '/test-prog', title: 'First' }));
    registerModule(mod({ id: 'test-prog', path: '/test-prog', title: 'Second' }));
    expect(getModules().filter((m) => m.id === 'test-prog').map((m) => m.title)).toEqual(['Second']);
  });

  it('ignores invalid definitions instead of crashing the shell', () => {
    const before = getModules().length;
    registerModule({ id: '', path: '/x', title: 'x', component: page });
    expect(getModules().length).toBe(before);
  });
});
