import { Alert, Autocomplete, Box, Button, Checkbox, Chip, FormControlLabel, IconButton, List, ListItem, ListItemText, MenuItem, Stack, TextField, Tooltip, Typography } from '@mui/material';
import AddIcon from '@mui/icons-material/Add';
import DeleteOutlineIcon from '@mui/icons-material/DeleteOutline';
import { useEffect, useMemo, useState } from 'react';
import { describeMod } from '../../loadflow/helpers';
import { Pane } from '../../loadflow/components/ResultTabs';
import type { CatalogDto, CatEl, Mod, OpDef, ParamDef } from '../api';
import { buildMod, defaultsFor, elementKind, isElementParam, missingRequired } from '../helpers';

const PRESETS: { label: string; mod: Mod }[] = [
  { label: 'Load +20 %', mod: { op: 'scale_load', target: 'all', factor: 1.2 } },
  { label: 'Load +50 % (stress)', mod: { op: 'scale_load', target: 'all', factor: 1.5 } },
  { label: 'Load −15 %', mod: { op: 'scale_load', target: 'all', factor: 0.85 } },
];

function ParamField({ p, value, onChange, catalog }: { p: ParamDef; value: unknown; onChange: (v: unknown) => void; catalog: CatalogDto | undefined }) {
  if (isElementParam(p)) {
    const kind = elementKind(p) as keyof CatalogDto['elements'];
    const opts: CatEl[] = catalog?.elements[kind] ?? [];
    const sel = opts.find((o) => o.id === value) ?? null;
    return (
      <Autocomplete size="small" options={opts} value={sel} onChange={(_, o) => onChange(o?.id ?? '')} isOptionEqualToValue={(a, b) => a.id === b.id}
        getOptionLabel={(o) => `${o.id}${o.vn_kv ? ` · ${o.vn_kv} kV` : ''}${o.kind ? ` · ${o.kind}` : ''}${o.closed !== undefined ? (o.closed ? ' · closed' : ' · OPEN') : ''}`}
        renderInput={(params) => <TextField {...params} label={p.label} required />} />
    );
  }
  if (p.type === 'target') {
    const opts = ['all', ...(catalog?.elements.feeder ?? []).map((f) => f.id), ...(catalog?.elements.load ?? []).map((l) => l.id)];
    return <Autocomplete freeSolo size="small" options={opts} value={String(value ?? 'all')} onInputChange={(_, v) => onChange(v)} renderInput={(params) => <TextField {...params} label={p.label} helperText="all · feeder · or a specific load" />} />;
  }
  if (p.type === 'boolean') return <FormControlLabel control={<Checkbox checked={Boolean(value)} onChange={(e) => onChange(e.target.checked)} />} label={p.label} />;
  if (p.type === 'select') return <TextField select size="small" label={p.label} value={String(value ?? '')} onChange={(e) => onChange(e.target.value)}>{(p.options ?? []).map((o) => <MenuItem key={o} value={o}>{o}</MenuItem>)}</TextField>;
  return <TextField size="small" label={p.label} type={p.type === 'number' ? 'number' : 'text'} value={value ?? ''} onChange={(e) => onChange(e.target.value)} inputProps={p.type === 'number' ? { step: 'any', min: p.min, max: p.max } : undefined} helperText={p.help} />;
}

export function Builder({ catalog, loading, mods, onChange }: { catalog: CatalogDto | undefined; loading: boolean; mods: Mod[]; onChange: (m: Mod[]) => void }) {
  const ops = catalog?.ops ?? [];
  const [opKey, setOpKey] = useState('scale_load');
  const op: OpDef | undefined = ops.find((o) => o.op === opKey) ?? ops[0];
  const [values, setValues] = useState<Record<string, unknown>>({});
  useEffect(() => { if (op) setValues(defaultsFor(op)); }, [opKey, op?.op]); // eslint-disable-line react-hooks/exhaustive-deps
  const groups = useMemo(() => Array.from(new Set(ops.map((o) => o.group))), [ops]);
  const missing = op ? missingRequired(op, values) : [];
  return (
    <Pane title="Scenario builder" sub="edits are applied to a sandbox copy of the network — nothing here changes the actual network">
      <Stack spacing={1.5}>
        <Stack direction="row" spacing={0.75} useFlexGap flexWrap="wrap">
          {PRESETS.map((p) => <Chip key={p.label} size="small" clickable variant="outlined" label={p.label} onClick={() => onChange([...mods, p.mod])} />)}
        </Stack>
        <TextField select size="small" label="Operation" value={op?.op ?? ''} onChange={(e) => setOpKey(e.target.value)} disabled={loading || !ops.length}>
          {groups.flatMap((g) => [<MenuItem key={`g-${g}`} disabled sx={{ opacity: 1, fontWeight: 700, fontSize: '0.72rem', textTransform: 'uppercase' }}>{g}</MenuItem>, ...ops.filter((o) => o.group === g).map((o) => <MenuItem key={o.op} value={o.op} sx={{ pl: 3 }}>{o.label}</MenuItem>)])}
        </TextField>
        {op?.params.map((p) => <Box key={p.key}><ParamField p={p} value={values[p.key]} onChange={(v) => setValues({ ...values, [p.key]: v })} catalog={catalog} /></Box>)}
        <Button variant="outlined" startIcon={<AddIcon />} disabled={!op || missing.length > 0} onClick={() => op && onChange([...mods, buildMod(op, values)])}>
          Add modification{missing.length ? ` (needs: ${missing.join(', ')})` : ''}
        </Button>
        <Typography variant="subtitle2" sx={{ pt: 1 }}>Scenario edits ({mods.length})</Typography>
        {mods.length === 0 ? <Alert severity="info" variant="outlined">No edits yet — add one above or pick a quick scenario. The baseline is the current network at the chosen snapshot.</Alert> : (
          <List dense disablePadding sx={{ border: 1, borderColor: 'divider', borderRadius: 1 }}>
            {mods.map((m, i) => (
              <ListItem key={i} divider={i < mods.length - 1} secondaryAction={<Tooltip title="Remove"><IconButton size="small" aria-label={`Remove modification ${i + 1}`} onClick={() => onChange(mods.filter((_, j) => j !== i))}><DeleteOutlineIcon fontSize="small" /></IconButton></Tooltip>}>
                <ListItemText primary={describeMod(m)} primaryTypographyProps={{ variant: 'body2', className: 'mono', sx: { wordBreak: 'break-word', pr: 3 } }} secondary={ops.find((o) => o.op === m.op)?.label} />
              </ListItem>
            ))}
          </List>
        )}
        {mods.length > 0 && <Button size="small" color="inherit" onClick={() => onChange([])}>Clear all edits</Button>}
      </Stack>
    </Pane>
  );
}
