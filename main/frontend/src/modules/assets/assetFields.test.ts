import { describe, expect, it } from 'vitest';
import { buildPayload, changedFields, fieldsFor, initialValues, validateAsset } from './assetFields';

describe('asset form logic', () => {
  it('requires id, type and type-specific mandatory fields on create', () => {
    const v = initialValues(null, 'distribution_transformer');
    const e = validateAsset({ ...v, asset_id: 'bad id', name: '' }, 'create');
    expect(e.asset_id).toBeTruthy();
    expect(e.name).toMatch(/required/);
    expect(e.rated_kva).toMatch(/required/);
    expect(e.voltage_kv).toMatch(/required/);
  });

  it('accepts a complete DT and rejects out-of-range numbers', () => {
    const v = { ...initialValues(null, 'distribution_transformer'), asset_id: 'DT-9001', name: 'New DT', voltage_kv: '11', rated_kva: '315', lat: '23.0', lon: '72.5' };
    expect(validateAsset(v, 'create')).toEqual({});
    expect(validateAsset({ ...v, rated_kva: '0' }, 'create').rated_kva).toMatch(/≥ 1/);
    expect(validateAsset({ ...v, lat: '95' }, 'create').lat).toMatch(/≤ 90/);
    expect(validateAsset({ ...v, lon: '' }, 'create').lon).toMatch(/together/);
    expect(validateAsset({ ...v, voltage_kv: 'abc' }, 'create').voltage_kv).toMatch(/number/);
  });

  it('does not allow changing id/type on edit and skips create-only fields', () => {
    const v = { ...initialValues({ asset_id: 'CB-1', asset_type: 'circuit_breaker', name: 'CB', voltage_kv: 11, status: 'in_service' }, 'circuit_breaker'), asset_id: '', switch_state: 'bogus' };
    expect(validateAsset(v, 'edit')).toEqual({}); // asset_id not validated on edit, switch_state is create-only
    expect(Object.keys(buildPayload(v, 'edit'))).not.toContain('switch_state');
  });

  it('merges attrs on edit (the API replaces attrs) and clears blanked fields', () => {
    const asset = { asset_id: 'DT-1', asset_type: 'distribution_transformer', name: 'DT', voltage_kv: 11, rated_kva: 200, status: 'in_service', attrs: { ratio: '11/0.42', pfe_kw: 2.2, z_pct: 5.5 } };
    const v = { ...initialValues(asset, 'distribution_transformer'), z_pct: '6', ratio: '' };
    const body = buildPayload(v, 'edit', asset.attrs);
    expect(body.attrs).toEqual({ pfe_kw: 2.2, z_pct: 6 }); // pfe_kw preserved, ratio cleared, z_pct updated
    expect(body.rated_kva).toBe(200);
    expect(body.lat).toBeNull();
  });

  it('omits blank optional fields on create and converts numbers', () => {
    const v = { ...initialValues(null, 'solar_pv'), asset_id: 'SOL-9', name: 'S', voltage_kv: '11', rated_kw: '250' };
    const body = buildPayload(v, 'create');
    expect(body).toMatchObject({ asset_id: 'SOL-9', asset_type: 'solar_pv', rated_kw: 250, voltage_kv: 11, status: 'in_service' });
    expect('rated_kva' in body).toBe(false);
  });

  it('lists what changed', () => {
    const asset = { asset_id: 'DT-1', asset_type: 'distribution_transformer', name: 'DT', voltage_kv: 11, rated_kva: 200, status: 'in_service', attrs: {} };
    expect(changedFields(asset, { ...initialValues(asset, 'distribution_transformer'), rated_kva: '315', name: 'DT renamed' }).sort()).toEqual(['Name', 'Rating']);
  });

  it('has a field set for every asset type', () => {
    ['substation', 'bess', 'consumer', 'lt_feeder', 'capacitor_bank'].forEach((t) => expect(fieldsFor(t).length).toBeGreaterThan(9));
  });
});
