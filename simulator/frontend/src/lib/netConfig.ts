/** Validation + flattening of the `/network/config` document (docs/04 §5). Pure & unit-tested. */

export type Cfg = Record<string, any>

export const COUNT_KEYS = [
  'regions',
  'zones',
  'circles',
  'divisions',
  'subdivisions_per_division',
  'substations',
  'power_transformers_per_substation',
  'feeders',
  'distribution_transformers',
  'meters',
  'consumers',
  'solar',
  'bess',
] as const

/** Returns { path: message } for every problem found. Unknown keys are not validated. */
export function validateNetworkConfig(cfg: Cfg): Record<string, string> {
  const e: Record<string, string> = {}
  const num = (k: string) => (typeof cfg[k] === 'number' ? (cfg[k] as number) : Number(cfg[k]))

  for (const k of COUNT_KEYS) {
    if (!(k in cfg)) continue
    const n = num(k)
    const min = k === 'solar' || k === 'bess' ? 0 : 1
    if (!Number.isFinite(n) || !Number.isInteger(n)) e[k] = 'Must be a whole number'
    else if (n < min) e[k] = `Must be at least ${min}`
    else if (n > 100000) e[k] = 'Too large'
  }
  const ok = (k: string) => k in cfg && !e[k]
  if (ok('feeders') && ok('substations') && num('feeders') < num('substations')) {
    e.feeders = 'Need at least one feeder per substation'
  }
  if (ok('distribution_transformers') && ok('feeders') && num('distribution_transformers') < num('feeders')) {
    e.distribution_transformers = 'Need at least one DT per feeder'
  }
  if (ok('meters') && ok('distribution_transformers') && num('meters') < num('distribution_transformers')) {
    e.meters = 'Need at least one meter per DT'
  }
  if (ok('consumers') && ok('meters') && num('consumers') < num('meters')) {
    e.consumers = 'Consumers cannot be fewer than meters'
  }
  if (ok('zones') && ok('regions') && num('zones') < num('regions')) e.zones = 'At least one zone per region'
  if (ok('circles') && ok('zones') && num('circles') < num('zones')) e.circles = 'At least one circle per zone'
  if (ok('divisions') && ok('circles') && num('divisions') < num('circles')) e.divisions = 'At least one division per circle'

  if ('centre_lat' in cfg) {
    const v = num('centre_lat')
    if (!Number.isFinite(v) || v < -90 || v > 90) e.centre_lat = 'Latitude must be between -90 and 90'
  }
  if ('centre_lon' in cfg) {
    const v = num('centre_lon')
    if (!Number.isFinite(v) || v < -180 || v > 180) e.centre_lon = 'Longitude must be between -180 and 180'
  }
  if ('radius_km' in cfg) {
    const v = num('radius_km')
    if (!Number.isFinite(v) || v < 1 || v > 500) e.radius_km = 'Radius must be 1–500 km'
  }
  if ('seed' in cfg) {
    const v = num('seed')
    if (!Number.isFinite(v) || !Number.isInteger(v)) e.seed = 'Seed must be an integer'
  }
  const mix = cfg.category_mix
  if (mix && typeof mix === 'object') {
    const vals = Object.values(mix).map((x) => Number(x))
    if (vals.some((x) => !Number.isFinite(x) || x < 0)) {
      e.category_mix = 'Shares must be non-negative numbers'
    } else {
      const sum = vals.reduce((a, b) => a + b, 0)
      // accept fractions (sum 1) or percentages (sum 100)
      if (Math.abs(sum - 1) > 0.01 && Math.abs(sum - 100) > 0.5) e.category_mix = `Shares must add up to 1 (or 100 %) — currently ${+sum.toFixed(3)}`
    }
  }
  return e
}

/** Convert user-edited string/number leaves back into numbers where the original was numeric. */
export function coerceLike(original: Cfg, edited: Cfg): Cfg {
  const out: Cfg = Array.isArray(original) ? [] : {}
  for (const k of Object.keys(edited)) {
    const o = original?.[k]
    const v = edited[k]
    if (o && typeof o === 'object' && !Array.isArray(o) && v && typeof v === 'object') out[k] = coerceLike(o, v)
    else if (typeof o === 'number') out[k] = v === '' ? v : Number(v)
    else if (typeof o === 'boolean') out[k] = !!v
    else out[k] = v
  }
  return out
}

/** Total of simulated entities, used for the "this will regenerate N assets" hint. */
export function plannedAssetCount(cfg: Cfg): number {
  const n = (k: string) => (Number.isFinite(Number(cfg[k])) ? Number(cfg[k]) : 0)
  const ptr = n('power_transformers_per_substation') * n('substations')
  return n('substations') + ptr + n('feeders') + n('distribution_transformers') + n('meters') + n('solar') + n('bess')
}

/** Org-level display labels (`level_labels` from the backend names file); used when a level is named in the UI. */
export type LevelLabels = Record<string, string>
export const DEFAULT_LEVEL_LABELS: LevelLabels = {
  discom: 'DISCOM',
  region: 'Region',
  zone: 'Zone',
  circle: 'Circle',
  division: 'Division',
  subdivision: 'Sub-division',
  substation: 'Substation',
}
export const HIERARCHY_LEVELS = ['discom', 'region', 'zone', 'circle', 'division', 'subdivision', 'substation'] as const

export function mergeLabels(labels?: LevelLabels | null): LevelLabels {
  return { ...DEFAULT_LEVEL_LABELS, ...(labels && typeof labels === 'object' ? labels : {}) }
}

/** "DISCOM → Region → Zone → … → Substation" using the configured labels. */
export function hierarchyTitle(labels?: LevelLabels | null): string {
  const l = mergeLabels(labels)
  return HIERARCHY_LEVELS.map((k) => l[k]).join(' → ')
}

/** Field label for the org-structure count keys ("regions" → "Regions", "subdivisions_per_division" → "Sub-divisions per division"); null for other keys. */
export function configFieldLabel(key: string, labels?: LevelLabels | null): string | null {
  const l = mergeLabels(labels)
  const plural = (lv: string) => `${l[lv]}s`
  switch (key) {
    case 'regions': return plural('region')
    case 'zones': return plural('zone')
    case 'circles': return plural('circle')
    case 'divisions': return plural('division')
    case 'substations': return plural('substation')
    case 'subdivisions_per_division': return `${plural('subdivision')} per ${l.division.toLowerCase()}`
    default: return null
  }
}
