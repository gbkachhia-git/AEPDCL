import { Autocomplete, CircularProgress, TextField } from '@mui/material';
import { useEffect, useState } from 'react';
import { api } from '@/lib/http';

export interface PickedAsset {
  asset_id: string;
  asset_type: string;
  name: string;
}

interface Props {
  label: string;
  value: PickedAsset | null;
  onChange: (a: PickedAsset | null) => void;
  /** comma separated asset types to restrict the search */
  types?: string;
  excludeId?: string;
  required?: boolean;
  error?: string;
}

/** Type-ahead asset search (GET /assets/search) — used wherever a form needs another asset (connect, maintenance). */
export function AssetPicker({ label, value, onChange, types, excludeId, required, error }: Props) {
  const [input, setInput] = useState('');
  const [options, setOptions] = useState<PickedAsset[]>([]);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (input.trim().length < 2) {
      setOptions([]);
      return;
    }
    let cancelled = false;
    setBusy(true);
    const t = setTimeout(() => {
      api
        .get('/assets/search', { params: { q: input.trim(), limit: 15, ...(types ? { type: types } : {}) } })
        .then((r) => {
          if (!cancelled) setOptions((r.data.items as any[]).filter((a) => a.kind === 'asset' && a.asset_id !== excludeId));
        })
        .catch(() => !cancelled && setOptions([]))
        .finally(() => !cancelled && setBusy(false));
    }, 250);
    return () => {
      cancelled = true;
      clearTimeout(t);
    };
  }, [input, types, excludeId]);

  return (
    <Autocomplete
      size="small"
      options={options}
      value={value}
      loading={busy}
      filterOptions={(o) => o}
      isOptionEqualToValue={(a, b) => a.asset_id === b.asset_id}
      getOptionLabel={(a) => `${a.asset_id} — ${a.name ?? ''}`}
      onChange={(_, v) => onChange(v)}
      onInputChange={(_, v) => setInput(v)}
      noOptionsText={input.trim().length < 2 ? 'Type at least 2 characters' : 'No matching assets'}
      renderInput={(p) => (
        <TextField
          {...p}
          label={label}
          required={required}
          error={!!error}
          helperText={error}
          slotProps={{ input: { ...p.InputProps, endAdornment: <>{busy ? <CircularProgress size={16} /> : null}{p.InputProps.endAdornment}</> } }}
        />
      )}
    />
  );
}
