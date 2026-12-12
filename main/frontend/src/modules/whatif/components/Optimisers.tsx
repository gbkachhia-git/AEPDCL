import { Alert, Box, Button, Chip, MenuItem, Stack, TextField, Typography } from '@mui/material';
import Grid from '@mui/material/Grid2';
import AddTaskIcon from '@mui/icons-material/AddTask';
import { useState } from 'react';
import { DataClassBadge } from '@/components/DataClassBadge';
import { EChart } from '@/components/EChart';
import { JsonViewer } from '@/components/JsonViewer';
import { errorMessage } from '@/lib/http';
import { useAuth } from '@/stores/auth';
import type { ScopesDto } from '../../loadflow/api';
import { ClientGrid } from '../../loadflow/components/ClientGrid';
import { Pane } from '../../loadflow/components/ResultTabs';
import { fmt } from '../../loadflow/helpers';
import { useGrowth, useOptimise, type CatalogDto, type Mod, type OptimiseDto } from '../api';
import { modsFromRecommendation, primitiveColumns } from '../helpers';

type Kind = 'capacitor' | 'tap' | 'hosting' | 'flisr' | 'relief';
const KINDS: { key: Kind; title: string; blurb: string }[] = [
  { key: 'capacitor', title: 'Capacitor placement', blurb: 'Greedy placement of shunt capacitor banks that most reduces losses and voltage violations — every candidate is verified with a load flow.' },
  { key: 'tap', title: 'Transformer tap setting', blurb: 'Best OLTC tap per power transformer to bring the network inside the voltage band with the fewest tap steps.' },
  { key: 'hosting', title: 'DER hosting capacity', blurb: 'Largest solar/DER injection at a bus before a voltage or thermal limit is breached.' },
  { key: 'flisr', title: 'Restoration (feeder outage)', blurb: 'For every section of a feeder: isolate it, re-close the head breaker for the upstream part and find the best tie switch for the rest.' },
  { key: 'relief', title: 'Overload relief', blurb: 'Corrective options for an overloaded transformer: load transfer through ties, upgrade or controlled shedding — each verified.' },
];

type Section = { faulted_line: string; from_bus: string; to_bus: string; affected_load_mw: number; affected_asset_ids?: string[]; best_plan?: { steps?: { action: string; switch: string }[]; restored_pct?: number; feasible?: boolean; final_metrics?: { error?: string; min_vm_pu?: number } } | null };
/** FLISR result → one flat row per faulted section (best restoration plan summarised). */
export function flattenSections(sections: unknown): Record<string, unknown>[] {
  if (!Array.isArray(sections)) return [];
  return (sections as Section[]).map((x) => ({
    faulted_section: x.faulted_line, from_bus: x.from_bus, to_bus: x.to_bus, affected_load_mw: x.affected_load_mw, affected_assets: (x.affected_asset_ids ?? []).length,
    plan: (x.best_plan?.steps ?? []).map((st) => `${st.action} ${st.switch}`).join(' → ') || 'no restoration path', restored_pct: x.best_plan?.restored_pct ?? 0,
    feasible: x.best_plan?.feasible ?? false, note: x.best_plan?.final_metrics?.error ?? '',
  }));
}

function Rows({ rows, title }: { rows: Record<string, unknown>[]; title: string }) {
  const cols = primitiveColumns(rows);
  return (
    <Box>
      <Typography variant="subtitle2" sx={{ mb: 0.5 }}>{title} ({rows.length})</Typography>
      <ClientGrid rows={rows.map((r, i) => ({ _id: i, ...r }))} getRowId={(x) => x._id as number} height={Math.min(340, 120 + rows.length * 36)} pageSize={10}
        columns={cols.map((c) => ({ field: c, headerName: c.replace(/_/g, ' '), flex: 1, minWidth: 120, valueFormatter: (v: unknown) => (typeof v === 'number' ? fmt(v, 4) : String(v ?? '')) }))} />
    </Box>
  );
}

export function Optimisers({ scope, scopeId, ts, catalog, scopes, onAddMods }: { scope: string; scopeId: string | null; ts: string | null; catalog: CatalogDto | undefined; scopes: ScopesDto | undefined; onAddMods: (m: Mod[]) => void }) {
  const canRun = useAuth((s) => s.can('whatif:run'));
  const [kind, setKind] = useState<Kind>('capacitor');
  const [maxBanks, setMaxBanks] = useState(3);
  const [bus, setBus] = useState('');
  const [maxMw, setMaxMw] = useState(3);
  const [feeder, setFeeder] = useState('');
  const [trafo, setTrafo] = useState('');
  const mut = useOptimise();
  const info = KINDS.find((k) => k.key === kind)!;
  const res: OptimiseDto | undefined = mut.data?.kind === kind ? mut.data : undefined;
  const feeders = (scope === 'feeder' && scopeId ? [scopeId] : scopes?.feeders.filter((f) => scope === 'network' || !scopeId || f.substation_id === (scope === 'substation' ? scopeId : f.substation_id)).map((f) => f.asset_id)) ?? [];
  const ptrs = (catalog?.elements.trafo ?? []).filter((t) => t.kind === 'power');
  const run = () => {
    const params: Record<string, unknown> = kind === 'capacitor' ? { max_banks: maxBanks } : kind === 'hosting' ? { bus, max_mw: maxMw } : kind === 'flisr' ? { feeder_id: feeder } : kind === 'relief' ? { trafo_id: trafo } : {};
    mut.mutate({ kind, scope: kind === 'flisr' || kind === 'relief' ? 'network' : scope, scope_id: kind === 'flisr' || kind === 'relief' ? null : scopeId, ts, params });
  };
  const need = (scope !== 'network' && !scopeId && kind !== 'flisr' && kind !== 'relief') || (kind === 'hosting' && !bus) || (kind === 'flisr' && !feeder) || (kind === 'relief' && !trafo);
  const mods = modsFromRecommendation(res?.result);
  const r = res?.result;
  const flisrRows = flattenSections(r?.sections);
  return (
    <Stack spacing={2}>
      <Pane title="Optimisers" sub="planning aids: every recommendation is verified with a real load flow. They are proposals — nothing is switched or changed." action={<DataClassBadge dataClass="calculated" compact />}>
        <Stack direction="row" spacing={1} useFlexGap flexWrap="wrap" sx={{ mb: 1.5 }}>
          {KINDS.map((k) => <Chip key={k.key} clickable color={k.key === kind ? 'primary' : 'default'} variant={k.key === kind ? 'filled' : 'outlined'} label={k.title} onClick={() => setKind(k.key)} />)}
        </Stack>
        <Typography variant="body2" color="text.secondary" sx={{ mb: 1.5 }}>{info.blurb}</Typography>
        <Stack direction="row" spacing={1.5} useFlexGap flexWrap="wrap" alignItems="center">
          {kind === 'capacitor' && <TextField size="small" type="number" label="Max banks" value={maxBanks} onChange={(e) => setMaxBanks(Math.max(1, Math.min(8, Number(e.target.value) || 1)))} sx={{ width: 120 }} />}
          {kind === 'hosting' && <>
            <TextField select size="small" label="Bus" value={bus} onChange={(e) => setBus(e.target.value)} sx={{ minWidth: 220 }}>{(catalog?.elements.bus ?? []).filter((b) => (b.vn_kv ?? 0) < 20).slice(0, 300).map((b) => <MenuItem key={b.id} value={b.id}>{b.id}</MenuItem>)}</TextField>
            <TextField size="small" type="number" label="Search up to [MW]" value={maxMw} onChange={(e) => setMaxMw(Number(e.target.value) || 1)} sx={{ width: 150 }} /></>}
          {kind === 'flisr' && <TextField select size="small" label="Feeder" value={feeder} onChange={(e) => setFeeder(e.target.value)} sx={{ minWidth: 200 }}>{feeders.map((f) => <MenuItem key={f} value={f}>{f}</MenuItem>)}</TextField>}
          {kind === 'relief' && <TextField select size="small" label="Transformer" value={trafo} onChange={(e) => setTrafo(e.target.value)} sx={{ minWidth: 220 }}>{ptrs.map((t) => <MenuItem key={t.id} value={t.id}>{t.id} · {fmt(t.sn_mva, 1)} MVA</MenuItem>)}</TextField>}
          <Button variant="contained" disabled={!canRun || mut.isPending || need} onClick={run}>{mut.isPending ? 'Optimising…' : `Run ${info.title.toLowerCase()}`}</Button>
        </Stack>
        {scope !== 'network' && (kind === 'flisr' || kind === 'relief') && <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mt: 1 }}>This optimiser always uses the whole network, so alternative sources behind ties in other substations are considered.</Typography>}
        {mut.isError && <Alert severity="error" sx={{ mt: 1.5 }}>{errorMessage(mut.error)}</Alert>}
      </Pane>
      {r && (
        <Pane title="Result" sub={res?.requires_human_approval ? 'proposal — switching or settings changes require authorised human approval' : undefined} action={
          mods.length > 0 ? <Button size="small" startIcon={<AddTaskIcon />} onClick={() => onAddMods(mods)}>Add {mods.length} edit{mods.length > 1 ? 's' : ''} to the scenario</Button> : undefined
        }>
          <Stack spacing={2}>
            {Array.isArray(r.warnings) && r.warnings.length > 0 && <Alert severity="warning">{r.warnings.join(' · ')}</Alert>}
            {typeof r.message === 'string' && <Alert severity={Array.isArray(r.options) && r.options.length ? 'info' : 'success'}>{r.message}</Alert>}
            {typeof r.hosting_capacity_mw === 'number' && (
              <Stack direction="row" spacing={1} useFlexGap flexWrap="wrap">
                <Chip color="primary" label={`Hosting capacity at ${String(r.bus)}: ${fmt(r.hosting_capacity_mw, 2)} MW`} />
                <Chip variant="outlined" label={r.limiting_factor ? `limited by ${JSON.stringify(r.limiting_factor)}` : 'no limit reached up to the search ceiling'} />
              </Stack>
            )}
            {flisrRows.length > 0 && (
              <>
                <Alert severity="warning" variant="outlined">Switching plans are <b>proposals</b>: each step must be approved and executed by an authorised operator. “Feasible = false” means the load flow of the restored network violates limits or does not converge (e.g. a very long tie).</Alert>
                <Rows rows={flisrRows} title="Restoration plan per faulted section" />
              </>
            )}
            {Array.isArray(r.recommendations) && r.recommendations.length > 0 && <Rows rows={r.recommendations} title="Recommendations" />}
            {Array.isArray(r.options) && r.options.length > 0 && <Rows rows={r.options as Record<string, unknown>[]} title="Options" />}
            {mods.length > 0 && <Rows rows={mods as Record<string, unknown>[]} title="Resulting edits" />}
            <details>
              <summary style={{ cursor: 'pointer' }}>Raw engine result</summary>
              <JsonViewer data={r} />
            </details>
          </Stack>
        </Pane>
      )}
    </Stack>
  );
}

export function GrowthPanel({ scope, scopeId, ts }: { scope: string; scopeId: string | null; ts: string | null }) {
  const canRun = useAuth((s) => s.can('whatif:run'));
  const [g, setG] = useState(5);
  const [y, setY] = useState(5);
  const [d, setD] = useState(8);
  const mut = useGrowth();
  const data = mut.data;
  const need = scope !== 'network' && !scopeId;
  return (
    <Stack spacing={2}>
      <Pane title="Multi-year load growth" sub="scales every load by (1 + g)^year and solves a real load flow per year; also derives the RFP's equivalent-load factor" action={<DataClassBadge dataClass="calculated" compact />}>
        <Stack direction="row" spacing={1.5} useFlexGap flexWrap="wrap" alignItems="center">
          <TextField size="small" type="number" label="Growth [% / year]" value={g} onChange={(e) => setG(Number(e.target.value))} sx={{ width: 150 }} inputProps={{ step: 0.5, min: -20, max: 50 }} />
          <TextField size="small" type="number" label="Years" value={y} onChange={(e) => setY(Math.max(1, Math.min(20, Number(e.target.value) || 1)))} sx={{ width: 100 }} />
          <TextField size="small" type="number" label="Discount rate [%]" value={d} onChange={(e) => setD(Number(e.target.value))} sx={{ width: 150 }} />
          <Button variant="contained" disabled={!canRun || mut.isPending || need} onClick={() => mut.mutate({ scope, scope_id: scopeId, ts, growth_rate: g / 100, years: y, discount_rate: d / 100 })}>{mut.isPending ? 'Running…' : 'Run growth analysis'}</Button>
        </Stack>
        {need && <Typography variant="caption" color="warning.main" sx={{ display: 'block', mt: 1 }}>Select a {scope} above.</Typography>}
        {mut.isError && <Alert severity="error" sx={{ mt: 1.5 }}>{errorMessage(mut.error)}</Alert>}
      </Pane>
      {data && (
        <Grid container spacing={2}>
          <Grid size={{ xs: 12, lg: 7 }}>
            <Pane title="Year-by-year network condition" sub={`equivalent-load factor ${fmt(data.equivalent_load_factor, 4)} (growth ${g} %, discount ${d} %, ${y} years)`}>
              <EChart height={320} ariaLabel="Growth analysis" option={{
                grid: { left: 56, right: 60, top: 36, bottom: 34 }, legend: { top: 0 }, tooltip: { trigger: 'axis' },
                xAxis: { type: 'category', data: data.rows.map((r) => `Y${r.year}`) },
                yAxis: [{ type: 'value', name: 'loading %' }, { type: 'value', name: 'min V [pu]', scale: true, splitLine: { show: false } }],
                series: [
                  { name: 'max transformer %', type: 'line', data: data.rows.map((r) => r.max_trafo_loading_pct), itemStyle: { color: '#f08a24' } },
                  { name: 'max line %', type: 'line', data: data.rows.map((r) => r.max_line_loading_pct), itemStyle: { color: '#3b9dff' } },
                  { name: 'min voltage', type: 'line', yAxisIndex: 1, data: data.rows.map((r) => r.min_vm_pu), itemStyle: { color: '#d64545' }, lineStyle: { type: 'dashed' } },
                ],
              }} />
            </Pane>
          </Grid>
          <Grid size={{ xs: 12, lg: 5 }}>
            <Pane title="Table">
              <ClientGrid rows={data.rows.map((r) => ({ id: r.year, ...r }))} getRowId={(x) => x.id} height={330} pageSize={25} columns={[
                { field: 'year', headerName: 'Year', width: 60, type: 'number' }, { field: 'load_mw', headerName: 'Load [MW]', width: 95, type: 'number', valueFormatter: (v: number | null) => fmt(v, 2) },
                { field: 'losses_mw', headerName: 'Loss [MW]', width: 90, type: 'number', valueFormatter: (v: number | null) => fmt(v, 3) }, { field: 'max_trafo_loading_pct', headerName: 'Trafo %', width: 85, type: 'number', valueFormatter: (v: number | null) => fmt(v, 1) },
                { field: 'min_vm_pu', headerName: 'Min V', width: 80, type: 'number', valueFormatter: (v: number | null) => fmt(v, 3) }, { field: 'n_violations', headerName: 'Viol.', width: 70, type: 'number' },
              ]} />
            </Pane>
          </Grid>
        </Grid>
      )}
    </Stack>
  );
}
