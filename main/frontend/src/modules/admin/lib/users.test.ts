import { describe, expect, it } from 'vitest';
import {
  deactivateBlockReason, deleteBlockReason, generatePassword, passwordHint, passwordProblems, userStatus, validateEmail, validateUsername,
} from './users';

describe('field validation', () => {
  it('accepts server-compatible usernames and rejects others', () => {
    expect(validateUsername('ops.night-1')).toBeNull();
    expect(validateUsername('  NewOperator ')).toBeNull(); // normalised to lower case like the server
    expect(validateUsername('')).toMatch(/required/);
    expect(validateUsername('ab')).toMatch(/3–64/);
    expect(validateUsername('-bad')).toMatch(/3–64/);
    expect(validateUsername('has space')).toMatch(/3–64/);
  });

  it('treats e-mail as optional but validates when present', () => {
    expect(validateEmail('')).toBeNull();
    expect(validateEmail('a@b.org')).toBeNull();
    expect(validateEmail('a@b')).toMatch(/valid/);
  });

  it('mirrors the server password policy', () => {
    expect(passwordProblems('abc')).toEqual(['at least 8 characters', 'a digit']);
    expect(passwordProblems('12345678')).toEqual(['a letter']);
    expect(passwordProblems('Valid@1234')).toEqual([]);
    expect(passwordHint('Valid@1234')).toBeNull();
    expect(passwordHint('short')).toMatch(/Needs/);
  });
});

describe('generatePassword', () => {
  it('always satisfies the policy and has all four character classes', () => {
    for (let i = 0; i < 50; i++) {
      const pw = generatePassword();
      expect(pw).toHaveLength(14);
      expect(passwordProblems(pw)).toEqual([]);
      expect(pw).toMatch(/[A-Z]/);
      expect(pw).toMatch(/[a-z]/);
      expect(pw).toMatch(/\d/);
      expect(pw).toMatch(/[@#$%&*!?]/);
    }
  });

  it('enforces a minimum length of 8 even when asked for less', () => {
    let n = 0;
    const rnd = (m: number) => (n++ * 7) % m;
    expect(generatePassword(3, rnd)).toHaveLength(8);
  });
});

describe('userStatus and guards', () => {
  const now = Date.parse('2026-11-12T10:00:00Z');
  it('derives active / inactive / locked', () => {
    expect(userStatus({ is_active: true, locked_until: null }, now)).toBe('active');
    expect(userStatus({ is_active: false, locked_until: null }, now)).toBe('inactive');
    expect(userStatus({ is_active: true, locked_until: '2026-11-12T10:10:00Z' }, now)).toBe('locked');
    expect(userStatus({ is_active: true, locked_until: '2026-11-12T09:00:00Z' }, now)).toBe('active');
    expect(userStatus({ is_active: false, locked_until: '2026-11-12T10:10:00Z' }, now)).toBe('inactive');
  });

  const me = { id: 1, roles: ['discom_admin'] };
  const sys = { id: 2, roles: ['system_admin'] };
  it('blocks deleting/deactivating yourself and protected system administrators', () => {
    expect(deleteBlockReason(me, me)).toMatch(/own account/);
    expect(deactivateBlockReason(me, me)).toMatch(/own account/);
    expect(deleteBlockReason(sys, me)).toMatch(/system administrator/);
    expect(deactivateBlockReason(sys, me)).toMatch(/system administrator/);
    expect(deleteBlockReason(sys, { id: 3, roles: ['system_admin'] })).toBeNull();
    expect(deleteBlockReason({ id: 9, roles: ['viewer'] }, me)).toBeNull();
  });
});
