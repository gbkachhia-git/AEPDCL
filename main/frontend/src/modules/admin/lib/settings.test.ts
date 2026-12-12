import { describe, expect, it } from 'vitest';
import {
  EMPTY_DRAFT, FALLBACK_ORDER_RULES, effectiveValues, formatSettingValue, groupSettings, labelFor, parseRaw, pendingChanges,
  resolveFields, sortSettings, toPutValues, unitFor, validateOrder, valuesEqual, type ConfigSetting, type DraftState,
} from './settings';

const S = (key: string, value: unknown, extra: Partial<ConfigSetting> = {}): ConfigSetting => ({
  key, value, default: value, is_default: true, category: key.split('.')[0]!, description: key, value_type: 'number',
  constraints: null, is_secret: false, has_value: value !== '', ...extra,
});

const LOADING = [
  S('threshold.loading.normal_max', 80, { category: 'threshold', constraints: { min: 10, max: 200 } }),
  S('threshold.loading.warning_max', 90, { category: 'threshold', constraints: { min: 10, max: 200 } }),
  S('threshold.loading.high_max', 100, { category: 'threshold', constraints: { min: 10, max: 300 } }),
];

describe('parseRaw (mirrors server validation)', () => {
  const num = S('x', 5, { constraints: { min: 1, max: 10 } });
  const int = S('i', 5, { value_type: 'integer', constraints: { min: 1, max: 100 } });

  it('parses numbers and enforces min/max with the same wording as the server', () => {
    expect(parseRaw(num, '7.5')).toEqual({ ok: true, value: 7.5 });
    expect(parseRaw(num, ' 3 ')).toEqual({ ok: true, value: 3 });
    expect(parseRaw(num, '0')).toEqual({ ok: false, error: 'Must be ≥ 1.' });
    expect(parseRaw(num, '11')).toEqual({ ok: false, error: 'Must be ≤ 10.' });
  });

  it('rejects empty and non-numeric input', () => {
    expect(parseRaw(num, '')).toEqual({ ok: false, error: 'A number is required.' });
    expect(parseRaw(num, 'abc')).toEqual({ ok: false, error: 'Enter a valid number.' });
    expect(parseRaw(num, 'Infinity')).toEqual({ ok: false, error: 'Enter a valid number.' });
  });

  it('requires integers for integer settings', () => {
    expect(parseRaw(int, '12')).toEqual({ ok: true, value: 12 });
    expect(parseRaw(int, '12.5')).toEqual({ ok: false, error: 'An integer is required.' });
  });

  it('validates select options, booleans and URL settings', () => {
    const sel = S('ai.provider', 'none', { value_type: 'select', constraints: { options: ['none', 'ollama'] } });
    expect(parseRaw(sel, 'ollama')).toEqual({ ok: true, value: 'ollama' });
    expect(parseRaw(sel, 'gpt')).toMatchObject({ ok: false });
    expect(parseRaw(S('flag', true, { value_type: 'bool' }), false)).toEqual({ ok: true, value: false });
    const url = S('ai.base_url', '', { value_type: 'string' });
    expect(parseRaw(url, '')).toEqual({ ok: true, value: '' });
    expect(parseRaw(url, ' http://localhost:11434/v1 ')).toEqual({ ok: true, value: 'http://localhost:11434/v1' });
    expect(parseRaw(url, 'localhost:11434')).toMatchObject({ ok: false });
    expect(parseRaw(S('ai.model', '', { value_type: 'string' }), ' llama3 ')).toEqual({ ok: true, value: 'llama3' });
  });
});

describe('draft resolution', () => {
  it('marks only really-changed, valid fields as dirty', () => {
    const draft: DraftState = { raw: { 'threshold.loading.normal_max': '75', 'threshold.loading.warning_max': '90', 'threshold.loading.high_max': 'abc' }, secrets: {} };
    const f = resolveFields(LOADING, draft);
    expect(f.get('threshold.loading.normal_max')).toMatchObject({ dirty: true, error: null, value: 75 });
    expect(f.get('threshold.loading.warning_max')).toMatchObject({ dirty: false, error: null }); // same as saved
    expect(f.get('threshold.loading.high_max')).toMatchObject({ dirty: true, error: 'Enter a valid number.' });
  });

  it('treats secrets as dirty only when a replace/clear action exists and never exposes values', () => {
    const key = S('ai.api_key', '********', { value_type: 'string', is_secret: true, has_value: true });
    expect(resolveFields([key], EMPTY_DRAFT).get('ai.api_key')!.dirty).toBe(false);
    expect(resolveFields([key], { raw: {}, secrets: { 'ai.api_key': 'sk-new' } }).get('ai.api_key')).toMatchObject({ dirty: true, value: 'sk-new' });
    expect(resolveFields([key], { raw: {}, secrets: { 'ai.api_key': null } }).get('ai.api_key')).toMatchObject({ dirty: true, value: null });
  });

  it('builds the effective value map: draft over saved, invalid drafts ignored', () => {
    const f = resolveFields(LOADING, { raw: { 'threshold.loading.normal_max': '70', 'threshold.loading.high_max': 'x' }, secrets: {} });
    expect(effectiveValues(LOADING, f)).toEqual({
      'threshold.loading.normal_max': 70,
      'threshold.loading.warning_max': 90,
      'threshold.loading.high_max': undefined,
    });
  });

  it('produces the change list and the PUT body for valid dirty fields only', () => {
    const key = S('ai.api_key', '********', { value_type: 'string', is_secret: true, has_value: true });
    const items = [...LOADING, key];
    const draft: DraftState = { raw: { 'threshold.loading.normal_max': '75', 'threshold.loading.high_max': 'abc' }, secrets: { 'ai.api_key': null } };
    const f = resolveFields(items, draft);
    const changes = pendingChanges(items, draft, f);
    expect(changes.map((c) => [c.key, c.before, c.after])).toEqual([
      ['threshold.loading.normal_max', 80, 75],
      ['ai.api_key', '(set)', '(cleared)'],
    ]);
    expect(toPutValues(changes, draft, f)).toEqual({ 'threshold.loading.normal_max': 75, 'ai.api_key': '' });
  });
});

describe('validateOrder', () => {
  const rules = FALLBACK_ORDER_RULES;
  it('passes the seeded defaults', () => {
    expect(validateOrder(rules, { 'threshold.loading.normal_max': 80, 'threshold.loading.warning_max': 90, 'threshold.loading.high_max': 100 })).toEqual({});
  });

  it('flags both settings of an out-of-order pair with a readable message', () => {
    const e = validateOrder(rules, { 'threshold.loading.normal_max': 95, 'threshold.loading.warning_max': 90, 'threshold.loading.high_max': 100 });
    expect(Object.keys(e).sort()).toEqual(['threshold.loading.normal_max', 'threshold.loading.warning_max']);
    expect(e['threshold.loading.normal_max']).toMatch(/Invalid loading bands: Normal up to \(95\) must be lower than Warning up to \(90\)/);
  });

  it('treats equal values as a violation (strictly increasing) and skips rules with missing values', () => {
    expect(validateOrder(rules, { 'threshold.temp.dt_warn_c': 90, 'threshold.temp.dt_critical_c': 90 })).toHaveProperty('threshold.temp.dt_warn_c');
    expect(validateOrder(rules, { 'threshold.temp.dt_warn_c': 90, 'threshold.temp.dt_critical_c': undefined })).toEqual({});
  });

  it('checks the voltage chain end to end', () => {
    const e = validateOrder(rules, {
      'threshold.voltage.warning_low': 0.9, 'threshold.voltage.normal_low': 0.95, 'threshold.voltage.normal_high': 0.94, 'threshold.voltage.warning_high': 1.1,
    });
    expect(Object.keys(e).sort()).toEqual(['threshold.voltage.normal_high', 'threshold.voltage.normal_low']);
  });
});

describe('grouping, labels and units', () => {
  const items = [
    S('threshold.voltage.normal_low', 0.95, { category: 'threshold' }),
    S('health.good_min', 80, { category: 'health' }),
    S('telemetry.stale_after_s', 120, { category: 'telemetry' }),
    S('ingest.ws_throttle_hz', 2, { category: 'ingestion' }),
    S('integration.mqtt.port', 1883, { category: 'integration', value_type: 'integer' }),
    S('ai.provider', 'none', { category: 'ai', value_type: 'select' }),
    S('plugin.thing', 1, { category: 'plugin' }),
  ];

  it('places settings into ordered sections with sub-groups; unknown categories go to Other', () => {
    const g = groupSettings(items);
    expect(g.map((s) => s.def.id)).toEqual(['thresholds', 'telemetry', 'ai', 'integration', 'other']);
    expect(g[0]!.subgroups.map((x) => x.title)).toEqual(['Voltage (per unit)', 'Asset health score']);
    expect(g[1]!.subgroups.map((x) => x.title)).toEqual(['Data freshness', 'Ingestion & live push']);
    expect(g[3]!.subgroups[0]!.title).toBe('MQTT broker');
  });

  it('labels and units', () => {
    expect(labelFor('threshold.loading.high_max')).toBe('High up to (above = overloaded)');
    expect(labelFor('some.new_setting_key')).toBe('New setting key');
    expect(unitFor(S('threshold.voltage.normal_low', 1))).toBe('pu');
    expect(unitFor(S('threshold.temp.dt_warn_c', 1))).toBe('°C');
    expect(unitFor(S('ingest.store_interval_s.ht', 1))).toBe('s');
    expect(unitFor(S('alerts.reminder_after_min', 1))).toBe('min');
    expect(unitFor(S('ingest.ws_throttle_hz', 1))).toBe('Hz');
    expect(unitFor(S('loadflow.tolerance_mva', 1))).toBe('MVA');
    expect(unitFor(S('ai.provider', 'none', { value_type: 'select' }))).toBeUndefined();
  });

  it('orders settings canonically (ascending thresholds inside a quantity, quantities in a fixed order), not alphabetically', () => {
    const keys = [
      'health.good_min', 'threshold.frequency.high', 'threshold.voltage.warning_high', 'threshold.voltage.normal_low', 'threshold.frequency.critical_low',
      'threshold.voltage.warning_low', 'threshold.loading.high_max', 'threshold.loading.normal_max', 'health.poor_min', 'threshold.frequency.low',
    ].map((key) => ({ key }));
    expect(sortSettings(keys).map((k) => k.key)).toEqual([
      'threshold.voltage.warning_low', 'threshold.voltage.normal_low', 'threshold.voltage.warning_high',
      'threshold.loading.normal_max', 'threshold.loading.high_max',
      'threshold.frequency.critical_low', 'threshold.frequency.low', 'threshold.frequency.high',
      'health.poor_min', 'health.good_min',
    ]);
    const g = groupSettings([S('health.good_min', 80, { category: 'health' }), S('threshold.voltage.normal_low', 0.95, { category: 'threshold' })]);
    expect(g[0]!.subgroups.map((x) => x.title)).toEqual(['Voltage (per unit)', 'Asset health score']);
  });

  it('has no unit for health scores although the key ends in _min', () => {
    expect(unitFor(S('health.good_min', 80))).toBeUndefined();
    expect(unitFor(S('threshold.pf.min', 0.9))).toBeUndefined();
  });

  it('compares and formats values without float noise', () => {
    expect(valuesEqual(0.1 + 0.2, 0.3)).toBe(true);
    expect(valuesEqual(1, 2)).toBe(false);
    expect(valuesEqual('a', 'a')).toBe(true);
    expect(formatSettingValue(0.30000000000000004)).toBe('0.3');
    expect(formatSettingValue(1e-8)).toBe('1e-8');
    expect(formatSettingValue('')).toBe('—');
    expect(formatSettingValue(true)).toBe('true');
  });
});
