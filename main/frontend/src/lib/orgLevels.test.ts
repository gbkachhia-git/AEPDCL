import { describe, expect, it } from 'vitest';
import { DEFAULT_LEVEL_LABELS, ORG_LEVELS, levelLabel, levelRank, sortByLevel } from './orgLevels';

describe('org levels', () => {
  it('has the region level between discom and zone', () => {
    expect(ORG_LEVELS).toEqual(['discom', 'region', 'zone', 'circle', 'division', 'subdivision']);
    expect(levelRank('region')).toBeGreaterThan(levelRank('discom'));
    expect(levelRank('region')).toBeLessThan(levelRank('zone'));
  });
  it('prefers API labels, falls back to the shared constant', () => {
    expect(levelLabel('region')).toBe('Region');
    expect(levelLabel('subdivision')).toBe('Sub-division');
    expect(levelLabel('zone', { zone: 'Zone (Mahavitaran)' })).toBe('Zone (Mahavitaran)');
    expect(levelLabel('ward')).toBe('Ward');
    expect(DEFAULT_LEVEL_LABELS.region).toBe('Region');
  });
  it('sorts by level then numeric unit id', () => {
    const u = [{ level: 'zone', unit_id: 'Z10' }, { level: 'zone', unit_id: 'Z2' }, { level: 'region', unit_id: 'R1' }, { level: 'discom', unit_id: 'D' }];
    expect(sortByLevel(u).map((x) => x.unit_id)).toEqual(['D', 'R1', 'Z2', 'Z10']);
  });
});
