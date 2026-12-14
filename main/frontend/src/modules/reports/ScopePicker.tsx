import { Autocomplete, TextField } from '@mui/material';
import { useEffect, useMemo, useState } from 'react';
import { useApiQuery } from '@/hooks/useApi';
import { SCOPE_LABELS } from './helpers';

interface Opt {
  id: string;
  label: string;
}

const ORG_LEVELS = ['region', 'zone', 'circle', 'division', 'subdivision'];

/** Picks the id for a non-network scope: org units (region…sub-division), substations, feeders, or a searchable single asset. */
export function ScopePicker({ scopeType, value, onChange }: { scopeType: string; value: string | null; onChange: (id: string | null) => void }) {
  const [q, setQ] = useState('');
  const [dq, setDq] = useState('');
  useEffect(() => {
    const t = setTimeout(() => setDq(q), 250);
    return () => clearTimeout(t);
  }, [q]);

  const isOrg = ORG_LEVELS.includes(scopeType);
  const org = useApiQuery<{ items: { unit_id: string; name: string }[] }>('/org-units', { level: scopeType }, { enabled: isOrg });
  const typed = scopeType === 'substation' || scopeType === 'feeder';
  const list = useApiQuery<{ items: { asset_id: string; name: string }[] }>('/assets', { type: scopeType, page_size: 500 }, { enabled: typed });
  const search = useApiQuery<{ items: { asset_id: string; name: string }[] }>('/assets', { q: dq, page_size: 25 }, { enabled: scopeType === 'asset' && dq.length >= 2 });

  const options: Opt[] = useMemo(() => {
    if (isOrg) return (org.data?.items ?? []).map((u) => ({ id: u.unit_id, label: `${u.name} (${u.unit_id})` }));
    if (typed) return (list.data?.items ?? []).map((a) => ({ id: a.asset_id, label: `${a.asset_id} · ${a.name}` }));
    return (search.data?.items ?? []).map((a) => ({ id: a.asset_id, label: `${a.asset_id} · ${a.name}` }));
  }, [isOrg, typed, org.data, list.data, search.data]);
  const loading = org.isFetching || list.isFetching || search.isFetching;
  const current = options.find((o) => o.id === value) ?? (value ? { id: value, label: value } : null);

  return (
    <Autocomplete<Opt>
      size="small"
      sx={{ minWidth: 260 }}
      options={options}
      value={current}
      loading={loading}
      isOptionEqualToValue={(a, b) => a.id === b.id}
      onChange={(_, v) => onChange(v?.id ?? null)}
      onInputChange={(_, v, reason) => scopeType === 'asset' && reason === 'input' && setQ(v)}
      filterOptions={scopeType === 'asset' ? (x) => x : undefined}
      noOptionsText={scopeType === 'asset' ? 'Type at least 2 characters to search' : `No ${(SCOPE_LABELS[scopeType] ?? scopeType).toLowerCase()}s available in your data scope`}
      renderInput={(p) => <TextField {...p} label={SCOPE_LABELS[scopeType] ?? scopeType} placeholder={scopeType === 'asset' ? 'Search by id or name' : 'Select'} />}
    />
  );
}
