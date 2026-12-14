import { describe, expect, it } from 'vitest'
import {
  DEFAULT_THRESHOLDS,
  STATUS_COLORS,
  colorForLevel,
  frequencyLevel,
  loadingLevel,
  pfLevel,
  severityColor,
  severityLevel,
  switchStateColor,
  tempLevel,
  voltageLevel,
} from './colors'
import {
  asItems,
  fmtAgo,
  fmtDuration,
  fmtEnergy,
  fmtNum,
  fmtPct,
  fmtPower,
  fromLocalInput,
  fmtClock,
  fmtTime,
  toMs,
  prettyKey,
  shortId,
  toLocalInput,
} from './format'
import {
  applySeverity,
  buildScenarioForm,
  buildStartRequest,
  resolvedParams,
  remainingSeconds,
  targetTypesFor,
  validateScenario,
  type CatalogEntry,
} from './scenarioForm'
import { coerceLike, configFieldLabel, hierarchyTitle, mergeLabels, plannedAssetCount, validateNetworkConfig } from './netConfig'

describe('loading / voltage colour classification (docs/05 §5)', () => {
  it('classifies loading: <80 normal, 80–90 warning, 90–100 high, >100 critical', () => {
    expect(loadingLevel(50)).toBe('normal')
    expect(loadingLevel(79.9)).toBe('normal')
    expect(loadingLevel(80)).toBe('warning')
    expect(loadingLevel(90)).toBe('warning')
    expect(loadingLevel(95)).toBe('high') // example from the brief: 95 % ⇒ orange
    expect(loadingLevel(100)).toBe('high')
    expect(loadingLevel(110)).toBe('critical') // 110 % ⇒ red
  })
  it('missing data is "nocomm" grey', () => {
    expect(loadingLevel(null)).toBe('nocomm')
    expect(loadingLevel(undefined)).toBe('nocomm')
    expect(voltageLevel(NaN)).toBe('nocomm')
    expect(colorForLevel('nocomm')).toBe(STATUS_COLORS.nocomm)
  })
  it('classifies voltage bands', () => {
    expect(voltageLevel(1.0)).toBe('normal')
    expect(voltageLevel(0.95)).toBe('normal')
    expect(voltageLevel(1.05)).toBe('normal')
    expect(voltageLevel(0.93)).toBe('warning')
    expect(voltageLevel(1.07)).toBe('warning')
    expect(voltageLevel(0.88)).toBe('critical')
    expect(voltageLevel(1.12)).toBe('critical')
    expect(voltageLevel(0)).toBe('deenergised')
  })
  it('honours custom thresholds', () => {
    const t = { ...DEFAULT_THRESHOLDS, loading: { normalMax: 60, warningMax: 70, highMax: 80 } }
    expect(loadingLevel(75, t)).toBe('high')
    expect(loadingLevel(85, t)).toBe('critical')
  })
  it('classifies frequency, pf and temperature', () => {
    expect(frequencyLevel(50.0)).toBe('normal')
    expect(frequencyLevel(49.3)).toBe('warning')
    expect(frequencyLevel(48.8)).toBe('critical')
    expect(pfLevel(0.95)).toBe('normal')
    expect(pfLevel(0.85)).toBe('warning')
    expect(pfLevel(0.7)).toBe('critical')
    expect(tempLevel(70)).toBe('normal')
    expect(tempLevel(90)).toBe('warning')
    expect(tempLevel(99)).toBe('critical')
  })
  it('maps severities and switch states to colours', () => {
    expect(severityLevel('critical')).toBe('critical')
    expect(severityLevel('major')).toBe('high')
    expect(severityLevel('warning')).toBe('warning')
    expect(severityLevel('info')).toBe('normal')
    expect(severityLevel('weird')).toBe('nocomm')
    expect(severityColor('critical')).toBe(STATUS_COLORS.critical)
    expect(switchStateColor('closed')).toBe(STATUS_COLORS.normal)
    expect(switchStateColor('open')).toBe(STATUS_COLORS.critical)
    expect(switchStateColor(undefined)).toBe(STATUS_COLORS.nocomm)
  })
})

describe('formatters', () => {
  it('fmtPower scales kW to MW', () => {
    expect(fmtPower(850)).toBe('850 kW')
    expect(fmtPower(12400)).toBe('12.40 MW')
    expect(fmtPower(-2500)).toBe('-2.50 MW')
    expect(fmtPower(1500, 'kVAr')).toBe('1.50 MVAr')
    expect(fmtPower(undefined)).toBe('—')
  })
  it('fmtEnergy / fmtPct / fmtNum', () => {
    expect(fmtEnergy(500)).toBe('500.0 kWh')
    expect(fmtEnergy(2500)).toBe('2.50 MWh')
    expect(fmtEnergy(3_200_000)).toBe('3.20 GWh')
    expect(fmtPct(81.234)).toBe('81.2 %')
    expect(fmtNum(null)).toBe('—')
    expect(fmtNum(12.345, 2, 'kV')).toBe('12.35 kV')
  })
  it('fmtDuration', () => {
    expect(fmtDuration(45)).toBe('45s')
    expect(fmtDuration(190)).toBe('3m 10s')
    expect(fmtDuration(7500)).toBe('2h 05m')
    expect(fmtDuration(90000)).toBe('1d 1h')
    expect(fmtDuration(-5)).toBe('0s')
    expect(fmtDuration('x')).toBe('—')
  })
  it('fmtAgo is relative to a supplied clock', () => {
    const now = Date.parse('2026-11-11T12:00:30Z')
    expect(fmtAgo('2026-11-11T12:00:28Z', now)).toBe('just now')
    expect(fmtAgo('2026-11-11T12:00:00Z', now)).toBe('30s ago')
    expect(fmtAgo(null, now)).toBe('never')
  })
  it('prettyKey / shortId / asItems', () => {
    expect(prettyKey('subdivisions_per_division')).toBe('Subdivisions per division')
    expect(shortId('abcdefghijklmnop', 8)).toBe('abcdefgh…')
    expect(asItems([1, 2])).toEqual([1, 2])
    expect(asItems({ items: [3] })).toEqual([3])
    expect(asItems({ nothing: true })).toEqual([])
    expect(asItems(null)).toEqual([])
  })
  it('datetime-local round trip', () => {
    const iso = '2026-11-11T14:35:00.000Z'
    const local = toLocalInput(iso)
    expect(local).toMatch(/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/)
    expect(fromLocalInput(local)).toBe(new Date(local).toISOString())
    expect(fromLocalInput('')).toBeNull()
  })
})

const catalog: CatalogEntry = {
  code: 'transformer_overload',
  name: 'Transformer Overloading',
  target_types: ['distribution_transformer', 'power_transformer'],
  requires_target: true,
  default_duration_s: 600,
  severity_levels: ['low', 'medium', 'high', 'critical'],
  params: [
    { key: 'target_loading_pct', label: 'Target loading', type: 'number', default: 115, min: 90, max: 200, unit: '%' },
    { key: 'ramp_s', type: 'number', default: 30, min: 0 },
    { key: 'tripping', type: 'boolean' },
    { key: 'mode', type: 'select', options: ['step', { value: 'ramp', label: 'Ramp' }] },
    { key: 'note', type: 'string' },
  ],
}

describe('scenario form builder', () => {
  it('builds fields and initial values from catalog params', () => {
    const m = buildScenarioForm(catalog)
    expect(m.fields.map((f) => f.key)).toEqual(['target_loading_pct', 'ramp_s', 'tripping', 'mode', 'note'])
    expect(m.initial).toEqual({ target_loading_pct: 115, ramp_s: 30, tripping: false, mode: 'step', note: '' })
    expect(m.fields[3].options).toEqual([
      { value: 'step', label: 'step' },
      { value: 'ramp', label: 'Ramp' },
    ])
    expect(m.defaultSeverity).toBe('medium')
    expect(m.defaultDurationS).toBe(600)
    expect(m.needsTarget).toBe(true)
  })
  it('falls back to default severities when catalog has none', () => {
    const m = buildScenarioForm({ code: 'x', name: 'X' })
    expect(m.severities).toEqual(['low', 'medium', 'high', 'critical'])
    expect(m.fields).toEqual([])
    expect(m.needsTarget).toBe(false)
  })
  it('validates target, duration and numeric ranges', () => {
    const m = buildScenarioForm(catalog)
    const base = { severity: 'high', durationS: 300, targetAssetId: 'DT-0001', params: { ...m.initial } }
    expect(validateScenario(catalog, base)).toEqual({})
    expect(validateScenario(catalog, { ...base, targetAssetId: null }).target).toBeTruthy()
    expect(validateScenario(catalog, { ...base, durationS: 0 }).duration).toBeTruthy()
    expect(validateScenario(catalog, { ...base, durationS: null })).toEqual({}) // until stopped
    expect(validateScenario(catalog, { ...base, params: { ...base.params, target_loading_pct: 50 } }).target_loading_pct).toMatch(/Minimum/)
    expect(validateScenario(catalog, { ...base, params: { ...base.params, target_loading_pct: 500 } }).target_loading_pct).toMatch(/Maximum/)
    expect(validateScenario(catalog, { ...base, params: { ...base.params, target_loading_pct: '' } }).target_loading_pct).toBeTruthy()
    expect(validateScenario(catalog, { ...base, params: { ...base.params, mode: 'bogus' } }).mode).toBeTruthy()
    expect(validateScenario(catalog, { ...base, severity: 'apocalyptic' }).severity).toBeTruthy()
  })
  it('builds the start request body with coerced types', () => {
    const body = buildStartRequest(catalog, {
      severity: 'high',
      durationS: null,
      targetAssetId: 'DT-0042',
      params: { target_loading_pct: '120', ramp_s: 10, tripping: true, mode: 'ramp', note: '' },
    })
    expect(body).toEqual({
      code: 'transformer_overload',
      target_asset_id: 'DT-0042',
      severity: 'high',
      duration_s: null,
      params: { target_loading_pct: 120, ramp_s: 10, tripping: true, mode: 'ramp' },
    })
    expect(targetTypesFor(catalog)).toContain('power_transformer')
    expect(targetTypesFor({ code: 'a', name: 'a' })).toEqual([])
  })
  it('computes remaining seconds from several shapes', () => {
    const now = Date.parse('2026-11-11T12:00:00Z')
    expect(remainingSeconds({ remaining_s: 42 }, now)).toBe(42)
    expect(remainingSeconds({ ends_at: '2026-11-11T12:01:00Z' }, now)).toBe(60)
    expect(remainingSeconds({ started_at: '2026-11-11T11:59:00Z', duration_s: 120 }, now)).toBe(60)
    expect(remainingSeconds({ started_at: '2026-11-11T11:00:00Z', duration_s: 120 }, now)).toBe(0)
    expect(remainingSeconds({ started_at: '2026-11-11T11:59:00Z' }, now)).toBeNull()
  })
  it('counts down from a polled remaining_s snapshot, but not while paused', () => {
    expect(remainingSeconds({ remaining_s: 100, state: 'running' }, 10_000, 4_000)).toBe(94)
    expect(remainingSeconds({ remaining_s: 100, state: 'paused' }, 10_000, 4_000)).toBe(100)
    expect(remainingSeconds({ remaining_s: 3, state: 'running' }, 60_000, 4_000)).toBe(0)
  })
})

describe('severity presets (backend resolves defaults < presets < user params)', () => {
  const entry: CatalogEntry = {
    code: 'transformer_overload',
    name: 'T',
    requires_target: true,
    params: [
      { key: 'target_loading_pct', type: 'number', default: 115, from_severity: true, min: 50, max: 250, help: 'x' },
      { key: 'ramp_s', type: 'number', default: 20, min: 0 },
    ],
    severity_presets: { high: { target_loading_pct: 130 }, critical: { target_loading_pct: 150 } },
  }
  it('exposes help and fromSeverity on fields', () => {
    const f = buildScenarioForm(entry).fields
    expect(f[0].fromSeverity).toBe(true)
    expect(f[0].help).toBe('x')
    expect(f[1].fromSeverity).toBe(false)
  })
  it('resolves the value the backend would use at a severity', () => {
    expect(resolvedParams(entry, 'medium')).toEqual({ target_loading_pct: 115, ramp_s: 20 })
    expect(resolvedParams(entry, 'critical')).toEqual({ target_loading_pct: 150, ramp_s: 20 })
  })
  it('re-resolves untouched params on severity change but keeps edited ones', () => {
    const cur = { target_loading_pct: 115, ramp_s: 45 }
    expect(applySeverity(entry, 'high', cur, {})).toEqual({ target_loading_pct: 130, ramp_s: 20 })
    expect(applySeverity(entry, 'high', cur, { ramp_s: true })).toEqual({ target_loading_pct: 130, ramp_s: 45 })
    expect(applySeverity(entry, 'high', cur, { target_loading_pct: true })).toEqual({ target_loading_pct: 115, ramp_s: 20 })
  })
  it('sends only touched params so the backend can apply the severity preset', () => {
    const base = { severity: 'critical', durationS: 600, targetAssetId: 'DT-0001', params: { target_loading_pct: 150, ramp_s: 20 } }
    expect(buildStartRequest(entry, { ...base, touched: {} }).params).toEqual({})
    expect(buildStartRequest(entry, { ...base, touched: { ramp_s: true } }).params).toEqual({ ramp_s: 20 })
    expect(buildStartRequest(entry, base).params).toEqual({ target_loading_pct: 150, ramp_s: 20 }) // no touched => legacy: all
  })
})

describe('timestamps from the backend (ISO or epoch seconds)', () => {
  it('formats epoch-second values like ISO ones', () => {
    const iso = '2026-11-11T18:40:09.000Z'
    expect(fmtClock(1794422409)).toBe(fmtClock(iso))
    expect(fmtTime(1794422409, false)).toBe(fmtTime(iso, false))
    expect(toMs(1794422409)).toBe(1794422409000)
    expect(toMs(1794422409000)).toBe(1794422409000)
    expect(Number.isNaN(toMs(null))).toBe(true)
    expect(fmtAgo(1794422400, 1794422430_000)).toBe('30s ago')
  })
})

describe('network config validation', () => {
  const good = {
    regions: 1, zones: 2, circles: 4, divisions: 8, subdivisions_per_division: 2, substations: 10,
    power_transformers_per_substation: 3, feeders: 50, distribution_transformers: 200,
    meters: 2000, consumers: 2000, solar: 10, bess: 2,
    category_mix: { residential: 0.5, commercial: 0.2, industrial: 0.2, agricultural: 0.1 },
    centre_lat: 18.5204, centre_lon: 73.8567, radius_km: 25, seed: 42,
  }
  it('accepts the default demonstration network', () => {
    expect(validateNetworkConfig(good)).toEqual({})
    expect(plannedAssetCount(good)).toBe(10 + 30 + 50 + 200 + 2000 + 10 + 2)
  })
  it('accepts percentage mixes that add to 100', () => {
    expect(validateNetworkConfig({ ...good, category_mix: { a: 50, b: 30, c: 20 } })).toEqual({})
  })
  it('flags structural inconsistencies', () => {
    expect(validateNetworkConfig({ ...good, feeders: 5 }).feeders).toBeTruthy()
    expect(validateNetworkConfig({ ...good, distribution_transformers: 10 }).distribution_transformers).toBeTruthy()
    expect(validateNetworkConfig({ ...good, meters: 100 }).meters).toBeTruthy()
    expect(validateNetworkConfig({ ...good, substations: 0 }).substations).toBeTruthy()
    expect(validateNetworkConfig({ ...good, solar: 0, bess: 0 })).toEqual({}) // DER may be zero
    expect(validateNetworkConfig({ ...good, substations: 1.5 }).substations).toBeTruthy()
  })
  it('validates the region level (regions <= zones, whole number >= 1)', () => {
    expect(validateNetworkConfig({ ...good, regions: 2 })).toEqual({})
    expect(validateNetworkConfig({ ...good, regions: 3 }).zones).toMatch(/zone per region/)
    expect(validateNetworkConfig({ ...good, regions: 0 }).regions).toBeTruthy()
    expect(validateNetworkConfig({ ...good, regions: 1.5 }).regions).toBeTruthy()
    const { regions: _drop, ...legacy } = good // older backend without `regions`
    expect(validateNetworkConfig(legacy)).toEqual({})
  })
  it('names levels with the configured labels', () => {
    expect(hierarchyTitle()).toBe('DISCOM → Region → Zone → Circle → Division → Sub-division → Substation')
    expect(hierarchyTitle({ zone: 'Area', subdivision: 'Sub-div' })).toBe('DISCOM → Region → Area → Circle → Division → Sub-div → Substation')
    expect(configFieldLabel('regions')).toBe('Regions')
    expect(configFieldLabel('zones', { zone: 'Area' })).toBe('Areas')
    expect(configFieldLabel('subdivisions_per_division')).toBe('Sub-divisions per division')
    expect(configFieldLabel('feeders')).toBeNull()
    expect(mergeLabels(null).region).toBe('Region')
  })
  it('flags geographic and mix errors', () => {
    expect(validateNetworkConfig({ ...good, centre_lat: 123 }).centre_lat).toBeTruthy()
    expect(validateNetworkConfig({ ...good, centre_lon: -200 }).centre_lon).toBeTruthy()
    expect(validateNetworkConfig({ ...good, radius_km: 0 }).radius_km).toBeTruthy()
    expect(validateNetworkConfig({ ...good, category_mix: { a: 0.5, b: 0.2 } }).category_mix).toMatch(/add up/)
    expect(validateNetworkConfig({ ...good, category_mix: { a: -1, b: 2 } }).category_mix).toBeTruthy()
  })
  it('coerces edited string leaves back to numbers', () => {
    const edited = { ...good, feeders: '60', category_mix: { residential: '0.4', commercial: '0.3', industrial: '0.2', agricultural: '0.1' } }
    const out = coerceLike(good, edited)
    expect(out.feeders).toBe(60)
    expect(out.category_mix.residential).toBeCloseTo(0.4)
    expect(typeof out.seed).toBe('number')
  })
})
