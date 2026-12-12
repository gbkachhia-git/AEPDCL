import { describe, expect, it } from 'vitest';
import {
  EMPTY_AUDIT_FILTERS, auditQueryParams, countActiveFilters, describeAction, entityLabel, filtersFromParams, filtersToParams, outcomeLevel, windowParams,
} from './audit';

describe('filters <-> URL params', () => {
  it('reads deep-link params (entity_type / entity_id are snake_case in the URL)', () => {
    const f = filtersFromParams(new URLSearchParams('entity_type=user&entity_id=7&outcome=denied&actor=sysadmin'));
    expect(f).toEqual({ ...EMPTY_AUDIT_FILTERS, entityType: 'user', entityId: '7', outcome: 'denied', actor: 'sysadmin' });
  });

  it('round-trips and omits empty values', () => {
    const f = { ...EMPTY_AUDIT_FILTERS, action: 'user.*', q: '  abc ' };
    expect(filtersToParams(f)).toEqual({ action: 'user.*', q: 'abc' });
    expect(filtersFromParams(new URLSearchParams(filtersToParams(f)))).toEqual({ ...f, q: 'abc' });
    expect(filtersToParams(EMPTY_AUDIT_FILTERS)).toEqual({});
  });

  it('counts active filters', () => {
    expect(countActiveFilters(EMPTY_AUDIT_FILTERS)).toBe(0);
    expect(countActiveFilters({ ...EMPTY_AUDIT_FILTERS, actor: 'x', outcome: ' ' })).toBe(1);
  });
});

describe('time window', () => {
  const now = Date.parse('2026-11-12T10:07:42Z');
  it('relative ranges send only `from`, rounded down to the minute (stable query key, open-ended window)', () => {
    expect(windowParams({ range: '1h', from: null, to: null }, now)).toEqual({ from: '2026-11-12T09:07:00.000Z' });
    expect(windowParams({ range: '24h', from: null, to: null }, now)).toEqual({ from: '2026-11-11T10:07:00.000Z' });
    expect(windowParams({ range: '15m', from: null, to: null }, now + 5000)).toEqual({ from: '2026-11-12T09:52:00.000Z' });
  });

  it('custom ranges send both bounds as given; an incomplete custom range falls back to 24 h', () => {
    expect(windowParams({ range: 'custom', from: '2026-11-01T00:00:00.000Z', to: '2026-11-02T00:00:00.000Z' }, now)).toEqual({
      from: '2026-11-01T00:00:00.000Z', to: '2026-11-02T00:00:00.000Z',
    });
    expect(windowParams({ range: 'custom', from: null, to: null }, now)).toEqual({ from: '2026-11-11T10:07:00.000Z' });
  });
});

describe('auditQueryParams', () => {
  it('maps UI filters to the API names and merges the window', () => {
    const p = auditQueryParams({ q: 'x', actor: 'op', action: 'auth.*', entityType: 'user', entityId: '3', outcome: 'failure' }, { from: 'F', to: 'T' });
    expect(p).toEqual({ q: 'x', actor: 'op', action: 'auth.*', entity_type: 'user', entity_id: '3', outcome: 'failure', from: 'F', to: 'T' });
    expect(auditQueryParams(EMPTY_AUDIT_FILTERS, null)).toEqual({});
  });
});

describe('labels', () => {
  it('outcome levels', () => {
    expect(outcomeLevel('success')).toBe('normal');
    expect(outcomeLevel('failure')).toBe('critical');
    expect(outcomeLevel('denied')).toBe('high');
    expect(outcomeLevel('weird')).toBe('nocomms');
  });

  it('describes known and unknown actions', () => {
    expect(describeAction('user.set_roles')).toBe('User roles changed');
    expect(describeAction('settings.update')).toBe('Settings updated');
    expect(describeAction('auth.login')).toBe('Auth login');
    expect(describeAction('org_unit.create')).toBe('Org unit created');
    expect(describeAction('access.denied')).toBe('Access denied');
    expect(describeAction('thing.frobnicate_all')).toBe('Thing frobnicate all');
    expect(describeAction('solo')).toBe('Solo');
  });

  it('entity labels', () => {
    expect(entityLabel('user', '7')).toBe('user · 7');
    expect(entityLabel(null, '7')).toBe('7');
    expect(entityLabel(null, null)).toBe('—');
  });
});
