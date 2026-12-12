import { Alert, Box, Button, Chip, Menu, MenuItem, Stack, TextField, ToggleButton, ToggleButtonGroup, Autocomplete } from '@mui/material';
import Grid from '@mui/material/Grid2';
import DownloadIcon from '@mui/icons-material/Download';
import PlayArrowIcon from '@mui/icons-material/PlayArrow';
import { useEffect, useMemo, useState } from 'react';
import { DataClassBadge } from '@/components/DataClassBadge';
import { EChart } from '@/components/EChart';
import { ErrorState, LoadingState } from '@/components/States';
import { errorMessage } from '@/lib/http';
import { useAuth } from '@/stores/auth';
import { downloadFile, useTimeseries, type LimitsDto, type ScopesDto, type TimeseriesDto } from '../api';
import { isoToLocalInput, localInputToIso, seriesLineOption, timeseriesVoltageOption } from '../helpers';
import { Pane } from './ResultTabs';
import { scopeId, type ScopeState } from './ScopeBar';

export function TimeSeriesTab({ scope, scopes, limitsOverride, initial }: { scope: ScopeState; scopes: ScopesDto | undefined; limitsOverride: Record<string, number>; initial?: TimeseriesDto | null }) {
  const canRun = useAuth((s) => s.can('loadflow:run'));
  const cov = scopes?.telemetry_coverage;
  const [from, setFrom] = useState<string | null>(null);
  const [to, setTo] = useState<string | null>(null);
  const [step, setStep] = useState(60);
  const [mode, setMode] = useState<'measured' | 'fast'>('measured');
  const [busSel, setBusSel] = useState<string[]>([]);
  const [trafoSel, setTrafoSel] = useState<string[]>([]);
  const [menu, setMenu] = useState<HTMLElement | null>(null);
  const mut = useTimeseries();
  const data = mut.data ?? initial ?? null;
  useEffect(() => {
    if (cov?.to && !to) {
      const end = new Date(cov.to);
      end.setMinutes(0, 0, 0);
      const start = new Date(Math.max(new Date(cov.from ?? cov.to).getTime(), end.getTime() - 24 * 3600_000));
      setTo(end.toISOString());
      setFrom(start.toISOString());
    }
  }, [cov, to]);
  const lim = (data?.limits ?? scopes?.limits) as LimitsDto | undefined;
  const sid = scopeId(scope);
  const need = scope.scope !== 'network' && !sid;
  const run = () => from && to && mut.mutate({ scope: scope.scope, scope_id: sid, from, to, step_min: step, mode, save: true, limits: limitsOverride });

  const buses = useMemo(() => Object.keys(data?.bus_vm_pu ?? {}), [data]);
  const trafos = useMemo(() => Object.keys(data?.trafo_loading_pct ?? {}), [data]);
  useEffect(() => {
    if (data) {
      setBusSel(buses.filter((b) => b.startsWith('BUS-') && !b.endsWith('-33')).slice(0, 3));
      setTrafoSel(trafos.filter((t) => t.startsWith('PTR')).slice(0, 4));
    }
  }, [data]); // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <Stack spacing={2}>
      <Pane title="Time-series load flow" sub="a real AC load flow at every step; measured mode rebuilds each step from that step's telemetry (loads, slack voltage, tap positions)" action={<DataClassBadge dataClass="calculated" compact />}>
        <Stack direction="row" spacing={1.5} useFlexGap flexWrap="wrap" alignItems="center">
          <TextField size="small" type="datetime-local" label="From (local)" value={isoToLocalInput(from)} onChange={(e) => setFrom(localInputToIso(e.target.value))} InputLabelProps={{ shrink: true }} sx={{ width: 215 }} />
          <TextField size="small" type="datetime-local" label="To (local)" value={isoToLocalInput(to)} onChange={(e) => setTo(localInputToIso(e.target.value))} InputLabelProps={{ shrink: true }} sx={{ width: 215 }} />
          <TextField select size="small" label="Step" value={step} onChange={(e) => setStep(Number(e.target.value))} sx={{ width: 110 }}>
            {[15, 30, 60, 120, 240].map((m) => <MenuItem key={m} value={m}>{m} min</MenuItem>)}
          </TextField>
          <ToggleButtonGroup exclusive size="small" value={mode} onChange={(_, v) => v && setMode(v)}>
            <ToggleButton value="measured">Measured (per-step model)</ToggleButton>
            <ToggleButton value="fast">Fast (re-use net)</ToggleButton>
          </ToggleButtonGroup>
          <Button variant="contained" startIcon={<PlayArrowIcon />} onClick={run} disabled={!canRun || mut.isPending || !from || !to || need}>{mut.isPending ? 'Running…' : 'Run time series'}</Button>
          {data?.study_id && (
            <>
              <Button size="small" startIcon={<DownloadIcon />} onClick={(e) => setMenu(e.currentTarget)}>Export</Button>
              <Menu anchorEl={menu} open={!!menu} onClose={() => setMenu(null)}>
                {['pdf', 'xlsx', 'csv'].map((f) => <MenuItem key={f} onClick={() => { setMenu(null); void downloadFile(`/loadflow/studies/${data.study_id}/export`, { format: f }); }}>{f.toUpperCase()}</MenuItem>)}
              </Menu>
            </>
          )}
        </Stack>
        {need && <Alert severity="info" sx={{ mt: 1.5 }}>Select a {scope.scope} above to run its time series.</Alert>}
        {mut.isError && <Alert severity="error" sx={{ mt: 1.5 }}>{errorMessage(mut.error)}</Alert>}
      </Pane>
      {mut.isPending && <LoadingState message={`Solving ${mode === 'measured' ? 'every step from its own telemetry' : 'the series'}…`} />}
      {data && !mut.isPending && lim && (
        <Grid container spacing={2}>
          <Grid size={{ xs: 12, lg: 6 }}>
            <Pane title="Total load, generation and losses" sub={`${data.timestamps.length} steps · ${Math.round(data.runtime_ms)} ms · ${data.converged.filter(Boolean).length} converged`}>
              <EChart height={300} ariaLabel="Load and losses" option={seriesLineOption(data.timestamps, [
                { name: 'Load [MW]', data: data.series.load_mw, color: '#3b9dff' },
                { name: 'Grid import [MW]', data: data.series.grid_import_mw, color: '#8b95a1', dashed: true },
                { name: 'DER [MW]', data: data.series.der_mw, color: '#f2b134' },
                { name: 'Losses [MW]', data: data.series.losses_mw, color: '#d64545', yAxisIndex: 1 },
              ], { y1: 'MW', y2: 'losses MW' })} />
            </Pane>
          </Grid>
          <Grid size={{ xs: 12, lg: 6 }}>
            <Pane title="Voltage profile over time" sub="network envelope + selected buses" action={
              <Autocomplete multiple size="small" options={buses} value={busSel} onChange={(_, v) => setBusSel(v)} limitTags={2} sx={{ minWidth: 260 }} renderInput={(p) => <TextField {...p} label="Buses" />} />
            }>
              <EChart height={300} ariaLabel="Voltage over time" option={timeseriesVoltageOption(data, lim, busSel)} />
            </Pane>
          </Grid>
          <Grid size={{ xs: 12, lg: 6 }}>
            <Pane title="Transformer & line loading" sub="maximum in the network + selected transformers" action={
              <Autocomplete multiple size="small" options={trafos} value={trafoSel} onChange={(_, v) => setTrafoSel(v)} limitTags={2} sx={{ minWidth: 260 }} renderInput={(p) => <TextField {...p} label="Transformers" />} />
            }>
              <EChart height={300} ariaLabel="Loading over time" option={seriesLineOption(data.timestamps, [
                { name: 'max line %', data: data.series.max_line_loading_pct, dashed: true }, { name: 'max transformer %', data: data.series.max_trafo_loading_pct, dashed: true },
                ...trafoSel.map((t) => ({ name: data.element_names[t] ?? t, data: data.trafo_loading_pct[t] })),
              ], { y1: 'loading %', markLines: [{ y: lim.loading_normal_max, color: lim.colours.warning }, { y: lim.loading_high_max, color: lim.colours.critical }] })} />
            </Pane>
          </Grid>
          <Grid size={{ xs: 12, lg: 6 }}>
            <Pane title="Calculated vs measured — transformer LV-side power" sub="two separate series: the load-flow result (calculated) and the summed RMS telemetry (measured)" action={<Box sx={{ display: 'flex', gap: 0.5 }}><DataClassBadge dataClass="calculated" compact /><DataClassBadge dataClass="measured" origin="simulator" compact /></Box>}>
              <EChart height={300} ariaLabel="Calculated vs measured" option={seriesLineOption(data.timestamps, [
                { name: 'measured Σ PTR LV P [MW]', data: data.measured.ptr_lv_p_mw, color: '#2e9e5b' },
                ...(data.measured.calculated_ptr_lv_p_mw ? [{ name: 'calculated Σ PTR LV P [MW]', data: data.measured.calculated_ptr_lv_p_mw, color: '#3b9dff', dashed: true }] : []),
                { name: 'measured Σ DT load [MW]', data: data.measured.dt_p_mw, color: '#8b95a1', dashed: true },
              ], { y1: 'MW' })} />
            </Pane>
          </Grid>
          {data.errors.some(Boolean) && <Grid size={12}><Alert severity="warning">Some steps did not converge: {data.errors.filter(Boolean).slice(0, 3).join('; ')}</Alert></Grid>}
          {data.fallback_steps.length > 0 && <Grid size={12}><Alert severity="info">{data.fallback_steps.length} step(s) used data fallbacks (missing telemetry) — see the run's Assumptions.</Alert></Grid>}
          <Grid size={12}><Stack direction="row" spacing={1}><Chip size="small" label={`mode: ${data.mode}`} /><Chip size="small" variant="outlined" label={`study ${data.study_id ?? 'not saved'}`} /></Stack></Grid>
        </Grid>
      )}
      {mut.isError && !mut.isPending && <ErrorState error={mut.error} />}
    </Stack>
  );
}
