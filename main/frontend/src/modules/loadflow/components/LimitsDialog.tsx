import { Alert, Box, Button, Dialog, DialogActions, DialogContent, DialogTitle, TextField, Typography } from '@mui/material';
import { useEffect, useState } from 'react';
import type { LimitsDto } from '../api';

type K = 'voltage_warning_low' | 'voltage_normal_low' | 'voltage_normal_high' | 'voltage_warning_high' | 'loading_normal_max' | 'loading_warning_max' | 'loading_high_max';
const FIELDS: { key: K; label: string; step: number; unit: string }[] = [
  { key: 'voltage_warning_low', label: 'Critical below (pu)', step: 0.005, unit: 'pu' },
  { key: 'voltage_normal_low', label: 'Normal from (pu)', step: 0.005, unit: 'pu' },
  { key: 'voltage_normal_high', label: 'Normal up to (pu)', step: 0.005, unit: 'pu' },
  { key: 'voltage_warning_high', label: 'Critical above (pu)', step: 0.005, unit: 'pu' },
  { key: 'loading_normal_max', label: 'Warning from (%)', step: 1, unit: '%' },
  { key: 'loading_warning_max', label: 'High from (%)', step: 1, unit: '%' },
  { key: 'loading_high_max', label: 'Overloaded above (%)', step: 1, unit: '%' },
];

/** Per-run override of the operating limits. Defaults come from the admin-configurable app settings; this never changes them. */
export function LimitsDialog({ open, onClose, defaults, value, onApply }: { open: boolean; onClose: () => void; defaults: LimitsDto | undefined; value: Partial<Record<K, number>>; onApply: (v: Partial<Record<K, number>>) => void }) {
  const [draft, setDraft] = useState<Partial<Record<K, number>>>(value);
  useEffect(() => { if (open) setDraft(value); }, [open, value]);
  if (!defaults) return null;
  const cur = (k: K) => (draft[k] ?? (defaults[k] as number));
  const err =
    !(cur('voltage_warning_low') < cur('voltage_normal_low') && cur('voltage_normal_low') < cur('voltage_normal_high') && cur('voltage_normal_high') < cur('voltage_warning_high'))
      ? 'Voltage limits must be strictly increasing: critical-low < normal-low < normal-high < critical-high.'
      : !(cur('loading_normal_max') < cur('loading_warning_max') && cur('loading_warning_max') < cur('loading_high_max'))
        ? 'Loading limits must be strictly increasing: warning < high < overloaded.'
        : '';
  return (
    <Dialog open={open} onClose={onClose} maxWidth="sm" fullWidth>
      <DialogTitle>Operating limits for this run</DialogTitle>
      <DialogContent>
        <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>
          Defaults are the organisation-wide thresholds (Admin → Configuration). Changes here apply to <b>this analysis only</b> and are recorded with the study.
        </Typography>
        <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', sm: '1fr 1fr' }, gap: 2 }}>
          {FIELDS.map((f) => (
            <TextField key={f.key} size="small" type="number" label={f.label} value={cur(f.key)} inputProps={{ step: f.step }}
              onChange={(e) => setDraft({ ...draft, [f.key]: Number(e.target.value) })} helperText={`default ${defaults[f.key] as number}`} />
          ))}
        </Box>
        {err && <Alert severity="error" sx={{ mt: 2 }}>{err}</Alert>}
      </DialogContent>
      <DialogActions>
        <Button onClick={() => { setDraft({}); onApply({}); onClose(); }} color="inherit">Reset to defaults</Button>
        <Box sx={{ flex: 1 }} />
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="contained" disabled={!!err} onClick={() => {
          const diff: Partial<Record<K, number>> = {};
          FIELDS.forEach((f) => { if (draft[f.key] !== undefined && draft[f.key] !== defaults[f.key]) diff[f.key] = draft[f.key]; });
          onApply(diff);
          onClose();
        }}>Apply</Button>
      </DialogActions>
    </Dialog>
  );
}
export type LimitsOverride = Partial<Record<K, number>>;
