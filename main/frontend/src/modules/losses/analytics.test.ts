import { describe, expect, it } from 'vitest';
import { bandSeries, fmtKwh, fmtNum, fmtPct, fmtRs, riskToLevel, sankeySeries, sevToLevel, share } from './analytics';

describe('number formatting', () => {
  it('scales energy units and never invents a value', () => {
    expect(fmtKwh(950)).toBe('950 kWh');
    expect(fmtKwh(12_345)).toBe('12.3 MWh');
    expect(fmtKwh(1_622_244)).toBe('1.62 GWh');
    expect(fmtKwh(null)).toBe('—');
    expect(fmtKwh(undefined)).toBe('—');
    expect(fmtKwh(Number.NaN)).toBe('—');
  });
  it('formats percentages and rupees null-safely', () => {
    expect(fmtPct(4.9512)).toBe('4.95 %');
    expect(fmtPct(null)).toBe('—');
    expect(fmtRs(250_000)).toBe('Rs 2.50 lakh');
    expect(fmtRs(null)).toBe('—');
    expect(fmtNum(1234.56, 0)).toBe(Number(1235).toLocaleString());
  });
  it('share handles missing and zero totals', () => {
    expect(share(25, 100)).toBe(25);
    expect(share(null, 100)).toBeNull();
    expect(share(5, 0)).toBeNull();
  });
});

describe('status vocabulary', () => {
  it('maps loss/anomaly severities to shared status levels; unknown is never green', () => {
    expect(sevToLevel('critical')).toBe('critical');
    expect(sevToLevel('major')).toBe('high');
    expect(sevToLevel('warning')).toBe('warning');
    expect(sevToLevel('normal')).toBe('normal');
    expect(sevToLevel('unknown')).toBe('nocomms');
    expect(sevToLevel(undefined)).toBe('nocomms');
  });
  it('maps risk classes', () => {
    expect(riskToLevel('high')).toBe('high');
    expect(riskToLevel('medium')).toBe('warning');
    expect(riskToLevel('low')).toBe('normal');
    expect(riskToLevel('bogus')).toBe('nocomms');
  });
});

describe('chart builders', () => {
  it('sankey data uses ids as names and keeps labels for display', () => {
    const s = sankeySeries([{ id: 'NETWORK', label: 'Network', kind: 'node' }, { id: 'NETWORK::tech', label: 'Technical loss', kind: 'technical_loss' }], [{ source: 'NETWORK', target: 'NETWORK::tech', value: 5 }]);
    expect(s.data.map((d) => d.name)).toEqual(['NETWORK', 'NETWORK::tech']);
    expect(s.label('NETWORK::tech')).toBe('Technical loss');
    expect(s.label('missing')).toBe('missing');
    expect(s.data[1].itemStyle.color).not.toBe(s.data[0].itemStyle.color);
  });
  it('interval band stacks a transparent lower series with the non-negative span', () => {
    const b = bandSeries([{ ts: 't1', lower: 8, upper: 12 }, { ts: 't2', lower: 10, upper: 9 }]);
    expect(b.lower).toEqual([['t1', 8], ['t2', 10]]);
    expect(b.span).toEqual([['t1', 4], ['t2', 0]]);
  });
});
