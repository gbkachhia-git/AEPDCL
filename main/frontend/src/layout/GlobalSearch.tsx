import { Autocomplete, Box, InputAdornment, TextField, Typography } from '@mui/material';
import SearchIcon from '@mui/icons-material/Search';
import { useQuery } from '@tanstack/react-query';
import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { assetTypeIcon, assetTypeLabel, type AssetRef } from '@/components/AssetLink';
import { api } from '@/lib/http';

/** One row of `GET /assets/search` -> `{items:[...], query}`. Consumer hits carry `kind:'consumer'`; their `asset_id` is the meter/DT to open. */
interface AssetHit extends AssetRef {
  kind?: 'asset' | 'consumer';
  id?: string;
  feeder_id?: string | null;
  substation_id?: string | null;
}

function useDebounced<T>(value: T, ms: number): T {
  const [v, setV] = useState(value);
  useEffect(() => {
    const t = setTimeout(() => setV(value), ms);
    return () => clearTimeout(t);
  }, [value, ms]);
  return v;
}

/** Global asset search (GET /assets/search?q=&limit=) with typeahead; selecting a hit deep-links to /assets/:asset_id. */
export function GlobalSearch() {
  const navigate = useNavigate();
  const [input, setInput] = useState('');
  const q = useDebounced(input.trim(), 250);
  const enabled = q.length >= 2;

  const { data = [], isFetching, isError } = useQuery({
    queryKey: ['global-search', q],
    enabled,
    staleTime: 15_000,
    retry: false,
    queryFn: async ({ signal }) => {
      const r = await api.get('/assets/search', { params: { q, limit: 8 }, signal });
      const items = Array.isArray(r.data) ? r.data : r.data?.items;
      return (Array.isArray(items) ? items : []).filter((h: AssetHit) => h && h.asset_id) as AssetHit[];
    },
  });

  return (
    <Autocomplete<AssetHit, false, true, false>
      size="small"
      forcePopupIcon={false}
      sx={{ width: { xs: '100%', sm: 380 }, maxWidth: '100%' }}
      options={enabled ? data : []}
      loading={enabled && isFetching}
      value={null as unknown as AssetHit}
      blurOnSelect
      clearOnBlur
      inputValue={input}
      onInputChange={(_, v, reason) => setInput(reason === 'reset' ? '' : v)}
      filterOptions={(x) => x}
      getOptionLabel={(o) => (typeof o === 'string' ? o : o.asset_id)}
      isOptionEqualToValue={(a, b) => a.asset_id === b.asset_id && a.kind === b.kind && a.id === b.id}
      onChange={(_, hit) => hit && navigate(`/assets/${encodeURIComponent(hit.asset_id)}`)}
      noOptionsText={!enabled ? 'Type at least 2 characters' : isError ? 'Search is unavailable right now' : 'No assets found'}
      renderOption={(props, o) => {
        const Icon = assetTypeIcon(o.asset_type);
        const { key, ...rest } = props as typeof props & { key: string };
        return (
          <Box component="li" key={key} {...rest} sx={{ display: 'flex', gap: 1.25, alignItems: 'center' }}>
            <Icon sx={{ fontSize: 18, color: 'text.secondary' }} />
            <Box sx={{ minWidth: 0 }}>
              <Typography variant="body2" className="mono" sx={{ fontWeight: 600 }}>
                {o.kind === 'consumer' ? (o.id ?? o.asset_id) : o.asset_id}
              </Typography>
              <Typography variant="caption" color="text.secondary" noWrap>
                {o.kind === 'consumer'
                  ? [o.name, `Consumer → ${o.asset_id}`].filter(Boolean).join(' · ')
                  : [o.name, assetTypeLabel(o.asset_type)].filter(Boolean).join(' · ')}
              </Typography>
            </Box>
          </Box>
        );
      }}
      renderInput={(params) => (
        <TextField
          {...params}
          placeholder="Search assets: ID, name, feeder, substation…"
          inputProps={{ ...params.inputProps, 'aria-label': 'Search assets' }}
          InputProps={{
            ...params.InputProps,
            startAdornment: (
              <InputAdornment position="start">
                <SearchIcon sx={{ fontSize: 18 }} />
              </InputAdornment>
            ),
          }}
        />
      )}
    />
  );
}
