/** Audit-log helpers: filter state <-> query params, time window, labels. Pure and unit-tested. */
import { RANGE_MS, type TimeRangeValue } from '@/stores/timeRange';
import type { StatusLevel } from '@/lib/status';

export interface AuditFilterState {
  q: string;
  actor: string;
  action: string;
  entityType: string;
  entityId: string;
  outcome: string;
}

export const EMPTY_AUDIT_FILTERS: AuditFilterState = { q: '', actor: '', action: '', entityType: '', entityId: '', outcome: '' };

/** URL search-param names (deep links like /admin/audit?entity_type=user&entity_id=7). */
const URL_KEYS: Record<keyof AuditFilterState, string> = {
  q: 'q', actor: 'actor', action: 'action', entityType: 'entity_type', entityId: 'entity_id', outcome: 'outcome',
};

export function filtersFromParams(sp: URLSearchParams): AuditFilterState {
  const f = { ...EMPTY_AUDIT_FILTERS };
  for (const [k, name] of Object.entries(URL_KEYS) as [keyof AuditFilterState, string][]) f[k] = sp.get(name) ?? '';
  return f;
}

export function filtersToParams(f: AuditFilterState): Record<string, string> {
  const out: Record<string, string> = {};
  for (const [k, name] of Object.entries(URL_KEYS) as [keyof AuditFilterState, string][]) if (f[k].trim()) out[name] = f[k].trim();
  return out;
}

export const countActiveFilters = (f: AuditFilterState): number => Object.values(f).filter((v) => v.trim() !== '').length;

/**
 * API query params for the audit list. Relative ranges send only `from` (rounded down to the minute so the query key is
 * stable and the window stays open-ended, i.e. newly written events appear); custom ranges send both bounds.
 */
export function windowParams(range: TimeRangeValue, now: number): { from?: string; to?: string } {
  if (range.range === 'custom') {
    if (range.from && range.to) return { from: range.from, to: range.to };
    return { from: new Date(Math.floor((now - RANGE_MS['24h']) / 60_000) * 60_000).toISOString() };
  }
  return { from: new Date(Math.floor((now - RANGE_MS[range.range]) / 60_000) * 60_000).toISOString() };
}

export function auditQueryParams(f: AuditFilterState, window: { from?: string; to?: string } | null): Record<string, string> {
  const out: Record<string, string> = {};
  if (f.q.trim()) out.q = f.q.trim();
  if (f.actor.trim()) out.actor = f.actor.trim();
  if (f.action.trim()) out.action = f.action.trim();
  if (f.entityType.trim()) out.entity_type = f.entityType.trim();
  if (f.entityId.trim()) out.entity_id = f.entityId.trim();
  if (f.outcome.trim()) out.outcome = f.outcome.trim();
  if (window?.from) out.from = window.from;
  if (window?.to) out.to = window.to;
  return out;
}

export function outcomeLevel(outcome: string | null | undefined): StatusLevel {
  switch (outcome) {
    case 'success':
      return 'normal';
    case 'failure':
      return 'critical';
    case 'denied':
      return 'high';
    default:
      return 'nocomms';
  }
}

const VERBS: Record<string, string> = {
  create: 'created', update: 'updated', delete: 'deleted', activate: 'reactivated', deactivate: 'deactivated',
  set_roles: 'roles changed', reset_password: 'password reset', unlock: 'unlocked', revoke_sessions: 'sessions revoked',
  login: 'login', logout: 'logout', refresh: 'token refresh', export: 'exported', denied: 'denied', change_password: 'password changed',
};

/** `user.set_roles` -> "User roles changed" (unknown actions fall back to a readable form of the raw string). */
export function describeAction(action: string): string {
  const [domain, ...rest] = action.split('.');
  const verbKey = rest.join('.');
  const subject = (domain ?? action).replace(/_/g, ' ');
  const verb = VERBS[verbKey] ?? verbKey.replace(/[._]/g, ' ');
  const text = verb ? `${subject} ${verb}` : subject;
  return text.charAt(0).toUpperCase() + text.slice(1);
}

export function entityLabel(type: string | null | undefined, id: string | null | undefined): string {
  if (!type && !id) return '—';
  return [type, id].filter(Boolean).join(' · ');
}
