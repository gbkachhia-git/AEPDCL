import { describe, expect, it } from 'vitest';
import { STATUS_COLORS, classifyLoading, classifyTemperature, classifyVoltage } from '@/lib/status';
import { edgeLevel, levelColor, reclassify } from './levels';
import type { NodeLive } from './types';

const live = (level: NodeLive['level'], values: NodeLive['values'] = {}): NodeLive => ({
  asset_id: 'X', type: 'feeder', level, values, has_telemetry: true, gap: false, stale: false, energised: level !== 'de_energised',
});
const c = { loading: (v: number | null | undefined) => classifyLoading(v), voltage: (v: number | null | undefined) => classifyVoltage(v), temperature: (v: number | null | undefined) => classifyTemperature(v) };

describe('overlay colours (docs/05 §5)', () => {
  it('maps backend level names onto the shell palette', () => {
    expect(levelColor('normal', '#000')).toBe(STATUS_COLORS.normal);
    expect(levelColor('no_comms', '#000')).toBe(STATUS_COLORS.nocomms);
    expect(levelColor('de_energised', '#000')).toBe(STATUS_COLORS.deenergised);
    expect(levelColor('unknown', '#abc')).toBe('#abc');
    expect(levelColor(undefined, '#abc')).toBe('#abc');
  });
});

describe('reclassify (feeder 95 % -> orange, 110 % -> red)', () => {
  it('uses the configured loading thresholds', () => {
    expect(reclassify(live('normal'), { loading_pct: 70 }, c).level).toBe('normal');
    expect(reclassify(live('normal'), { loading_pct: 85 }, c).level).toBe('warning');
    expect(reclassify(live('normal'), { loading_pct: 95 }, c).level).toBe('high');
    expect(reclassify(live('normal'), { loading_pct: 110 }, c).level).toBe('critical');
  });
  it('takes the worst of loading, voltage and temperature', () => {
    expect(reclassify(live('normal'), { loading_pct: 40, v_pu: 0.88 }, c).level).toBe('critical');
    expect(reclassify(live('normal'), { loading_pct: 40, v_pu: 1.0, temp_c: 99 }, c).level).toBe('critical');
    expect(reclassify(live('normal'), { loading_pct: 40, v_pu: 0.93 }, c).level).toBe('warning');
  });
  it('keeps merged values and clears stale/gap flags', () => {
    const r = reclassify({ ...live('no_comms', { p_kw: 5 }), stale: true, gap: true }, { loading_pct: 50 }, c);
    expect(r.values).toMatchObject({ p_kw: 5, loading_pct: 50 });
    expect(r.stale).toBe(false);
    expect(r.gap).toBe(false);
    expect(r.level).toBe('normal');
  });
  it('never lifts a topologically de-energised element, and supply_ok=false de-energises', () => {
    expect(reclassify(live('de_energised'), { loading_pct: 10 }, c).level).toBe('de_energised');
    expect(reclassify(live('normal'), { loading_pct: 10, supply_ok: false }, c).level).toBe('de_energised');
  });
});

describe('edgeLevel', () => {
  it('is dead when either end is dead, else the downstream element level', () => {
    expect(edgeLevel(live('critical'), live('de_energised'))).toBe('de_energised');
    expect(edgeLevel(live('normal'), live('critical'))).toBe('critical');
    expect(edgeLevel(live('high'), live('unknown'))).toBe('high');
    expect(edgeLevel(undefined, undefined)).toBeUndefined();
  });
});
