/** Pure form logic for creating / editing assets: type-specific fields, validation, API payload. (Unit-tested.) */

export const ASSET_TYPES = [
  'substation', 'grid_source', 'power_transformer', 'busbar', 'circuit_breaker', 'isolator', 'feeder', 'distribution_transformer', 'switch',
  'smart_meter', 'consumer', 'capacitor_bank', 'solar_pv', 'wind', 'bess', 'other_der', 'lt_feeder',
] as const;
export const STATUSES = ['in_service', 'out_of_service', 'standby', 'proposed', 'existing'] as const;
export const CONNECTION_TYPES = ['feeds', 'switch', 'tie', 'busbar', 'lt', 'der'] as const;
export const SWITCH_TYPES = ['circuit_breaker', 'isolator', 'switch'];
export const ID_PATTERN = /^[A-Za-z0-9][A-Za-z0-9_.:-]{1,63}$/;

export interface FieldSpec {
  key: string;
  label: string;
  kind: 'text' | 'number' | 'select' | 'date';
  /** `col` = API column, `attrs` = stored inside the free-form attrs object */
  where: 'col' | 'attrs';
  unit?: string;
  min?: number;
  max?: number;
  options?: readonly string[];
  required?: boolean;
  help?: string;
  createOnly?: boolean;
}

const f = (key: string, label: string, over: Partial<FieldSpec> = {}): FieldSpec => ({ key, label, kind: 'number', where: 'col', ...over });

export const COMMON_FIELDS: FieldSpec[] = [
  f('name', 'Name', { kind: 'text', required: true }),
  f('status', 'Status', { kind: 'select', options: STATUSES, required: true }),
  f('org_unit', 'Org unit (sub-division)', { kind: 'select', help: 'Position in DISCOM → region → zone → circle → division → sub-division' }),
  f('substation_id', 'Substation ID', { kind: 'text', help: 'asset_id of the supplying substation' }),
  f('feeder_id', 'Feeder ID', { kind: 'text', help: 'asset_id of the feeder it belongs to' }),
  f('parent_asset_id', 'Immediate upstream asset', { kind: 'text', help: 'asset_id; connectivity is managed separately in the Connectivity tab' }),
  f('lat', 'Latitude', { min: -90, max: 90, unit: '°' }),
  f('lon', 'Longitude', { min: -180, max: 180, unit: '°' }),
  f('commissioned_on', 'Commissioned on', { kind: 'date' }),
];

const kv = f('voltage_kv', 'Voltage level', { unit: 'kV', min: 0, required: true });
export const TYPE_FIELDS: Record<string, FieldSpec[]> = {
  substation: [kv, f('rated_kva', 'Installed capacity', { unit: 'kVA', min: 0 })],
  grid_source: [kv, f('short_circuit_mva', 'Short-circuit level', { where: 'attrs', unit: 'MVA', min: 0 })],
  power_transformer: [kv, f('rated_kva', 'Rating', { unit: 'kVA', min: 1, required: true }), f('hv_kv', 'HV side', { where: 'attrs', unit: 'kV', min: 0 }), f('lv_kv', 'LV side', { where: 'attrs', unit: 'kV', min: 0 }),
    f('z_pct', 'Impedance', { where: 'attrs', unit: '%', min: 0, max: 30 }), f('vector_group', 'Vector group', { where: 'attrs', kind: 'text' })],
  busbar: [kv],
  circuit_breaker: [kv, f('rated_a', 'Rated current', { unit: 'A', min: 0 }), f('switch_state', 'Initial state', { kind: 'select', options: ['closed', 'open'], createOnly: true })],
  isolator: [kv, f('rated_a', 'Rated current', { unit: 'A', min: 0 }), f('switch_state', 'Initial state', { kind: 'select', options: ['closed', 'open'], createOnly: true })],
  switch: [kv, f('rated_a', 'Rated current', { unit: 'A', min: 0 }), f('switch_state', 'Initial state', { kind: 'select', options: ['closed', 'open'], createOnly: true })],
  feeder: [kv, f('rated_a', 'Rated current', { unit: 'A', min: 0 }), f('conductor', 'Conductor', { where: 'attrs', kind: 'text' }), f('length_km', 'Length', { where: 'attrs', unit: 'km', min: 0 })],
  distribution_transformer: [kv, f('rated_kva', 'Rating', { unit: 'kVA', min: 1, required: true }), f('ratio', 'Ratio', { where: 'attrs', kind: 'text' }), f('z_pct', 'Impedance', { where: 'attrs', unit: '%', min: 0, max: 30 })],
  smart_meter: [f('voltage_kv', 'Voltage level', { unit: 'kV', min: 0 }), f('phases', 'Phases', { min: 1, max: 3 }), f('meter_make', 'Make / model', { where: 'attrs', kind: 'text' })],
  consumer: [f('category', 'Category', { where: 'attrs', kind: 'select', options: ['residential', 'commercial', 'industrial', 'agricultural'] }),
    f('connected_load_kw', 'Connected load', { where: 'attrs', unit: 'kW', min: 0 })],
  capacitor_bank: [kv, f('rated_kvar', 'Rating', { where: 'attrs', unit: 'kVAr', min: 0, required: true }), f('steps', 'Steps', { where: 'attrs', min: 1 })],
  solar_pv: [kv, f('rated_kw', 'Rated power', { unit: 'kW', min: 0, required: true }), f('rated_kva', 'Inverter rating', { unit: 'kVA', min: 0 })],
  wind: [kv, f('rated_kw', 'Rated power', { unit: 'kW', min: 0, required: true }), f('rated_kva', 'Generator rating', { unit: 'kVA', min: 0 })],
  bess: [kv, f('rated_kw', 'Rated power', { unit: 'kW', min: 0, required: true }), f('rated_kva', 'Inverter rating', { unit: 'kVA', min: 0 }), f('capacity_kwh', 'Energy capacity', { where: 'attrs', unit: 'kWh', min: 0 })],
  other_der: [kv, f('rated_kw', 'Rated power', { unit: 'kW', min: 0, required: true })],
  lt_feeder: [f('voltage_kv', 'Voltage level', { unit: 'kV', min: 0 }), f('length_km', 'Length', { where: 'attrs', unit: 'km', min: 0 })],
};

export const fieldsFor = (type: string | null | undefined): FieldSpec[] => [...COMMON_FIELDS, ...(type ? TYPE_FIELDS[type] ?? [] : [])];

export type FormValues = Record<string, string>;

/** Form strings from an existing asset (or blanks for create). */
export function initialValues(asset: Record<string, any> | null, type: string): FormValues {
  const v: FormValues = { asset_id: asset?.asset_id ?? '', asset_type: asset?.asset_type ?? type };
  for (const s of fieldsFor(asset?.asset_type ?? type)) {
    const raw = s.where === 'attrs' ? asset?.attrs?.[s.key] : asset?.[s.key];
    v[s.key] = raw === null || raw === undefined ? (s.key === 'status' ? 'in_service' : '') : String(raw);
  }
  return v;
}

/** Field → message; empty when valid. */
export function validateAsset(values: FormValues, mode: 'create' | 'edit'): Record<string, string> {
  const err: Record<string, string> = {};
  const type = values.asset_type;
  if (mode === 'create') {
    if (!type || !(ASSET_TYPES as readonly string[]).includes(type)) err.asset_type = 'Choose an asset type';
    if (!ID_PATTERN.test(values.asset_id ?? '')) err.asset_id = 'Use 2–64 letters, digits and . _ : - (no spaces or "/")';
  }
  for (const s of fieldsFor(type)) {
    if (s.createOnly && mode === 'edit') continue;
    const raw = (values[s.key] ?? '').trim();
    if (!raw) {
      if (s.required) err[s.key] = `${s.label} is required`;
      continue;
    }
    if (s.kind === 'number') {
      const n = Number(raw);
      if (!Number.isFinite(n)) err[s.key] = 'Enter a number';
      else if (s.min !== undefined && n < s.min) err[s.key] = `Must be ≥ ${s.min}`;
      else if (s.max !== undefined && n > s.max) err[s.key] = `Must be ≤ ${s.max}`;
    } else if (s.kind === 'date' && Number.isNaN(Date.parse(raw))) err[s.key] = 'Enter a valid date';
    else if (s.kind === 'select' && s.options && !s.options.includes(raw)) err[s.key] = 'Choose one of the listed values';
  }
  const lat = (values.lat ?? '').trim();
  const lon = (values.lon ?? '').trim();
  if ((lat && !lon) || (!lat && lon)) err[lat ? 'lon' : 'lat'] = 'Latitude and longitude go together';
  return err;
}

/**
 * API body. Blank optional fields are sent as null on edit (so they can be cleared) and omitted on create.
 * `attrs` is REPLACED by the API, so on edit the existing attrs are merged with the form's attrs fields.
 */
export function buildPayload(values: FormValues, mode: 'create' | 'edit', existingAttrs?: Record<string, any> | null): Record<string, any> {
  const body: Record<string, any> = {};
  const attrs: Record<string, any> = { ...(mode === 'edit' ? existingAttrs ?? {} : {}) };
  if (mode === 'create') {
    body.asset_id = values.asset_id.trim();
    body.asset_type = values.asset_type;
  }
  for (const s of fieldsFor(values.asset_type)) {
    if (s.createOnly && mode === 'edit') continue;
    const raw = (values[s.key] ?? '').trim();
    const val: any = raw === '' ? null : s.kind === 'number' ? Number(raw) : raw;
    if (s.where === 'attrs') {
      if (val === null) delete attrs[s.key];
      else attrs[s.key] = val;
    } else if (val !== null || mode === 'edit') body[s.key] = val;
  }
  if (Object.keys(attrs).length || mode === 'edit') body.attrs = attrs;
  return body;
}

/** Fields that changed between the asset and the form (for the confirmation summary). */
export function changedFields(before: Record<string, any>, values: FormValues): string[] {
  return fieldsFor(values.asset_type)
    .filter((s) => !s.createOnly)
    .filter((s) => String((s.where === 'attrs' ? before.attrs?.[s.key] : before[s.key]) ?? '') !== (values[s.key] ?? '').trim())
    .map((s) => s.label);
}
