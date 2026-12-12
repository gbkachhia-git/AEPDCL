/** Permission catalogue helpers for the roles matrix (docs/05 §2). Pure functions — unit-tested. */

export interface PermissionDef {
  name: string;
  description?: string | null;
}

export interface PermissionGroup {
  domain: string;
  label: string;
  permissions: PermissionDef[];
}

/** Display order of permission domains; unknown domains (added by future modules) follow alphabetically. */
export const DOMAIN_ORDER = [
  'dashboard', 'gis', 'assets', 'sld', 'loadflow', 'whatif', 'telemetry', 'alerts', 'outages', 'integration',
  'ai', 'ops', 'reports', 'knowledge', 'admin', 'audit',
] as const;

export const DOMAIN_LABELS: Record<string, string> = {
  dashboard: 'Dashboard',
  gis: 'GIS map',
  assets: 'Assets & hierarchy',
  sld: 'Single-line diagrams',
  loadflow: 'Load flow',
  whatif: 'What-if studies',
  telemetry: 'Telemetry / RMS',
  alerts: 'Alerts',
  outages: 'Outages',
  integration: 'Integration hub',
  ai: 'AI & agents',
  ops: 'Switching operations',
  reports: 'Reports',
  knowledge: 'Knowledge base',
  admin: 'Administration',
  audit: 'Audit',
};

/** Permissions that deserve an explicit warning when granted (privileged, operational or data-exposing). */
export const SENSITIVE_PERMISSIONS: readonly string[] = [
  'admin:users', 'admin:roles', 'admin:config', 'audit:read', 'ops:switch', 'ai:approve',
  'assets:delete', 'integration:manage', 'integration:publish', 'sld:approve',
];

export const isSensitive = (name: string): boolean => SENSITIVE_PERMISSIONS.includes(name);

export const permissionDomain = (name: string): string => (name.includes(':') ? name.slice(0, name.indexOf(':')) : name);
export const permissionAction = (name: string): string => (name.includes(':') ? name.slice(name.indexOf(':') + 1) : '');

const titleCase = (s: string) => s.replace(/[_-]+/g, ' ').replace(/\b\w/g, (c) => c.toUpperCase());
export const domainLabel = (domain: string): string => DOMAIN_LABELS[domain] ?? titleCase(domain);
export const roleLabel = (name: string): string => titleCase(name);

/** `read` first, then alphabetical — keeps "view" permissions on top of each domain block. */
function byAction(a: PermissionDef, b: PermissionDef): number {
  const ra = permissionAction(a.name).startsWith('read') ? 0 : 1;
  const rb = permissionAction(b.name).startsWith('read') ? 0 : 1;
  return ra !== rb ? ra - rb : a.name.localeCompare(b.name);
}

/** Group a flat permission list by domain (prefix before the first colon) in the standard display order. */
export function groupPermissions(perms: readonly PermissionDef[]): PermissionGroup[] {
  const map = new Map<string, PermissionDef[]>();
  for (const p of perms) {
    const d = permissionDomain(p.name);
    if (!map.has(d)) map.set(d, []);
    map.get(d)!.push(p);
  }
  const rank = (d: string) => {
    const i = (DOMAIN_ORDER as readonly string[]).indexOf(d);
    return i === -1 ? DOMAIN_ORDER.length : i;
  };
  return [...map.entries()]
    .sort(([a], [b]) => rank(a) - rank(b) || a.localeCompare(b))
    .map(([domain, list]) => ({ domain, label: domainLabel(domain), permissions: [...list].sort(byAction) }));
}

export interface PermissionChange {
  added: string[];
  removed: string[];
}

/** What a draft permission set adds / removes relative to the saved one (both sorted). */
export function diffPermissionSets(before: Iterable<string>, after: Iterable<string>): PermissionChange {
  const a = new Set(before);
  const b = new Set(after);
  return {
    added: [...b].filter((p) => !a.has(p)).sort(),
    removed: [...a].filter((p) => !b.has(p)).sort(),
  };
}

export const hasChanges = (c: PermissionChange): boolean => c.added.length + c.removed.length > 0;

/** Toggle every permission of one domain on/off in a draft set (returns a new Set). */
export function setDomain(draft: ReadonlySet<string>, group: PermissionGroup, on: boolean): Set<string> {
  const next = new Set(draft);
  for (const p of group.permissions) {
    if (on) next.add(p.name);
    else next.delete(p.name);
  }
  return next;
}

export type DomainState = 'none' | 'some' | 'all';
export function domainState(draft: ReadonlySet<string>, group: PermissionGroup): DomainState {
  const n = group.permissions.filter((p) => draft.has(p.name)).length;
  return n === 0 ? 'none' : n === group.permissions.length ? 'all' : 'some';
}

export const ROLE_NAME_RE = /^[a-z][a-z0-9_]{2,47}$/;

/** Client-side mirror of the server rule for a new custom role name. Returns a message, or null when valid. */
export function validateRoleName(name: string, existing: readonly string[]): string | null {
  if (!name) return 'A role name is required.';
  if (!ROLE_NAME_RE.test(name)) return 'Use 3–48 characters: lowercase letters, digits and underscores, starting with a letter.';
  if (existing.includes(name)) return `A role named "${name}" already exists.`;
  return null;
}

/** Suggest a machine name from a human title ("Shift Supervisor" -> "shift_supervisor"). */
export const slugifyRoleName = (title: string): string =>
  title.trim().toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_+|_+$/g, '').replace(/^[^a-z]+/, '').slice(0, 48);
