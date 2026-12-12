/**
 * Module registry. Slices register WITHOUT editing the shell:
 *   1. create `src/modules/<name>/module.ts` (or .tsx)
 *   2. `export default { id, path, title, icon, permission, group, component: () => import('./Page') } satisfies ModuleDef;`
 * `import.meta.glob` below picks every such file up at build time. `registerModule()` is also available for
 * programmatic registration (tests).
 */
import { matchPath } from 'react-router-dom';
import { hasAnyPermission } from '@/lib/permissions';
import type { ModuleDef } from './types';

export type { ModuleDef } from './types';

/** Standard nav group order; groups not listed here are appended alphabetically. */
export const GROUP_ORDER = ['Overview', 'Network', 'Analysis', 'Operations', 'Integration', 'AI', 'Reports', 'Administration', 'System'];

const store = new Map<string, ModuleDef>();

export function registerModule(def: ModuleDef | readonly ModuleDef[]): void {
  const defs = Array.isArray(def) ? (def as readonly ModuleDef[]) : [def as ModuleDef];
  for (const d of defs) {
    if (d.devOnly && !import.meta.env.DEV) continue;
    if (!d.id || !d.path || !d.component) {
      console.error('[registry] invalid module definition ignored', d);
      continue;
    }
    store.set(d.id, d);
  }
}

// ---- auto-discovery -------------------------------------------------------------------------------------------
const discovered = import.meta.glob('./*/module.{ts,tsx}', { eager: true }) as Record<
  string,
  { default?: ModuleDef | ModuleDef[] }
>;
for (const mod of Object.values(discovered)) {
  if (mod.default) registerModule(mod.default);
}

// ---- pure helpers (unit-tested; take the module list explicitly) ---------------------------------------------------
export function sortModules(mods: readonly ModuleDef[]): ModuleDef[] {
  return [...mods].sort((a, b) => {
    const ga = groupIndex(a.group);
    const gb = groupIndex(b.group);
    if (ga !== gb) return ga - gb;
    if ((a.group ?? '') !== (b.group ?? '')) return (a.group ?? '').localeCompare(b.group ?? '');
    const oa = a.order ?? 100;
    const ob = b.order ?? 100;
    return oa !== ob ? oa - ob : a.title.localeCompare(b.title);
  });
}

function groupIndex(group?: string): number {
  const i = GROUP_ORDER.indexOf(group ?? 'Overview');
  return i === -1 ? GROUP_ORDER.length : i;
}

/** Modules the user may open (permission filter). */
export function accessibleModules(mods: readonly ModuleDef[], permissions: readonly string[] | undefined | null): ModuleDef[] {
  return mods.filter((m) => hasAnyPermission(permissions, m.permission));
}

export interface NavGroup {
  group: string;
  items: ModuleDef[];
}

/** Left-nav structure: visible (nav !== false) + permitted modules grouped and ordered. */
export function buildNavGroups(mods: readonly ModuleDef[], permissions: readonly string[] | undefined | null): NavGroup[] {
  const visible = sortModules(accessibleModules(mods, permissions).filter((m) => m.nav !== false));
  const groups: NavGroup[] = [];
  for (const m of visible) {
    const g = m.group ?? 'Overview';
    let entry = groups.find((x) => x.group === g);
    if (!entry) groups.push((entry = { group: g, items: [] }));
    entry.items.push(m);
  }
  return groups;
}

/** The module whose path pattern matches a concrete pathname (exact match). */
export function findModuleForPath(pathname: string, mods: readonly ModuleDef[]): ModuleDef | undefined {
  return mods.find((m) => matchPath({ path: m.path, end: true }, pathname) !== null);
}

/** Where "/" should land when no module owns it: the first permitted nav module. */
export function defaultLanding(mods: readonly ModuleDef[], permissions: readonly string[] | undefined | null): string | null {
  const home = accessibleModules(mods, permissions).find((m) => m.path === '/');
  if (home) return '/';
  const first = buildNavGroups(mods, permissions)[0]?.items[0];
  return first ? first.path : null;
}

// ---- live registry accessors -------------------------------------------------------------------------------------
export const getModules = (): ModuleDef[] => sortModules([...store.values()]);
export const isRegistered = (path: string): boolean => [...store.values()].some((m) => m.path === path);
