/** User-administration helpers: field validation (mirrors the server), password generation, status derivation. */

export const USERNAME_RE = /^[a-z0-9][a-z0-9_.-]{2,63}$/;
const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]{2,}$/;

export function validateUsername(raw: string): string | null {
  const v = raw.trim().toLowerCase();
  if (!v) return 'A username is required.';
  if (!USERNAME_RE.test(v)) return 'Use 3–64 characters: lowercase letters, digits, dot, underscore or hyphen (start with a letter or digit).';
  return null;
}

export function validateEmail(raw: string): string | null {
  const v = raw.trim();
  if (!v) return null; // optional
  return EMAIL_RE.test(v) ? null : 'Enter a valid e-mail address.';
}

/** Same rules as `security.password_problems` on the server. Returns the list of unmet rules. */
export function passwordProblems(pw: string): string[] {
  const out: string[] = [];
  if (pw.length < 8) out.push('at least 8 characters');
  if (!/[A-Za-z]/.test(pw)) out.push('a letter');
  if (!/\d/.test(pw)) out.push('a digit');
  return out;
}

export function passwordHint(pw: string): string | null {
  const p = passwordProblems(pw);
  return p.length ? `Needs ${p.join(', ')}.` : null;
}

/** Cryptographically random password that always satisfies the policy (upper, lower, digit, symbol). */
export function generatePassword(length = 14, rnd: (n: number) => number = secureInt): string {
  const upper = 'ABCDEFGHJKLMNPQRSTUVWXYZ';
  const lower = 'abcdefghijkmnopqrstuvwxyz';
  const digits = '23456789';
  const symbols = '@#$%&*!?';
  const all = upper + lower + digits + symbols;
  const pick = (set: string) => set[rnd(set.length)]!;
  const chars = [pick(upper), pick(lower), pick(digits), pick(symbols)];
  while (chars.length < Math.max(length, 8)) chars.push(pick(all));
  for (let i = chars.length - 1; i > 0; i--) {
    const j = rnd(i + 1);
    [chars[i], chars[j]] = [chars[j]!, chars[i]!];
  }
  return chars.join('');
}

function secureInt(max: number): number {
  const c = typeof crypto !== 'undefined' ? crypto : undefined;
  if (c?.getRandomValues) {
    const buf = new Uint32Array(1);
    const limit = Math.floor(0x100000000 / max) * max; // rejection sampling: no modulo bias
    do c.getRandomValues(buf);
    while (buf[0]! >= limit);
    return buf[0]! % max;
  }
  return Math.floor(Math.random() * max);
}

export type UserStatus = 'active' | 'inactive' | 'locked';

/** Locked = an active account whose lockout window has not elapsed (login blocked, e.g. 5 failed attempts). */
export function userStatus(u: { is_active: boolean; locked_until?: string | null }, now: number = Date.now()): UserStatus {
  if (!u.is_active) return 'inactive';
  if (u.locked_until && new Date(u.locked_until).getTime() > now) return 'locked';
  return 'active';
}

/** Is this user a protected target for the acting admin (the server also enforces it)? */
export function deleteBlockReason(
  target: { id: number | string; roles: string[] },
  actor: { id: number | string; roles: string[] },
): string | null {
  if (String(target.id) === String(actor.id)) return 'You cannot delete your own account.';
  if (target.roles.includes('system_admin') && !actor.roles.includes('system_admin')) {
    return 'Only a system administrator can delete a system administrator.';
  }
  return null;
}

export function deactivateBlockReason(
  target: { id: number | string; roles: string[] },
  actor: { id: number | string; roles: string[] },
): string | null {
  if (String(target.id) === String(actor.id)) return 'You cannot deactivate your own account.';
  if (target.roles.includes('system_admin') && !actor.roles.includes('system_admin')) {
    return 'Only a system administrator can deactivate a system administrator.';
  }
  return null;
}
