import SearchIcon from '@mui/icons-material/Search';
import { Autocomplete, Box, CircularProgress, InputAdornment, TextField, Typography } from '@mui/material';
import { useState } from 'react';
import { assetTypeIcon, assetTypeLabel } from '@/components/AssetLink';
import type { SearchItem } from './api';
import { useGisSearch } from './hooks';

interface Props {
  onPick: (item: SearchItem) => void;
}

/** Typeahead over asset id / name / feeder / substation / locality / consumer (GET /gis/search). */
export function SearchBox({ onPick }: Props) {
  const [text, setText] = useState('');
  const { items, isFetching, pending } = useGisSearch(text);
  return (
    <Autocomplete<SearchItem, false, false, false>
      size="small"
      sx={{ width: { xs: 220, sm: 360 }, bgcolor: 'background.paper', borderRadius: 1 }}
      options={items}
      filterOptions={(x) => x}
      inputValue={text}
      onInputChange={(_, v, reason) => setText(reason === 'reset' ? '' : v)}
      onChange={(_, item) => {
        if (item) {
          onPick(item);
          setText('');
        }
      }}
      value={null}
      blurOnSelect
      clearOnBlur
      getOptionLabel={(o) => o.label}
      isOptionEqualToValue={(a, b) => a.id === b.id && a.kind === b.kind}
      noOptionsText={text.trim() ? (isFetching || pending ? 'Searching…' : 'No matching asset, feeder, substation or locality') : 'Type an asset ID, name, feeder, substation or area'}
      renderOption={(props, o) => {
        const Icon = assetTypeIcon(o.asset_type);
        const { key, ...rest } = props as typeof props & { key: string };
        return (
          <Box component="li" key={key} {...rest} sx={{ display: 'flex', gap: 1.25, alignItems: 'center' }}>
            <Icon fontSize="small" color="action" />
            <Box sx={{ minWidth: 0, flex: 1 }}>
              <Typography variant="body2" noWrap>
                {o.name}
              </Typography>
              <Typography variant="caption" color="text.secondary" noWrap component="div">
                {o.kind === 'org_unit' ? o.label : `${o.id} · ${assetTypeLabel(o.asset_type)}${o.feeder_id ? ` · ${o.feeder_id}` : o.substation_id ? ` · ${o.substation_id}` : ''}`}
              </Typography>
            </Box>
          </Box>
        );
      }}
      renderInput={(params) => (
        <TextField
          {...params}
          placeholder="Search asset, feeder, substation, location…"
          inputProps={{ ...params.inputProps, 'aria-label': 'Search the map' }}
          InputProps={{
            ...params.InputProps,
            startAdornment: (
              <InputAdornment position="start">
                <SearchIcon fontSize="small" />
              </InputAdornment>
            ),
            endAdornment: (
              <>
                {isFetching ? <CircularProgress size={16} /> : null}
                {params.InputProps.endAdornment}
              </>
            ),
          }}
        />
      )}
    />
  );
}
