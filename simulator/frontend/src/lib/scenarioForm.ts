/**
 * Pure helpers that turn a `/scenarios/catalog` entry (docs/04 §5) into a form model,
 * validate it, and produce the `POST /scenarios/start` body. No React here so it is unit-testable.
 */

export type ParamType = 'number' | 'string' | 'boolean' | 'select'

export interface CatalogParam {
  key: string
  label?: string
  type: ParamType
  default?: unknown
  min?: number
  max?: number
  unit?: string
  options?: Array<string | { value: string; label?: string }>
  /** server hint shown under the field */
  help?: string
  /** true => the backend derives this value from the severity preset unless the caller supplies it */
  from_severity?: boolean
}

export interface CatalogEntry {
  code: string
  name: string
  description?: string
  target_types?: string[]
  requires_target?: boolean
  default_duration_s?: number | null
  severity_levels?: string[]
  params?: CatalogParam[]
  /** severity -> { paramKey: value } overrides applied by the backend (docs/04 section 12, SIM-BE) */
  severity_presets?: Record<string, Record<string, unknown>>
}

export interface FormField {
  key: string
  label: string
  type: ParamType
  unit?: string
  min?: number
  max?: number
  help?: string
  fromSeverity: boolean
  options: Array<{ value: string; label: string }>
}

export interface ScenarioFormModel {
  fields: FormField[]
  initial: Record<string, string | number | boolean>
  severities: string[]
  defaultSeverity: string
  defaultDurationS: number | null
  needsTarget: boolean
}

export const DEFAULT_SEVERITIES = ['low', 'medium', 'high', 'critical']

export function buildScenarioForm(entry: CatalogEntry): ScenarioFormModel {
  const fields: FormField[] = []
  const initial: Record<string, string | number | boolean> = {}
  for (const p of entry.params ?? []) {
    const options = (p.options ?? []).map((o) =>
      typeof o === 'string' ? { value: o, label: o } : { value: o.value, label: o.label ?? o.value },
    )
    fields.push({
      key: p.key,
      label: p.label ?? p.key,
      type: p.type,
      unit: p.unit,
      min: p.min,
      max: p.max,
      help: p.help,
      fromSeverity: !!p.from_severity,
      options,
    })
    if (p.default !== undefined && p.default !== null) {
      initial[p.key] = p.default as string | number | boolean
    } else if (p.type === 'boolean') {
      initial[p.key] = false
    } else if (p.type === 'select') {
      initial[p.key] = options[0]?.value ?? ''
    } else if (p.type === 'number') {
      initial[p.key] = p.min ?? 0
    } else {
      initial[p.key] = ''
    }
  }
  const severities = entry.severity_levels?.length ? entry.severity_levels : DEFAULT_SEVERITIES
  return {
    fields,
    initial,
    severities,
    defaultSeverity: severities.includes('medium') ? 'medium' : severities[0],
    defaultDurationS: entry.default_duration_s ?? null,
    needsTarget: !!entry.requires_target,
  }
}

/** Values the backend would use for each param at a given severity: catalogue default overlaid with the severity preset. */
export function resolvedParams(entry: CatalogEntry, severity: string): Record<string, string | number | boolean> {
  const model = buildScenarioForm(entry)
  const out: Record<string, string | number | boolean> = { ...model.initial }
  const preset = entry.severity_presets?.[severity] ?? {}
  for (const f of model.fields) {
    if (preset[f.key] !== undefined && preset[f.key] !== null) out[f.key] = preset[f.key] as string | number | boolean
  }
  return out
}

/** Re-resolve every param the user has NOT edited after a severity change; keep edited ones. */
export function applySeverity(
  entry: CatalogEntry,
  severity: string,
  current: Record<string, string | number | boolean>,
  touched: Record<string, boolean>,
): Record<string, string | number | boolean> {
  const resolved = resolvedParams(entry, severity)
  const out = { ...current }
  for (const k of Object.keys(resolved)) if (!touched[k]) out[k] = resolved[k]
  return out
}

export interface ScenarioFormValues {
  severity: string
  /** wall-clock seconds; null = run until stopped */
  durationS: number | null
  targetAssetId: string | null
  params: Record<string, string | number | boolean>
  /** keys the user edited. When provided, ONLY these are sent so the backend can apply the severity presets. */
  touched?: Record<string, boolean>
}

export type ScenarioErrors = Record<string, string>

export function validateScenario(entry: CatalogEntry, v: ScenarioFormValues): ScenarioErrors {
  const model = buildScenarioForm(entry)
  const errors: ScenarioErrors = {}
  if (model.needsTarget && !v.targetAssetId) errors.target = 'Select a target asset'
  if (!model.severities.includes(v.severity)) errors.severity = 'Invalid severity'
  if (v.durationS !== null && (!Number.isFinite(v.durationS) || v.durationS <= 0)) {
    errors.duration = 'Duration must be a positive number of seconds'
  }
  for (const f of model.fields) {
    const val = v.params[f.key]
    if (f.type === 'number') {
      const n = typeof val === 'number' ? val : Number(val)
      if (val === '' || val === undefined || !Number.isFinite(n)) {
        errors[f.key] = 'Enter a number'
      } else if (f.min !== undefined && n < f.min) {
        errors[f.key] = `Minimum is ${f.min}`
      } else if (f.max !== undefined && n > f.max) {
        errors[f.key] = `Maximum is ${f.max}`
      }
    } else if (f.type === 'select' && f.options.length && !f.options.some((o) => o.value === String(val))) {
      errors[f.key] = 'Choose one of the options'
    }
  }
  return errors
}

/** Body for POST /scenarios/start. Numbers are coerced; blank strings dropped; untouched params omitted when `touched` is given. */
export function buildStartRequest(entry: CatalogEntry, v: ScenarioFormValues) {
  const model = buildScenarioForm(entry)
  const params: Record<string, unknown> = {}
  for (const f of model.fields) {
    if (v.touched && !v.touched[f.key]) continue
    const val = v.params[f.key]
    if (f.type === 'number') params[f.key] = typeof val === 'number' ? val : Number(val)
    else if (f.type === 'boolean') params[f.key] = !!val
    else if (val !== '' && val !== undefined) params[f.key] = val
  }
  return {
    code: entry.code,
    target_asset_id: v.targetAssetId,
    severity: v.severity,
    duration_s: v.durationS,
    params,
  }
}

/** Asset types accepted as a target. Empty/undefined ⇒ any asset type. */
export function targetTypesFor(entry: CatalogEntry): string[] {
  return entry.target_types ?? []
}

/** Seconds left for a running scenario, or null when open-ended/unknown. */
export function remainingSeconds(
  s: { started_at?: string | null; duration_s?: number | null; ends_at?: string | null; remaining_s?: number | null; state?: string },
  now: number = Date.now(),
  /** epoch ms when `s` was fetched; a running scenario's remaining_s is a snapshot, so count down from it */
  fetchedAt?: number,
): number | null {
  if (typeof s.remaining_s === 'number') {
    const drift = fetchedAt && s.state !== 'paused' ? Math.max(0, (now - fetchedAt) / 1000) : 0
    return Math.max(0, s.remaining_s - drift)
  }
  if (s.ends_at) {
    const t = new Date(s.ends_at).getTime()
    return Number.isNaN(t) ? null : Math.max(0, Math.round((t - now) / 1000))
  }
  if (s.started_at && typeof s.duration_s === 'number') {
    const t = new Date(s.started_at).getTime()
    return Number.isNaN(t) ? null : Math.max(0, Math.round((t + s.duration_s * 1000 - now) / 1000))
  }
  return null
}
