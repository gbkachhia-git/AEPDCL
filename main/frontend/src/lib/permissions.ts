/** Permission helpers (docs/05 §2). `required` as an array means "any of". A `*` grant is treated as superuser. */

export type Permission = string;

export function hasAnyPermission(granted: readonly string[] | undefined | null, required?: string | readonly string[]): boolean {
  if (required === undefined || (Array.isArray(required) && required.length === 0)) return true;
  if (!granted || granted.length === 0) return false;
  if (granted.includes('*')) return true;
  const need = typeof required === 'string' ? [required] : (required as readonly string[]);
  return need.some((p) => granted.includes(p));
}

export function hasAllPermissions(granted: readonly string[] | undefined | null, required: readonly string[]): boolean {
  if (required.length === 0) return true;
  if (!granted) return false;
  if (granted.includes('*')) return true;
  return required.every((p) => granted.includes(p));
}
