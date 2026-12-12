import { Alert, Box, Button, Dialog, DialogActions, DialogContent, DialogTitle, MenuItem, TextField, Typography } from '@mui/material';
import { useEffect, useMemo, useState } from 'react';
import { errorMessage } from '@/lib/http';
import { assetTypeLabel } from '@/components';
import { useAssetMutations, useOrgUnits, type AssetItem } from './api';
import { ASSET_TYPES, buildPayload, changedFields, fieldsFor, initialValues, validateAsset, type FieldSpec, type FormValues } from './assetFields';

interface Props {
  open: boolean;
  onClose: () => void;
  /** null = create */
  asset: (Partial<AssetItem> & { asset_id: string; asset_type: string }) | null;
  onSaved?: (assetId: string) => void;
  defaultType?: string;
}

export function AssetFormDialog({ open, onClose, asset, onSaved, defaultType }: Props) {
  const mode = asset ? 'edit' : 'create';
  const [values, setValues] = useState<FormValues>({});
  const [touched, setTouched] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const m = useAssetMutations();
  const orgs = useOrgUnits();
  const subdivisions = useMemo(() => (orgs.data?.items ?? []).filter((o) => o.level === 'subdivision'), [orgs.data]);

  useEffect(() => {
    if (open) {
      setValues(initialValues(asset as any, asset?.asset_type ?? defaultType ?? 'distribution_transformer'));
      setTouched(false);
      setError(null);
    }
  }, [open, asset, defaultType]);

  const errors = touched ? validateAsset(values, mode) : {};
  const busy = m.create.isPending || m.update.isPending;
  const set = (k: string) => (e: React.ChangeEvent<HTMLInputElement>) => setValues((v) => ({ ...v, [k]: e.target.value }));
  const changes = asset ? changedFields(asset as any, values) : [];

  const submit = async () => {
    setTouched(true);
    if (Object.keys(validateAsset(values, mode)).length) return;
    setError(null);
    try {
      if (mode === 'create') {
        const body = buildPayload(values, 'create');
        if (values.org_unit) body.org_unit = values.org_unit;
        await m.create.mutateAsync(body);
        onSaved?.(values.asset_id.trim());
      } else {
        const body = buildPayload(values, 'edit', (asset as any).attrs);
        await m.update.mutateAsync({ id: asset!.asset_id, body });
        onSaved?.(asset!.asset_id);
      }
      onClose();
    } catch (e) {
      setError(errorMessage(e));
    }
  };

  const renderField = (s: FieldSpec) => {
    if (s.createOnly && mode === 'edit') return null;
    const common = { key: s.key, label: `${s.label}${s.unit ? ` (${s.unit})` : ''}`, value: values[s.key] ?? '', onChange: set(s.key), error: !!errors[s.key], helperText: errors[s.key] ?? s.help, size: 'small' as const, required: s.required, fullWidth: true };
    if (s.key === 'org_unit') {
      return (
        <TextField {...common} select>
          <MenuItem value=""><em>— not assigned —</em></MenuItem>
          {subdivisions.map((o) => <MenuItem key={o.unit_id} value={o.unit_id}>{o.name} ({o.unit_id})</MenuItem>)}
        </TextField>
      );
    }
    if (s.kind === 'select') {
      return (
        <TextField {...common} select>
          {!s.required && <MenuItem value=""><em>—</em></MenuItem>}
          {(s.options ?? []).map((o) => <MenuItem key={o} value={o}>{o.replace(/_/g, ' ')}</MenuItem>)}
        </TextField>
      );
    }
    return <TextField {...common} type={s.kind === 'number' ? 'number' : s.kind === 'date' ? 'date' : 'text'} slotProps={{ inputLabel: { shrink: s.kind === 'date' ? true : undefined }, htmlInput: s.kind === 'number' ? { step: 'any', min: s.min, max: s.max } : undefined }} />;
  };

  return (
    <Dialog open={open} onClose={busy ? undefined : onClose} maxWidth="md" fullWidth>
      <DialogTitle>{mode === 'create' ? 'Register new asset' : `Edit ${asset?.asset_id}`}</DialogTitle>
      <DialogContent dividers>
        <Alert severity="info" sx={{ mb: 2 }}>
          <b>Actual network mode.</b> Changes are written to the asset registry, recorded in the asset history and audit trail. Use the SLD editor or What-If studies for sandbox changes.
        </Alert>
        {error && <Alert severity="error" sx={{ mb: 2 }}>{error}</Alert>}
        <Box sx={{ display: 'grid', gap: 2, gridTemplateColumns: { xs: '1fr', sm: '1fr 1fr' } }}>
          <TextField label="Asset ID" value={values.asset_id ?? ''} onChange={set('asset_id')} size="small" disabled={mode === 'edit'} required error={!!errors.asset_id} helperText={errors.asset_id ?? (mode === 'create' ? 'e.g. DT-0201 — permanent, used for connectivity and telemetry' : undefined)} />
          <TextField label="Asset type" value={values.asset_type ?? ''} onChange={(e) => setValues((v) => ({ ...initialValues(null, e.target.value), asset_id: v.asset_id, name: v.name }))} size="small" select disabled={mode === 'edit'} required error={!!errors.asset_type}>
            {ASSET_TYPES.map((t) => <MenuItem key={t} value={t}>{assetTypeLabel(t)}</MenuItem>)}
          </TextField>
          {fieldsFor(values.asset_type).map((s) => <Box key={s.key}>{renderField(s)}</Box>)}
        </Box>
        {mode === 'edit' && changes.length > 0 && (
          <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mt: 2 }}>Will change: {changes.join(', ')}</Typography>
        )}
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose} disabled={busy}>Cancel</Button>
        <Button variant="contained" onClick={submit} disabled={busy || (mode === 'edit' && changes.length === 0)}>
          {busy ? 'Saving…' : mode === 'create' ? 'Register asset' : 'Save changes'}
        </Button>
      </DialogActions>
    </Dialog>
  );
}
