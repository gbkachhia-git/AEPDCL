import { describe, expect, it } from 'vitest';
import { classifyLoading, classifyVoltage } from '@/lib/status';
import { DEFAULT_THRESHOLDS } from '@/lib/thresholds';
import {
  bboxContains,
  bboxPad,
  clusterHtml,
  colorOfClass,
  fmtValue,
  levelToCls,
  liveClass,
  lineWeight,
  pointRadius,
  shapeFor,
  svgSymbol,
  worstClass,
} from './mapStyle';

const classify = {
  loading: (v: number | null | undefined) => classifyLoading(v, DEFAULT_THRESHOLDS),
  voltage: (v: number | null | undefined) => classifyVoltage(v, DEFAULT_THRESHOLDS),
};

describe('class ordering', () => {
  it('picks the most severe class (de-energised beats critical beats no comms)', () => {
    expect(worstClass(['normal', 'warning', 'high'])).toBe('high');
    expect(worstClass(['normal', 'no_comms', 'warning'])).toBe('warning');
    expect(worstClass(['critical', 'de_energised', 'normal'])).toBe('de_energised');
    expect(worstClass([])).toBe('unknown');
  });
  it('maps shell status levels to server classes', () => {
    expect(levelToCls('nocomms')).toBe('no_comms');
    expect(levelToCls('deenergised')).toBe('de_energised');
    expect(levelToCls('critical')).toBe('critical');
  });
  it('colours come from the docs/05 palette', () => {
    expect(colorOfClass('critical')).toBe('#d64545');
    expect(colorOfClass('no_comms')).toBe('#8b95a1');
    expect(colorOfClass('nonsense')).toBe('#94a3b8');
  });
});

describe('liveClass (WebSocket frames)', () => {
  it('classifies loading with the configured thresholds (80/90/100)', () => {
    const c = (pct: number) => liveClass('distribution_transformer', 'loading', { loading_pct: pct }, classify)?.cls;
    expect([c(40), c(85), c(95), c(101)]).toEqual(['normal', 'warning', 'high', 'critical']);
  });
  it('classifies voltage (0.95–1.05 normal, 0.90–1.10 warning)', () => {
    const c = (pu: number) => liveClass('feeder', 'voltage', { v_pu: pu }, classify)?.cls;
    expect([c(1.0), c(0.93), c(1.07), c(0.85)]).toEqual(['normal', 'warning', 'warning', 'critical']);
  });
  it('overall status is the worst of loading and voltage', () => {
    expect(liveClass('feeder', 'status', { loading_pct: 40, v_pu: 0.85 }, classify)?.cls).toBe('critical');
    expect(liveClass('feeder', 'status', { loading_pct: 95, v_pu: 1.0 }, classify)?.cls).toBe('high');
    expect(liveClass('feeder', 'status', { loading_pct: 40 }, classify)?.cls).toBe('normal');
  });
  it('supply loss always wins', () => {
    expect(liveClass('distribution_transformer', 'loading', { loading_pct: 10, supply_ok: false }, classify)?.cls).toBe('de_energised');
  });
  it('declines to decide when it cannot', () => {
    expect(liveClass('busbar', 'loading', { loading_pct: 99 }, classify)).toBeNull(); // not a telemetry asset
    expect(liveClass('feeder', 'loading', { p_kw: 10 }, classify)).toBeNull(); // no loading value
    expect(liveClass('feeder', 'losses', { loading_pct: 10 }, classify)).toBeNull(); // calculated server-side
    expect(liveClass('feeder', 'loading', null, classify)).toBeNull();
  });
  it('a live frame means the asset is communicating', () => {
    expect(liveClass('smart_meter', 'comms', { p_kw: 1 }, classify)?.cls).toBe('normal');
  });
});

describe('sizing', () => {
  it('marker radius grows with zoom and never collapses', () => {
    expect(pointRadius('distribution_transformer', 8)).toBeLessThan(pointRadius('distribution_transformer', 14));
    expect(pointRadius('distribution_transformer', 14)).toBeLessThan(pointRadius('distribution_transformer', 18));
    expect(pointRadius('smart_meter', 3)).toBeGreaterThanOrEqual(2);
    expect(pointRadius('substation', 12)).toBeGreaterThan(pointRadius('smart_meter', 12));
  });
  it('line weight is monotone and selection adds weight', () => {
    expect(lineWeight(8)).toBeLessThanOrEqual(lineWeight(12));
    expect(lineWeight(12)).toBeLessThanOrEqual(lineWeight(16));
    expect(lineWeight(12, true)).toBeGreaterThan(lineWeight(12));
  });
});

describe('symbols', () => {
  it('maps asset types to shapes', () => {
    expect(shapeFor('substation')).toBe('square');
    expect(shapeFor('solar_pv')).toBe('triangle');
    expect(shapeFor('bess')).toBe('battery');
    expect(shapeFor('switch')).toBe('diamond');
    expect(shapeFor('isolator')).toBe('bars');
  });
  it('closed switchgear is filled with the status colour, open is hollow', () => {
    const closed = svgSymbol('diamond', '#2e9e5b', 18);
    const open = svgSymbol('diamond', '#2e9e5b', 18, { open: true });
    expect(closed).toContain('fill="#2e9e5b"');
    expect(open).not.toContain('fill="#2e9e5b"');
    expect(open).toContain('stroke="#2e9e5b"');
  });
  it('de-energised assets get a dashed ring', () => {
    expect(svgSymbol('square', '#4b5563', 20, { de: true })).toContain('stroke-dasharray');
    expect(svgSymbol('square', '#4b5563', 20)).not.toContain('stroke-dasharray');
  });
  it('cluster badges show the count in the worst-member colour and scale with size', () => {
    const a = clusterHtml(7, '#d64545');
    const b = clusterHtml(450, '#d64545');
    expect(a.html).toContain('>7<');
    expect(a.html).toContain('#d64545');
    expect(b.size).toBeGreaterThan(a.size);
    expect(clusterHtml(12000, '#2e9e5b').html).toContain('12k');
  });
});

describe('formatting & bbox helpers', () => {
  it('formats values with units', () => {
    expect(fmtValue(118.234, '%')).toBe('118.2 %');
    expect(fmtValue(0.9321, 'pu')).toBe('0.932 pu');
    expect(fmtValue(null, '%')).toBe('—');
  });
  it('pads and compares bounding boxes', () => {
    const b: [number, number, number, number] = [72, 22, 73, 23];
    const p = bboxPad(b, 0.5);
    expect(p).toEqual([71.5, 21.5, 73.5, 23.5]);
    expect(bboxContains(p, b)).toBe(true);
    expect(bboxContains(b, p)).toBe(false);
  });
});
