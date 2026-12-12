import { useEffect, useMemo, useState } from 'react'
import { Autocomplete, CircularProgress, TextField, Typography } from '@mui/material'
import { useQueries } from '@tanstack/react-query'
import { get, type Rec } from '../api/client'
import { asItems } from '../lib/format'

export interface AssetOption {
  asset_id: string
  name?: string
  asset_type?: string
  [k: string]: any
}

/**
 * Async asset autocomplete. `types` restricts the asset types (one request per type, merged) — this is how a scenario's
 * `target_types` filters the picker. Empty `types` searches every asset type.
 */
export function AssetPicker({
  label = 'Asset',
  types = [],
  value,
  onChange,
  error,
  helperText,
  disabled,
  extraParams,
  size = 'small',
}: {
  label?: string
  types?: string[]
  value: string | null
  onChange: (id: string | null, option?: AssetOption | null) => void
  error?: boolean
  helperText?: string
  disabled?: boolean
  extraParams?: Rec
  size?: 'small' | 'medium'
}) {
  const [input, setInput] = useState('')
  const [debounced, setDebounced] = useState('')
  useEffect(() => {
    const t = setTimeout(() => setDebounced(input), 250)
    return () => clearTimeout(t)
  }, [input])

  const typeList = types.length ? types : ['']
  const results = useQueries({
    queries: typeList.map((t) => ({
      queryKey: ['asset-picker', t, debounced, extraParams ?? {}],
      queryFn: async () => asItems<AssetOption>(await get('/network/assets', { type: t || undefined, q: debounced || undefined, limit: 50, ...extraParams })),
      staleTime: 20000,
    })),
  })
  const loading = results.some((r) => r.isFetching)
  const options = useMemo(() => {
    const m = new Map<string, AssetOption>()
    for (const r of results) for (const a of r.data ?? []) if (a?.asset_id) m.set(a.asset_id, a)
    if (value && !m.has(value)) m.set(value, { asset_id: value })
    return [...m.values()]
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [results.map((r) => r.dataUpdatedAt).join(','), value])

  const current = options.find((o) => o.asset_id === value) ?? null
  return (
    <Autocomplete
      size={size}
      disabled={disabled}
      options={options}
      value={current}
      loading={loading}
      filterOptions={(x) => x}
      isOptionEqualToValue={(a, b) => a.asset_id === b.asset_id}
      getOptionLabel={(o) => (o.name && o.name !== o.asset_id ? `${o.asset_id} — ${o.name}` : o.asset_id)}
      onInputChange={(_, v, reason) => {
        if (reason === 'input') setInput(v)
      }}
      onChange={(_, v) => onChange(v?.asset_id ?? null, v)}
      renderOption={(props, o) => (
        <li {...props} key={o.asset_id}>
          <div>
            <Typography variant="body2">{o.asset_id}</Typography>
            <Typography variant="caption" color="text.secondary">
              {[o.name, o.asset_type?.replace(/_/g, ' ')].filter(Boolean).join(' · ')}
            </Typography>
          </div>
        </li>
      )}
      renderInput={(p) => (
        <TextField
          {...p}
          label={label}
          error={error}
          helperText={helperText}
          InputProps={{
            ...p.InputProps,
            endAdornment: (
              <>
                {loading ? <CircularProgress size={14} /> : null}
                {p.InputProps.endAdornment}
              </>
            ),
          }}
        />
      )}
    />
  )
}
