import { Alert, Box, Button, Chip, Collapse, FormControlLabel, MenuItem, Stack, Switch, TextField, ToggleButton, ToggleButtonGroup, Tooltip, Typography } from '@mui/material';
import PlayArrowIcon from '@mui/icons-material/PlayArrow';
import TuneIcon from '@mui/icons-material/Tune';
import { useState } from 'react';
import { useAuth } from '@/stores/auth';
import { isoToLocalInput, localInputToIso } from '../helpers';
import type { ScopesDto } from '../api';

export interface ScopeState {
  scope: 'network' | 'substation' | 'feeder';
  substationId: string;
  feederId: string;
  snapshot: 'latest' | 'historical';
  ts: string | null; // ISO UTC
  loadScale: number;
  fallbackLoading: number;
  save: boolean;
  name: string;
}
export const initialScope = (): ScopeState => ({ scope: 'substation', substationId: '', feederId: '', snapshot: 'latest', ts: null, loadScale: 1, fallbackLoading: 0.5, save: false, name: '' });

export const scopeId = (s: ScopeState): string | null => (s.scope === 'substation' ? s.substationId || null : s.scope === 'feeder' ? s.feederId || null : null);

interface Props {
  scopes: ScopesDto | undefined;
  value: ScopeState;
  onChange: (v: ScopeState) => void;
  onRun: () => void;
  running: boolean;
  onLimits: () => void;
  limitsOverridden: boolean;
  runLabel?: string;
  /** hide the "save study" controls (what-if / time-series reuse this bar) */
  hideSave?: boolean;
}

export function ScopeBar({ scopes, value, onChange, onRun, running, onLimits, limitsOverridden, runLabel = 'Run AC load flow', hideSave }: Props) {
  const canRun = useAuth((s) => s.can('loadflow:run'));
  const [adv, setAdv] = useState(false);
  const set = (p: Partial<ScopeState>) => onChange({ ...value, ...p });
  const subs = scopes?.substations ?? [];
  const feeders = value.substationId ? subs.find((s) => s.asset_id === value.substationId)?.feeders ?? [] : scopes?.feeders ?? [];
  const cov = scopes?.telemetry_coverage;
  const need = value.scope === 'substation' ? !value.substationId : value.scope === 'feeder' ? !value.feederId : false;
  const histMissing = value.snapshot === 'historical' && !value.ts;
  return (
    <Box>
      <Stack direction="row" spacing={1.5} useFlexGap flexWrap="wrap" alignItems="center">
        <ToggleButtonGroup exclusive size="small" value={value.scope} onChange={(_, v) => v && set({ scope: v, feederId: v === 'feeder' ? value.feederId : '' })} aria-label="Scope">
          <ToggleButton value="network" disabled={scopes ? !scopes.network_scope_allowed : false}>Entire network</ToggleButton>
          <ToggleButton value="substation">Substation</ToggleButton>
          <ToggleButton value="feeder">Feeder</ToggleButton>
        </ToggleButtonGroup>
        {value.scope !== 'network' && (
          <TextField select size="small" label="Substation" value={value.substationId} onChange={(e) => set({ substationId: e.target.value, feederId: '' })} sx={{ minWidth: 220 }}>
            {value.scope === 'feeder' && <MenuItem value="">All substations</MenuItem>}
            {subs.map((s) => (
              <MenuItem key={s.asset_id} value={s.asset_id}>{s.asset_id} · {s.name.replace(/ \(synthetic\)/, '')}</MenuItem>
            ))}
          </TextField>
        )}
        {value.scope === 'feeder' && (
          <TextField select size="small" label="Feeder" value={value.feederId} onChange={(e) => set({ feederId: e.target.value })} sx={{ minWidth: 190 }}>
            {feeders.map((f) => (
              <MenuItem key={f.asset_id} value={f.asset_id}>{f.asset_id}</MenuItem>
            ))}
          </TextField>
        )}
        <ToggleButtonGroup exclusive size="small" value={value.snapshot} onChange={(_, v) => v && set({ snapshot: v, ts: v === 'latest' ? null : value.ts })} aria-label="Snapshot">
          <ToggleButton value="latest">Latest telemetry</ToggleButton>
          <ToggleButton value="historical">Historical timestamp</ToggleButton>
        </ToggleButtonGroup>
        {value.snapshot === 'historical' && (
          <TextField
            size="small" type="datetime-local" label="Snapshot time (local)" value={isoToLocalInput(value.ts)} onChange={(e) => set({ ts: localInputToIso(e.target.value) })}
            InputLabelProps={{ shrink: true }} inputProps={{ min: isoToLocalInput(cov?.from), max: isoToLocalInput(cov?.to) }} sx={{ width: 215 }}
            helperText={cov?.from ? `data: ${new Date(cov.from).toLocaleString()} → ${new Date(cov.to as string).toLocaleString()}` : undefined}
          />
        )}
        <Tooltip describeChild title={canRun ? '' : 'Requires the loadflow:run permission'}>
          <span>
            <Button variant="contained" startIcon={<PlayArrowIcon />} onClick={onRun} disabled={!canRun || running || need || histMissing}>
              {running ? 'Solving…' : runLabel}
            </Button>
          </span>
        </Tooltip>
        <Button size="small" startIcon={<TuneIcon />} onClick={onLimits} color={limitsOverridden ? 'warning' : 'inherit'}>
          Operating limits{limitsOverridden ? ' (overridden)' : ''}
        </Button>
        <Button size="small" color="inherit" onClick={() => setAdv(!adv)}>{adv ? 'Hide' : 'Model'} options</Button>
      </Stack>
      <Collapse in={adv} unmountOnExit>
        <Stack direction="row" spacing={2} useFlexGap flexWrap="wrap" alignItems="center" sx={{ mt: 1.5 }}>
          <TextField size="small" type="number" label="Load scaling" value={value.loadScale} onChange={(e) => set({ loadScale: Number(e.target.value) || 1 })} inputProps={{ step: 0.05, min: 0.1, max: 5 }} sx={{ width: 130 }}
            helperText="× all measured loads" />
          <TextField size="small" type="number" label="Fallback DT loading" value={value.fallbackLoading} onChange={(e) => set({ fallbackLoading: Number(e.target.value) || 0.5 })} inputProps={{ step: 0.05, min: 0, max: 1.5 }} sx={{ width: 160 }}
            helperText="fraction of kVA when no telemetry" />
          {!hideSave && (
            <>
              <FormControlLabel control={<Switch checked={value.save} onChange={(e) => set({ save: e.target.checked })} />} label="Save as study" />
              <TextField size="small" label="Study name" value={value.name} onChange={(e) => set({ name: e.target.value })} disabled={!value.save} sx={{ minWidth: 240 }} />
            </>
          )}
        </Stack>
      </Collapse>
      {need && <Typography variant="caption" color="warning.main" sx={{ display: 'block', mt: 0.75 }}>Select a {value.scope} to analyse.</Typography>}
      {histMissing && <Typography variant="caption" color="warning.main" sx={{ display: 'block', mt: 0.75 }}>Pick the historical snapshot time.</Typography>}
    </Box>
  );
}

export function RunBanner({ snapshot, scope, fallbacks, timings }: { snapshot: { mode: string; requested_ts: string | null; newest_sample: string | null; dt_loads_measured: number; dt_loads_total: number }; scope: { scope: string; scope_id: string | null }; fallbacks: number; timings?: Record<string, number> }) {
  const when = snapshot.mode === 'historical' ? `historical snapshot ${new Date(snapshot.requested_ts as string).toLocaleString()}` : `latest telemetry (${snapshot.newest_sample ? new Date(snapshot.newest_sample).toLocaleString() : '–'})`;
  return (
    <Alert severity={fallbacks ? 'warning' : 'info'} variant="outlined" sx={{ mb: 2, '& .MuiAlert-message': { width: '100%' } }}>
      <Stack direction="row" spacing={1} useFlexGap flexWrap="wrap" alignItems="center">
        <Typography variant="body2">
          <b>{scope.scope}{scope.scope_id ? ` ${scope.scope_id}` : ''}</b> · {when} · {snapshot.dt_loads_measured}/{snapshot.dt_loads_total} DT loads from measurements
        </Typography>
        {fallbacks > 0 && <Chip size="small" color="warning" label={`${fallbacks} data fallback${fallbacks > 1 ? 's' : ''} — see Assumptions`} />}
        {timings?.total !== undefined && <Chip size="small" variant="outlined" label={`solved in ${Math.round(timings.total)} ms`} />}
      </Stack>
    </Alert>
  );
}
