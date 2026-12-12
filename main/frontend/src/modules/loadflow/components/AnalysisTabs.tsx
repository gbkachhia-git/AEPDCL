import { Alert, Box, Button, Checkbox, Chip, Dialog, DialogActions, DialogContent, DialogTitle, IconButton, ListItemText, Menu, MenuItem, Stack, TextField, ToggleButton, ToggleButtonGroup, Tooltip, Typography } from '@mui/material';
import Grid from '@mui/material/Grid2';
import DeleteOutlineIcon from '@mui/icons-material/DeleteOutline';
import DownloadIcon from '@mui/icons-material/Download';
import DriveFileRenameOutlineIcon from '@mui/icons-material/DriveFileRenameOutline';
import FolderOpenIcon from '@mui/icons-material/FolderOpen';
import PushPinIcon from '@mui/icons-material/PushPin';
import PushPinOutlinedIcon from '@mui/icons-material/PushPinOutlined';
import { useMemo, useState } from 'react';
import { ConfirmDialog } from '@/components/ConfirmDialog';
import { DataClassBadge } from '@/components/DataClassBadge';
import { EChart } from '@/components/EChart';
import { EmptyState, ErrorState, LoadingState } from '@/components/States';
import { errorMessage } from '@/lib/http';
import { useAuth } from '@/stores/auth';
import { downloadFile, useCompare, useFaults, useStudies, useStudyMutations, useValidation, type CmpRow, type CompareDto, type ScopesDto, type StudyOut } from '../api';
import { fmt, scatterExtent } from '../helpers';
import { ClientGrid, numCol } from './ClientGrid';
import { Pane } from './ResultTabs';
import { scopeId, type ScopeState } from './ScopeBar';
import { StatusChip } from '@/components/StatusChip';

/* ================================================================================================ compare */
export function CompareTab({ currentStudyId, currentLabel }: { currentStudyId: string | null; currentLabel: string }) {
  const studies = useStudies();
  const cmp = useCompare();
  const [sel, setSel] = useState<string[]>([]);
  const [view, setView] = useState<'buses' | 'lines' | 'trafos' | 'sources'>('trafos');
  const options = useMemo(() => {
    const items = (studies.data?.items ?? []).filter((s) => s.kind !== 'timeseries' && s.converged);
    return currentStudyId && !items.some((s) => s.study_id === currentStudyId) ? [{ study_id: currentStudyId, name: `${currentLabel} (current run)`, is_baseline: false } as StudyOut, ...items] : items;
  }, [studies.data, currentStudyId, currentLabel]);
  const field = view === 'buses' ? 'vm_pu' : view === 'sources' ? 'p_mw' : 'loading_percent';
  const data = cmp.data;
  return (
    <Stack spacing={2}>
      <Pane title="Compare scenarios" sub="select two or more studies — the first selected is the baseline; deviations are shown against it" action={<DataClassBadge dataClass="calculated" compact />}>
        {studies.isLoading ? <LoadingState /> : options.length < 2 ? (
          <Alert severity="info">Save at least two studies (run with “Save as study”, or pin the current run) to compare them — e.g. a normal run and one taken during a transformer-overload scenario.</Alert>
        ) : (
          <Stack direction="row" spacing={1.5} alignItems="center" useFlexGap flexWrap="wrap">
            <TextField select SelectProps={{ multiple: true, renderValue: (v) => (v as string[]).map((id) => options.find((o) => o.study_id === id)?.name ?? id).join('  ›  ') }} size="small" label="Studies (first = baseline)" value={sel}
              onChange={(e) => setSel(typeof e.target.value === 'string' ? e.target.value.split(',') : (e.target.value as string[]))} sx={{ minWidth: 420, maxWidth: 720 }}>
              {options.map((o) => (
                <MenuItem key={o.study_id} value={o.study_id}>
                  <Checkbox checked={sel.includes(o.study_id)} size="small" />
                  <ListItemText primary={o.name} secondary={`${o.scope}${o.scope_id ? ' ' + o.scope_id : ''}${o.is_baseline ? ' · baseline' : ''}`} />
                </MenuItem>
              ))}
            </TextField>
            <Button variant="contained" disabled={sel.length < 2 || cmp.isPending} onClick={() => cmp.mutate({ study_ids: sel })}>{cmp.isPending ? 'Comparing…' : 'Compare'}</Button>
            {data && <Button size="small" startIcon={<DownloadIcon />} onClick={() => void downloadFile('/loadflow/compare/export', { study_ids: data.study_ids.join(','), format: 'xlsx' })}>Excel</Button>}
            {data && <Button size="small" startIcon={<DownloadIcon />} onClick={() => void downloadFile('/loadflow/compare/export', { study_ids: data.study_ids.join(','), format: 'pdf' })}>PDF</Button>}
          </Stack>
        )}
        {cmp.isError && <Alert severity="error" sx={{ mt: 1.5 }}>{errorMessage(cmp.error)}</Alert>}
      </Pane>
      {data && <CompareResult data={data} view={view} setView={setView} field={field} />}
    </Stack>
  );
}

function CompareResult({ data, view, setView, field }: { data: CompareDto; view: 'buses' | 'lines' | 'trafos' | 'sources'; setView: (v: 'buses' | 'lines' | 'trafos' | 'sources') => void; field: string }) {
  const L = data.labels;
  const headCols = [
    { field: 'metric', headerName: 'Metric', flex: 1, minWidth: 200 },
    ...L.map((l, i) => ({ field: `v${i}`, headerName: l, width: 150, type: 'number' as const, valueFormatter: (v: number | null) => fmt(v, 4) })),
    ...L.slice(1).map((l, i) => ({ field: `d${i + 1}`, headerName: `Δ ${l}`, width: 150, type: 'number' as const, valueFormatter: (v: number | null) => (v === null || v === undefined ? '–' : (v > 0 ? '+' : '') + fmt(v, 4)) })),
  ];
  const headRows = data.headline.map((h) => ({ id: h.metric, metric: h.metric.replace(/_/g, ' '), ...Object.fromEntries(h.values.map((v, i) => [`v${i}`, v])), ...Object.fromEntries(h.delta_vs_base.map((d, i) => [`d${i}`, d])) }));
  const rows = (data[view] as CmpRow[]).map((r) => {
    const v = r[field] as (number | null)[];
    const d = r[`${field}_delta`] as (number | null)[];
    return { id: r.id, asset_id: r.asset_id, ...Object.fromEntries(v.map((x, i) => [`v${i}`, x])), ...Object.fromEntries(d.map((x, i) => [`d${i}`, x])), maxd: Math.max(0, ...d.map((x) => Math.abs(x ?? 0))) };
  });
  const top = [...rows].sort((a, b) => b.maxd - a.maxd).slice(0, 15);
  const cols = [
    { field: 'id', headerName: view.slice(0, -1), width: 190 },
    ...L.map((l, i) => ({ field: `v${i}`, headerName: l, width: 140, type: 'number' as const, valueFormatter: (v: number | null) => fmt(v, field === 'vm_pu' ? 4 : 3) })),
    ...L.slice(1).map((l, i) => ({ field: `d${i + 1}`, headerName: `Δ ${l}`, width: 140, type: 'number' as const, valueFormatter: (v: number | null) => (v === null || v === undefined ? '–' : (v > 0 ? '+' : '') + fmt(v, field === 'vm_pu' ? 4 : 3)) })),
  ];
  return (
    <Grid container spacing={2}>
      <Grid size={{ xs: 12, lg: 5 }}>
        <Pane title="Headline metrics" sub={`baseline: ${data.baseline}`}>
          <ClientGrid rows={headRows} columns={headCols} getRowId={(x: { id: string }) => x.id} height={430} pageSize={15} />
        </Pane>
      </Grid>
      <Grid size={{ xs: 12, lg: 7 }}>
        <Pane title={`Largest changes — ${view} (${field.replace('_', ' ')})`} action={
          <ToggleButtonGroup exclusive size="small" value={view} onChange={(_, v) => v && setView(v)}>
            <ToggleButton value="trafos">Transformers</ToggleButton><ToggleButton value="lines">Lines</ToggleButton><ToggleButton value="buses">Buses</ToggleButton><ToggleButton value="sources">Sources</ToggleButton>
          </ToggleButtonGroup>
        }>
          <EChart height={400} ariaLabel="Largest changes" option={{
            grid: { left: 150, right: 24, top: 36, bottom: 28 }, legend: { top: 0, type: 'scroll' }, tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' } },
            xAxis: { type: 'value', scale: field === 'vm_pu', name: field.replace('_', ' ') }, yAxis: { type: 'category', inverse: true, data: top.map((t) => t.id), axisLabel: { fontSize: 10 } },
            series: L.map((l, i) => ({ name: l, type: 'bar', barMaxWidth: 12, data: top.map((t) => (t as Record<string, unknown>)[`v${i}`]) })),
          }} />
        </Pane>
      </Grid>
      <Grid size={12}>
        <Pane title={`All ${view}`} sub="values per study and deviation from the baseline">
          <ClientGrid rows={rows} columns={cols} getRowId={(x: { id: string }) => x.id} height={420} initialSort={[{ field: 'd1', sort: 'desc' }]} />
        </Pane>
      </Grid>
    </Grid>
  );
}

/* ================================================================================================ validation */
export function ValidationTab({ studyId, isWhatIf }: { studyId: string | null; isWhatIf: boolean }) {
  const q = useValidation(studyId, !isWhatIf);
  const [sel, setSel] = useState<string>('');
  const m = q.data?.metrics.find((x) => x.metric === sel) ?? q.data?.metrics.find((x) => x.independent && x.n > 0);
  if (isWhatIf) return <Alert severity="info">What-if scenarios contain hypothetical edits, so there is nothing measured to compare against — validate the baseline run instead.</Alert>;
  if (!studyId) return <EmptyState title="Run a load flow first" description="Validation compares the calculated results with the RMS telemetry at the same snapshot." />;
  if (q.isLoading) return <LoadingState message="Comparing calculated results with telemetry…" />;
  if (q.isError) return <ErrorState error={q.error} onRetry={() => q.refetch()} />;
  const d = q.data!;
  const rows = d.metrics.map((x) => ({ id: x.metric, ...x }));
  const [lo, hi] = scatterExtent(m?.points ?? []);
  return (
    <Grid container spacing={2}>
      <Grid size={12}>
        <Alert severity="info" variant="outlined">
          <b>Calculated values</b> come from the AC load flow; <b>measured values</b> are the RMS telemetry at {d.reference_ts ? new Date(d.reference_ts).toLocaleString() : 'the same snapshot'}. They are never mixed — this tab shows how far apart they are.
          {' '}DT active/reactive power are model <i>inputs</i> and are not scored; voltages, feeder-head flows, transformer flows and losses are independent checks.
        </Alert>
      </Grid>
      <Grid size={{ xs: 12, lg: 7 }}>
        <Pane title="Agreement by quantity" sub={`${d.summary.n_metrics} independent checks · worst relative MAE ${fmt(d.summary.worst_relative_mae_pct, 2)} %`}>
          <ClientGrid rows={rows} getRowId={(x) => x.id} height={430} onRowClick={(r) => setSel(r.metric)} columns={[
            { field: 'metric', headerName: 'Quantity', flex: 1, minWidth: 250 }, { field: 'unit', headerName: 'Unit', width: 60 }, { ...numCol('n', 'n', 0, 60) },
            { ...numCol('bias', 'Bias', 4, 90) }, { ...numCol('mae', 'MAE', 4, 90) }, { ...numCol('rmse', 'RMSE', 4, 90) },
            { ...numCol('mae_pct_of_measured', 'MAE %', 2, 85) },
            { field: 'independent', headerName: 'Check', width: 100, renderCell: (p) => <StatusChip dot={false} level={p.value ? 'normal' : 'nocomms'} label={p.value ? 'independent' : 'model input'} /> },
          ]} />
        </Pane>
      </Grid>
      <Grid size={{ xs: 12, lg: 5 }}>
        <Pane title={m ? `${m.metric} — calculated vs measured` : 'Select a quantity'} sub={m?.note || 'each dot is one asset; the diagonal is perfect agreement'}>
          {m?.points?.length ? (
            <EChart height={380} ariaLabel="Calculated vs measured" option={{
              grid: { left: 64, right: 20, top: 20, bottom: 50 }, tooltip: { formatter: (p: { data: [number, number, string] }) => `${p.data[2]}<br/>measured ${fmt(p.data[0], 4)}<br/>calculated ${fmt(p.data[1], 4)}` },
              xAxis: { type: 'value', name: `measured [${m.unit}]`, min: lo, max: hi, nameLocation: 'middle', nameGap: 30 }, yAxis: { type: 'value', name: `calculated [${m.unit}]`, min: lo, max: hi },
              series: [
                { type: 'scatter', symbolSize: 7, data: m.points.map((p) => [p.measured, p.calculated, p.asset_id]) },
                { type: 'line', data: [[lo, lo], [hi, hi]], symbol: 'none', lineStyle: { type: 'dashed', color: '#8b95a1' }, silent: true },
              ],
            }} />
          ) : <EmptyState title="No comparable points" />}
          {m?.worst && m.worst.length > 0 && (
            <Box sx={{ mt: 1 }}>
              <Typography variant="caption" color="text.secondary">largest deviations</Typography>
              <Stack direction="row" spacing={0.75} useFlexGap flexWrap="wrap" sx={{ mt: 0.5 }}>
                {m.worst.map((w) => <Chip key={w.asset_id} size="small" variant="outlined" label={`${w.asset_id}: ${w.error > 0 ? '+' : ''}${fmt(w.error, 4)}`} />)}
              </Stack>
            </Box>
          )}
        </Pane>
      </Grid>
    </Grid>
  );
}

/* ================================================================================================ studies */
export function StudiesTab({ onOpen, currentStudyId }: { onOpen: (id: string) => void; currentStudyId: string | null }) {
  const q = useStudies();
  const { patch, remove } = useStudyMutations();
  const canRun = useAuth((s) => s.can('loadflow:run'));
  const [rename, setRename] = useState<StudyOut | null>(null);
  const [name, setName] = useState('');
  const [del, setDel] = useState<StudyOut | null>(null);
  const [menu, setMenu] = useState<{ el: HTMLElement; id: string } | null>(null);
  const rows = q.data?.items ?? [];
  return (
    <Pane title="Saved studies" sub="named, reloadable load-flow results (network model + results exactly as solved)" action={<Chip size="small" label={`${q.data?.total ?? 0} studies`} />}>
      {q.isError ? <ErrorState error={q.error} onRetry={() => q.refetch()} /> : (
        <ClientGrid rows={rows} getRowId={(x) => x.study_id} loading={q.isLoading} height={460} initialSort={[{ field: 'created_at', sort: 'desc' }]} empty="No saved studies yet — tick “Save as study” in Model options, or use the pin button on a result." columns={[
          { field: 'name', headerName: 'Name', flex: 1, minWidth: 240, renderCell: (p) => <Box sx={{ fontWeight: p.row.study_id === currentStudyId ? 700 : 400 }}>{p.value}{p.row.is_baseline && <Chip size="small" color="primary" label="baseline" sx={{ ml: 1, height: 18 }} />}</Box> },
          { field: 'kind', headerName: 'Kind', width: 100 }, { field: 'scope', headerName: 'Scope', width: 190, valueGetter: (_v, r) => `${r.scope}${r.scope_id ? ' ' + r.scope_id : ''}` },
          { field: 'snapshot_ts', headerName: 'Snapshot', width: 170, valueFormatter: (v: string | null) => (v ? new Date(v).toLocaleString() : 'latest at run time') },
          { field: 'summary_load', headerName: 'Load [MW]', width: 100, type: 'number', valueGetter: (_v, r) => (r.summary as Record<string, number> | null)?.total_load_mw ?? (r.summary as Record<string, number> | null)?.max_load_mw ?? null, valueFormatter: (v: number | null) => fmt(v, 2) },
          { field: 'summary_loss', headerName: 'Losses [MW]', width: 105, type: 'number', valueGetter: (_v, r) => (r.summary as Record<string, number> | null)?.losses_mw ?? null, valueFormatter: (v: number | null) => fmt(v, 3) },
          { field: 'converged', headerName: 'OK', width: 60, type: 'boolean' }, { field: 'created_by', headerName: 'By', width: 100 },
          { field: 'created_at', headerName: 'Created', width: 160, valueFormatter: (v: string) => new Date(v).toLocaleString() },
          { field: 'actions', headerName: '', width: 190, sortable: false, renderCell: (p) => (
            <Stack direction="row" spacing={0}>
              <Tooltip title="Open"><IconButton size="small" aria-label={`Open ${p.row.name}`} onClick={() => onOpen(p.row.study_id)}><FolderOpenIcon fontSize="small" /></IconButton></Tooltip>
              <Tooltip title={p.row.is_baseline ? 'Clear baseline' : 'Mark as baseline'}><span><IconButton size="small" disabled={!canRun || p.row.kind === 'timeseries'} aria-label="Toggle baseline" onClick={() => patch.mutate({ id: p.row.study_id, is_baseline: !p.row.is_baseline })}>{p.row.is_baseline ? <PushPinIcon fontSize="small" color="primary" /> : <PushPinOutlinedIcon fontSize="small" />}</IconButton></span></Tooltip>
              <Tooltip title="Rename"><span><IconButton size="small" disabled={!canRun} aria-label="Rename" onClick={() => { setRename(p.row); setName(p.row.name); }}><DriveFileRenameOutlineIcon fontSize="small" /></IconButton></span></Tooltip>
              <Tooltip title="Export"><IconButton size="small" aria-label="Export" onClick={(e) => setMenu({ el: e.currentTarget, id: p.row.study_id })}><DownloadIcon fontSize="small" /></IconButton></Tooltip>
              <Tooltip title="Delete"><span><IconButton size="small" color="error" disabled={!canRun} aria-label="Delete" onClick={() => setDel(p.row)}><DeleteOutlineIcon fontSize="small" /></IconButton></span></Tooltip>
            </Stack>
          ) },
        ]} />
      )}
      <Menu anchorEl={menu?.el} open={!!menu} onClose={() => setMenu(null)}>
        {['pdf', 'xlsx', 'csv', 'zip'].map((f) => <MenuItem key={f} onClick={() => { const id = menu!.id; setMenu(null); void downloadFile(`/loadflow/studies/${id}/export`, { format: f }); }}>{f === 'zip' ? 'CSV (one file per table, zipped)' : f.toUpperCase()}</MenuItem>)}
      </Menu>
      <Dialog open={!!rename} onClose={() => setRename(null)} maxWidth="xs" fullWidth>
        <DialogTitle>Rename study</DialogTitle>
        <DialogContent><TextField autoFocus fullWidth size="small" value={name} onChange={(e) => setName(e.target.value)} sx={{ mt: 1 }} /></DialogContent>
        <DialogActions><Button onClick={() => setRename(null)}>Cancel</Button><Button variant="contained" disabled={!name.trim()} onClick={() => { patch.mutate({ id: rename!.study_id, name: name.trim() }); setRename(null); }}>Save</Button></DialogActions>
      </Dialog>
      <ConfirmDialog open={!!del} title="Delete study?" message={`“${del?.name}” and its stored results will be permanently deleted. This cannot be undone.`} confirmLabel="Delete" danger
        onClose={() => setDel(null)} onConfirm={() => { remove.mutate(del!.study_id); setDel(null); }} />
    </Pane>
  );
}

/* ================================================================================================ fault levels */
export function FaultsTab({ scope }: { scope: ScopeState; scopes?: ScopesDto }) {
  const [kase, setKase] = useState<'max' | 'min'>('max');
  const mut = useFaults();
  const sid = scopeId(scope);
  const need = scope.scope !== 'network' && !sid;
  const rows = (mut.data?.result.buses ?? []).map((b) => ({
    id: String(b.bus), bus: String(b.bus), name: String(b.name), vn: Number(b.vn_kv), i3: (b.ikss_ka as Record<string, number>)?.['3ph'], i2: (b.ikss_ka as Record<string, number>)?.['2ph'], i1: (b.ikss_ka as Record<string, number>)?.['1ph'],
    s3: (b.skss_mva as Record<string, number>)?.['3ph'], z: Number(b.z_ohm),
  }));
  return (
    <Stack spacing={2}>
      <Pane title="Short-circuit (fault) levels" sub="IEC 60909 initial symmetrical short-circuit current I″k and power S″k at every bus of the selected scope" action={<DataClassBadge dataClass="calculated" compact />}>
        <Stack direction="row" spacing={1.5} alignItems="center" useFlexGap flexWrap="wrap">
          <ToggleButtonGroup exclusive size="small" value={kase} onChange={(_, v) => v && setKase(v)}>
            <ToggleButton value="max">Maximum (design duty)</ToggleButton><ToggleButton value="min">Minimum (protection sensitivity)</ToggleButton>
          </ToggleButtonGroup>
          <Button variant="contained" disabled={mut.isPending || need} onClick={() => mut.mutate({ scope: scope.scope, scope_id: sid, case: kase })}>{mut.isPending ? 'Calculating…' : 'Calculate fault levels'}</Button>
        </Stack>
        {need && <Typography variant="caption" color="warning.main" sx={{ display: 'block', mt: 1 }}>Select a {scope.scope} above.</Typography>}
        {mut.isError && <Alert severity="error" sx={{ mt: 1.5 }}>{errorMessage(mut.error)}</Alert>}
      </Pane>
      {mut.data && (
        <>
          {(mut.data.result.warnings ?? []).length > 0 && <Alert severity="warning">{(mut.data.result.warnings ?? []).join(' · ')}</Alert>}
          {(mut.data.result.duty_violations ?? []).length > 0 && <Alert severity="error">{(mut.data.result.duty_violations ?? []).length} bus(es) exceed the breaker short-circuit rating.</Alert>}
          <Pane title={`Fault levels (${rows.length} buses)`} sub={mut.data.note}>
            <ClientGrid rows={rows} getRowId={(x) => x.id} height={500} initialSort={[{ field: 'i3', sort: 'desc' }]} columns={[
              { field: 'bus', headerName: 'Bus', width: 180 }, { field: 'name', headerName: 'Name', flex: 1, minWidth: 200 }, { ...numCol('vn', 'Vn [kV]', 2, 90) },
              { ...numCol('i3', 'I″k 3-ph [kA]', 3, 120) }, { ...numCol('i2', 'I″k 2-ph [kA]', 3, 120) }, { ...numCol('i1', 'I″k 1-ph [kA]', 3, 120) }, { ...numCol('s3', 'S″k 3-ph [MVA]', 1, 130) }, { ...numCol('z', '|Z| [Ω]', 3, 90) },
            ]} />
          </Pane>
        </>
      )}
    </Stack>
  );
}
