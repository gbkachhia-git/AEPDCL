/**
 * Platform-settings helpers for /admin/config: grouping into UI sections, typed parsing + validation (mirrors the
 * server rules in `settings_service.validate_value` / `ORDER_RULES`, so the user gets instant feedback — the server
 * stays the authority and its messages are shown verbatim when it disagrees), dirty tracking.
 */

export type SettingType = 'number' | 'integer' | 'string' | 'bool' | 'select' | 'json';

export interface SettingConstraints {
  min?: number;
  max?: number;
  options?: string[];
}

export interface ConfigSetting {
  key: string;
  /** Current value. Secrets are always the server mask ("********") or "" — the browser never receives them. */
  value: unknown;
  default: unknown;
  is_default: boolean;
  /** false for settings registered by other modules (no seeded default recorded) */
  has_default?: boolean;
  category: string;
  description?: string | null;
  value_type: SettingType | string;
  constraints?: SettingConstraints | null;
  is_secret: boolean;
  has_value: boolean;
  updated_by?: string | null;
  updated_at?: string | null;
}

export interface OrderRule {
  label: string;
  /** keys that must be in strictly increasing order */
  keys: string[];
}

/** Used when the server does not send `order_rules` (older backend). Same as `settings_service.ORDER_RULES`. */
export const FALLBACK_ORDER_RULES: OrderRule[] = [
  { label: 'voltage band', keys: ['threshold.voltage.warning_low', 'threshold.voltage.normal_low', 'threshold.voltage.normal_high', 'threshold.voltage.warning_high'] },
  { label: 'loading bands', keys: ['threshold.loading.normal_max', 'threshold.loading.warning_max', 'threshold.loading.high_max'] },
  { label: 'frequency band', keys: ['threshold.frequency.critical_low', 'threshold.frequency.low', 'threshold.frequency.high', 'threshold.frequency.critical_high'] },
  { label: 'loss thresholds', keys: ['threshold.loss.feeder_warn_pct', 'threshold.loss.feeder_critical_pct'] },
  { label: 'temperature thresholds', keys: ['threshold.temp.dt_warn_c', 'threshold.temp.dt_critical_c'] },
  { label: 'health bands', keys: ['health.poor_min', 'health.fair_min', 'health.good_min'] },
];

// ---------------------------------------------------------------------------------------------------- grouping
export interface SectionDef {
  id: string;
  title: string;
  description: string;
  categories: string[];
}

export const SECTIONS: SectionDef[] = [
  { id: 'thresholds', title: 'Operating thresholds', description: 'Limits that colour the GIS, SLD, RMS and load-flow views and drive alert generation.', categories: ['threshold', 'health'] },
  { id: 'telemetry', title: 'Telemetry & ingestion', description: 'Data freshness, storage cadence and live-push throttling.', categories: ['telemetry', 'ingestion'] },
  { id: 'alerts', title: 'Alerts & escalation', description: 'Reminder, escalation and de-duplication timing for the alert engine.', categories: ['alerts'] },
  { id: 'loadflow', title: 'Load flow', description: 'Defaults for the power-flow solver.', categories: ['loadflow'] },
  { id: 'ai', title: 'AI provider', description: 'Optional LLM backend. With provider "none" every feature runs on deterministic engines.', categories: ['ai'] },
  { id: 'integration', title: 'Integration', description: 'Connection settings for the simulator / external systems and the MQTT broker.', categories: ['integration'] },
  { id: 'dashboard', title: 'Dashboard', description: 'Refresh behaviour of operator dashboards.', categories: ['dashboard'] },
];

const OTHER: SectionDef = { id: 'other', title: 'Other', description: 'Settings registered by other modules.', categories: [] };

export function sectionIdFor(s: Pick<ConfigSetting, 'category'>): string {
  return SECTIONS.find((x) => x.categories.includes(s.category))?.id ?? OTHER.id;
}

/** Sub-group heading inside a section, derived from the key prefix. */
export function subgroupFor(key: string): string {
  const k = key.toLowerCase();
  const table: [RegExp, string][] = [
    [/^threshold\.voltage\./, 'Voltage (per unit)'],
    [/^threshold\.loading\./, 'Loading (% of rating)'],
    [/^threshold\.frequency\./, 'Frequency (Hz)'],
    [/^threshold\.pf\./, 'Power factor'],
    [/^threshold\.temp\./, 'Transformer temperature (°C)'],
    [/^threshold\.loss\./, 'Feeder losses (% of input energy)'],
    [/^health\./, 'Asset health score'],
    [/^telemetry\./, 'Data freshness'],
    [/^ingest\./, 'Ingestion & live push'],
    [/^integration\.sim\./, 'Simulator'],
    [/^integration\.mqtt\./, 'MQTT broker'],
  ];
  return table.find(([re]) => re.test(k))?.[1] ?? '';
}

const SUBGROUP_ORDER = [
  'Voltage (per unit)', 'Loading (% of rating)', 'Frequency (Hz)', 'Power factor', 'Transformer temperature (°C)',
  'Feeder losses (% of input energy)', 'Asset health score', 'Data freshness', 'Ingestion & live push', 'Simulator', 'MQTT broker',
];

/** Canonical display order: sub-group order, then the order of LABELS (ascending thresholds), then key. */
function displayRank(key: string): [number, number] {
  const g = SUBGROUP_ORDER.indexOf(subgroupFor(key));
  const k = Object.keys(LABELS).indexOf(key);
  return [g === -1 ? 99 : g, k === -1 ? 9999 : k];
}

export function sortSettings<T extends { key: string }>(items: readonly T[]): T[] {
  return [...items].sort((a, b) => {
    const [ga, ka] = displayRank(a.key);
    const [gb, kb] = displayRank(b.key);
    return ga - gb || ka - kb || a.key.localeCompare(b.key);
  });
}

export interface SettingSection {
  def: SectionDef;
  subgroups: { title: string; settings: ConfigSetting[] }[];
  settings: ConfigSetting[];
}

/** Group server settings into ordered UI sections with sub-groups (stable order = the order in SECTIONS / the API). */
export function groupSettings(items: readonly ConfigSetting[]): SettingSection[] {
  const out: SettingSection[] = [];
  for (const def of [...SECTIONS, OTHER]) {
    const settings = sortSettings(items.filter((s) => sectionIdFor(s) === def.id));
    if (settings.length === 0) continue;
    const subs: { title: string; settings: ConfigSetting[] }[] = [];
    for (const s of settings) {
      const title = subgroupFor(s.key);
      let g = subs.find((x) => x.title === title);
      if (!g) subs.push((g = { title, settings: [] }));
      g.settings.push(s);
    }
    out.push({ def, subgroups: subs, settings });
  }
  return out;
}

// ---------------------------------------------------------------------------------------------------- labels / units
const LABELS: Record<string, string> = {
  'threshold.voltage.warning_low': 'Warning limit – lower (below = critical)',
  'threshold.voltage.normal_low': 'Normal band – lower bound',
  'threshold.voltage.normal_high': 'Normal band – upper bound',
  'threshold.voltage.warning_high': 'Warning limit – upper (above = critical)',
  'threshold.loading.normal_max': 'Normal up to',
  'threshold.loading.warning_max': 'Warning up to',
  'threshold.loading.high_max': 'High up to (above = overloaded)',
  'threshold.frequency.critical_low': 'Critical below',
  'threshold.frequency.low': 'Warning below',
  'threshold.frequency.high': 'Warning above',
  'threshold.frequency.critical_high': 'Critical above',
  'threshold.pf.min': 'Minimum power factor',
  'threshold.loss.feeder_warn_pct': 'Warning at',
  'threshold.loss.feeder_critical_pct': 'Critical at',
  'threshold.temp.dt_warn_c': 'Warning at',
  'threshold.temp.dt_critical_c': 'Critical at',
  'health.poor_min': 'Poor from score',
  'health.fair_min': 'Fair from score',
  'health.good_min': 'Good from score',
  'telemetry.stale_after_s': 'No-comms after',
  'ingest.store_interval_s.ht': 'Raw-store interval – HT assets',
  'ingest.store_interval_s.meter': 'Raw-store interval – smart meters',
  'ingest.ws_throttle_hz': 'Live push rate per asset',
  'alerts.reminder_after_min': 'Reminder after',
  'alerts.escalate_after_min': 'Escalate after',
  'alerts.dedupe_window_s': 'De-duplication window',
  'loadflow.default_algorithm': 'Default algorithm',
  'loadflow.max_iter': 'Maximum iterations',
  'loadflow.tolerance_mva': 'Convergence tolerance',
  'ai.provider': 'Provider',
  'ai.base_url': 'Base URL',
  'ai.model': 'Model',
  'ai.api_key': 'API key',
  'ai.temperature': 'Temperature',
  'ai.max_tool_steps': 'Max tool-calling steps',
  'integration.sim.base_url': 'Base URL',
  'integration.sim.api_key': 'API key',
  'integration.mqtt.host': 'Host',
  'integration.mqtt.port': 'Port',
  'integration.mqtt.user': 'Username',
  'integration.mqtt.password': 'Password',
  'dashboard.refresh_s': 'Auto-refresh interval',
};

export function labelFor(key: string): string {
  if (LABELS[key]) return LABELS[key];
  const last = key.split('.').pop() ?? key;
  const t = last.replace(/_/g, ' ');
  return t.charAt(0).toUpperCase() + t.slice(1);
}

const UNIT_RULES: [RegExp, string][] = [
  [/^health\./, ''],
  [/^threshold\.voltage\./, 'pu'],
  [/^threshold\.loading\./, '%'],
  [/^threshold\.frequency\./, 'Hz'],
  [/^threshold\.loss\./, '%'],
  [/^threshold\.temp\./, '°C'],
  [/_hz$/, 'Hz'],
  [/_mva$/, 'MVA'],
  [/_(s)(\.[a-z]+)?$/, 's'],
  [/_min$/, 'min'],
];

export function unitFor(s: Pick<ConfigSetting, 'key' | 'value_type' | 'is_secret'>): string | undefined {
  if (s.value_type !== 'number' && s.value_type !== 'integer') return undefined;
  return UNIT_RULES.find(([re]) => re.test(s.key))?.[1] || undefined;
}

/** HTTP(S) endpoint settings: validated as URLs on the client (the server stores any string). */
export const isUrlSetting = (key: string): boolean => /base_url$/.test(key);

// ---------------------------------------------------------------------------------------------------- parse / validate
export type Raw = string | boolean;

export type Parsed = { ok: true; value: unknown } | { ok: false; error: string };

/** Turn what the user typed into a typed value, applying the same rules as the server. */
export function parseRaw(s: Pick<ConfigSetting, 'key' | 'value_type' | 'constraints'>, raw: Raw): Parsed {
  const c = s.constraints ?? {};
  switch (s.value_type) {
    case 'number':
    case 'integer': {
      const text = typeof raw === 'boolean' ? '' : raw.trim();
      if (text === '') return { ok: false, error: 'A number is required.' };
      const n = Number(text);
      if (!Number.isFinite(n)) return { ok: false, error: 'Enter a valid number.' };
      if (s.value_type === 'integer' && !Number.isInteger(n)) return { ok: false, error: 'An integer is required.' };
      if (c.min !== undefined && n < c.min) return { ok: false, error: `Must be ≥ ${c.min}.` };
      if (c.max !== undefined && n > c.max) return { ok: false, error: `Must be ≤ ${c.max}.` };
      return { ok: true, value: n };
    }
    case 'bool':
      return typeof raw === 'boolean' ? { ok: true, value: raw } : { ok: false, error: 'A boolean is required.' };
    case 'select': {
      const v = String(raw);
      return (c.options ?? []).includes(v) ? { ok: true, value: v } : { ok: false, error: `Choose one of: ${(c.options ?? []).join(', ')}.` };
    }
    default: {
      const v = typeof raw === 'boolean' ? String(raw) : raw;
      if (isUrlSetting(s.key) && v.trim() !== '' && !/^https?:\/\/[^\s/$.?#].[^\s]*$/i.test(v.trim())) {
        return { ok: false, error: 'Enter a full URL starting with http:// or https://.' };
      }
      return { ok: true, value: v.trim() };
    }
  }
}

export const toRaw = (value: unknown): Raw => (typeof value === 'boolean' ? value : value === null || value === undefined ? '' : String(value));

const sameNumber = (a: number, b: number) => a === b || Math.abs(a - b) <= 1e-12 * Math.max(1, Math.abs(a), Math.abs(b));

export function valuesEqual(a: unknown, b: unknown): boolean {
  if (typeof a === 'number' && typeof b === 'number') return sameNumber(a, b);
  return a === b;
}

/** Draft state: raw text per edited key (never for secrets) + secret actions. */
export interface DraftState {
  raw: Record<string, Raw>;
  /** secret key -> new value to set, or null to clear. Absent = leave unchanged. */
  secrets: Record<string, string | null>;
}

export const EMPTY_DRAFT: DraftState = { raw: {}, secrets: {} };

export interface FieldState {
  key: string;
  dirty: boolean;
  /** parse/constraint error for the current draft text (null when valid or untouched) */
  error: string | null;
  /** typed value that would be saved (undefined when invalid or untouched) */
  value?: unknown;
}

/** Resolve every setting against the draft: which are dirty, which are valid. */
export function resolveFields(items: readonly ConfigSetting[], draft: DraftState): Map<string, FieldState> {
  const out = new Map<string, FieldState>();
  for (const s of items) {
    if (s.is_secret) {
      const has = Object.prototype.hasOwnProperty.call(draft.secrets, s.key);
      out.set(s.key, { key: s.key, dirty: has, error: null, value: has ? draft.secrets[s.key] : undefined });
      continue;
    }
    if (!Object.prototype.hasOwnProperty.call(draft.raw, s.key)) {
      out.set(s.key, { key: s.key, dirty: false, error: null });
      continue;
    }
    const parsed = parseRaw(s, draft.raw[s.key]!);
    if (!parsed.ok) out.set(s.key, { key: s.key, dirty: true, error: parsed.error });
    else out.set(s.key, { key: s.key, dirty: !valuesEqual(parsed.value, s.value), error: null, value: parsed.value });
  }
  return out;
}

/** Current effective numeric/string value of every setting (draft over saved) — input for ordering checks and previews. */
export function effectiveValues(items: readonly ConfigSetting[], fields: ReadonlyMap<string, FieldState>): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const s of items) {
    const f = fields.get(s.key);
    out[s.key] = s.is_secret ? s.value : f && f.value !== undefined ? f.value : f?.dirty && f.error ? undefined : s.value;
  }
  return out;
}

/** Ordering violations ("a must be lower than b") keyed by the offending setting keys. */
export function validateOrder(rules: readonly OrderRule[], values: Record<string, unknown>): Record<string, string> {
  const errors: Record<string, string> = {};
  for (const rule of rules) {
    const seq = rule.keys.map((k) => values[k]);
    if (seq.some((v) => typeof v !== 'number')) continue;
    for (let i = 0; i < seq.length - 1; i++) {
      const a = seq[i] as number;
      const b = seq[i + 1] as number;
      if (!(a < b)) {
        const msg = `Invalid ${rule.label}: ${labelFor(rule.keys[i]!)} (${a}) must be lower than ${labelFor(rule.keys[i + 1]!)} (${b}).`;
        errors[rule.keys[i]!] ??= msg;
        errors[rule.keys[i + 1]!] ??= msg;
      }
    }
  }
  return errors;
}

export interface PendingChange {
  key: string;
  label: string;
  before: unknown;
  after: unknown;
  secret: boolean;
}

/** The change list shown in the "review & save" dialog and sent to the API. */
export function pendingChanges(items: readonly ConfigSetting[], draft: DraftState, fields: ReadonlyMap<string, FieldState>): PendingChange[] {
  const out: PendingChange[] = [];
  for (const s of items) {
    const f = fields.get(s.key);
    if (!f?.dirty || f.error) continue;
    out.push({
      key: s.key,
      label: labelFor(s.key),
      before: s.is_secret ? (s.has_value ? '(set)' : '(not set)') : s.value,
      after: s.is_secret ? (draft.secrets[s.key] === null ? '(cleared)' : '(new value)') : f.value,
      secret: s.is_secret,
    });
  }
  return out;
}

/** Request body for `PUT /settings`. */
export function toPutValues(changes: readonly PendingChange[], draft: DraftState, fields: ReadonlyMap<string, FieldState>): Record<string, unknown> {
  const values: Record<string, unknown> = {};
  for (const c of changes) values[c.key] = c.secret ? (draft.secrets[c.key] ?? '') : fields.get(c.key)?.value;
  return values;
}

/** Display form of a saved value (numbers trimmed of float noise). */
export function formatSettingValue(v: unknown): string {
  if (v === null || v === undefined || v === '') return '—';
  if (typeof v === 'number') return Number.isInteger(v) ? String(v) : String(Number(v.toPrecision(10)));
  return String(v);
}
