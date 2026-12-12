import { Alert, Button, Dialog, DialogActions, DialogContent, DialogTitle, MenuItem, TextField } from '@mui/material';
import { useEffect, useState } from 'react';
import { errorMessage } from '@/lib/http';
import { useAssetMutations, type Maintenance } from './api';
import { AssetPicker, type PickedAsset } from './AssetPicker';

export const MAINT_KINDS = ['preventive', 'corrective', 'inspection', 'replacement', 'testing'];
export const MAINT_STATUSES = ['planned', 'in_progress', 'completed', 'cancelled'] as const;

interface Props {
  open: boolean;
  onClose: () => void;
  /** fixed asset (from the asset drawer) — otherwise an asset picker is shown */
  assetId?: string;
  record?: Maintenance | null;
}

export function MaintenanceDialog({ open, onClose, assetId, record }: Props) {
  const m = useAssetMutations();
  const [asset, setAsset] = useState<PickedAsset | null>(null);
  const [f, setF] = useState({ kind: 'inspection', status: 'planned', description: '', due_date: '', cost: '', performed_by: '' });
  const [err, setErr] = useState<string | null>(null);
  const [touched, setTouched] = useState(false);

  useEffect(() => {
    if (!open) return;
    setErr(null);
    setTouched(false);
    setAsset(null);
    setF({
      kind: record?.kind ?? 'inspection', status: record?.status ?? 'planned', description: record?.description ?? '',
      due_date: record?.due_date ?? '', cost: record?.cost != null ? String(record.cost) : '', performed_by: record?.performed_by ?? '',
    });
  }, [open, record]);

  const target = assetId ?? record?.asset_id ?? asset?.asset_id;
  const costBad = f.cost !== '' && (!Number.isFinite(Number(f.cost)) || Number(f.cost) < 0);
  const invalid = !target || costBad;
  const set = (k: keyof typeof f) => (e: React.ChangeEvent<HTMLInputElement>) => setF((v) => ({ ...v, [k]: e.target.value }));
  const busy = m.addMaintenance.isPending || m.updateMaintenance.isPending;

  const save = async () => {
    setTouched(true);
    if (invalid) return;
    const body = { kind: f.kind, status: f.status, description: f.description || null, due_date: f.due_date || null, cost: f.cost === '' ? null : Number(f.cost), performed_by: f.performed_by || null };
    try {
      if (record) await m.updateMaintenance.mutateAsync({ id: record.id, body });
      else await m.addMaintenance.mutateAsync({ id: target!, body });
      onClose();
    } catch (e) {
      setErr(errorMessage(e));
    }
  };

  return (
    <Dialog open={open} onClose={busy ? undefined : onClose} maxWidth="sm" fullWidth>
      <DialogTitle>{record ? `Edit maintenance #${record.id}` : 'New maintenance record'}</DialogTitle>
      <DialogContent dividers sx={{ display: 'grid', gap: 2, pt: 2 }}>
        {err && <Alert severity="error">{err}</Alert>}
        {assetId || record ? (
          <TextField size="small" label="Asset" value={assetId ?? record?.asset_id} disabled />
        ) : (
          <AssetPicker label="Asset" value={asset} onChange={setAsset} required error={touched && !asset ? 'Choose the asset the work applies to' : undefined} />
        )}
        <TextField size="small" select label="Kind" value={f.kind} onChange={set('kind')}>
          {MAINT_KINDS.map((k) => <MenuItem key={k} value={k}>{k}</MenuItem>)}
        </TextField>
        <TextField size="small" select label="Status" value={f.status} onChange={set('status')}>
          {MAINT_STATUSES.map((k) => <MenuItem key={k} value={k}>{k.replace('_', ' ')}</MenuItem>)}
        </TextField>
        <TextField size="small" type="date" label="Due date" value={f.due_date} onChange={set('due_date')} slotProps={{ inputLabel: { shrink: true } }} />
        <TextField size="small" label="Description" value={f.description} onChange={set('description')} multiline minRows={2} />
        <TextField size="small" label="Performed by / crew" value={f.performed_by} onChange={set('performed_by')} />
        <TextField size="small" label="Cost" type="number" value={f.cost} onChange={set('cost')} error={costBad} helperText={costBad ? 'Enter a non-negative number' : undefined} />
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose} disabled={busy}>Cancel</Button>
        <Button variant="contained" onClick={save} disabled={busy}>{busy ? 'Saving…' : 'Save'}</Button>
      </DialogActions>
    </Dialog>
  );
}
