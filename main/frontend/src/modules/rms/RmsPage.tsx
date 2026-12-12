import { Alert, Autocomplete, Box, Card, CardContent, CardHeader, Chip, MenuItem, Stack, Switch, FormControlLabel, Tab, Table, TableBody, TableCell, TableHead, TableRow, Tabs, TextField, ToggleButton, ToggleButtonGroup, Typography } from '@mui/material';
import Grid from '@mui/material/Grid2';
import { DataGrid, type GridColDef, type GridRowSelectionModel } from '@mui/x-data-grid';
import { useEffect, useMemo, useRef, useState } from 'react';
import { AssetLink } from '@/components/AssetLink';
import { DataClassBadge } from '@/components/DataClassBadge';
import { EChart } from '@/components/EChart';
import { EmptyState, ErrorState, LoadingState } from '@/components/States';
import { StatusChip } from '@/components/StatusChip';
import { useLive } from '@/hooks/useLive';
import { STATUS_LABELS } from '@/lib/status';
import { timeRangeParams, useTimeRange } from '@/stores/timeRange';
import { levelToStatus } from '../loadflow/helpers';
import { useAssetDetail, useAssetsLookup, useRank, useRmsCompare, useRmsConfig, useRmsLatest, useTrend, type RmsItem, type RmsThresholds } from './api';
import { alertColor, ASSET_TYPES, FIELD_LABELS, FIELD_UNITS, fmtVal, gaugeOption, gaugeSpec, numericValues, pushSample, trendOption, type LiveSample } from './helpers';

const Pane = ({ title, sub, action, children }: { title: string; sub?: string; action?: React.ReactNode; children: React.ReactNode }) => (
  <Card variant="outlined"><CardHeader title={title} subheader={sub} action={action} titleTypographyProps={{ variant: 'subtitle1' }} subheaderTypographyProps={{ variant: 'caption' }} sx={{ pb: 0 }} /><CardContent>{children}</CardContent></Card>
);

const TABLE_FIELDS = ['v_pu', 'v_ll_kv', 'i_avg_a', 'p_kw', 'q_kvar', 's_kva', 'pf', 'loading_pct', 'freq_hz', 'thd_v_pct', 'temp_c'] as const;

/* ------------------------------------------------------------------------------------------------ live trend (WebSocket) */
function LiveTrend({ assetId }: { assetId: string }) {
  const bufRef = useRef<LiveSample[]>([]);
  const [buf, setBuf] = useState<LiveSample[]>([]);
  const [fields, setFields] = useState<string[]>(['p_kw', 'v_pu']);
  const live = useLive(`telemetry:${assetId}`, (f) => {
    if (f.asset_id !== assetId) return;
    const vals = (f.values ?? {}) as Record<string, unknown>;
    const t = typeof f.ts === 'string' ? Date.parse(f.ts) : NaN;
    bufRef.current = pushSample(bufRef.current, Number.isFinite(t) ? t : Date.now(), vals);
  });
  useEffect(() => { bufRef.current = []; setBuf([]); }, [assetId]);
  useEffect(() => { const t = setInterval(() => setBuf((cur) => (cur === bufRef.current ? cur : bufRef.current)), 1000); return () => clearInterval(t); }, []);
  const avail = useMemo(() => Array.from(new Set(buf.flatMap((s) => Object.keys(s.v)))).filter((k) => FIELD_LABELS[k]), [buf]);
  const opt = useMemo(() => ({
    grid: { left: 58, right: fields.length > 1 ? 58 : 20, top: 30, bottom: 30 }, legend: { top: 0 }, tooltip: { trigger: 'axis' }, animation: false, xAxis: { type: 'time' as const },
    yAxis: fields.slice(0, 2).map((f, i) => ({ type: 'value' as const, name: `${FIELD_UNITS[f] ?? ''}`, scale: true, splitLine: { show: i === 0 } })),
    series: fields.slice(0, 2).map((f, i) => ({ name: FIELD_LABELS[f] ?? f, type: 'line' as const, yAxisIndex: i, showSymbol: false, data: buf.map((s) => [s.t, s.v[f] ?? null]) })),
  }), [buf, fields]);
  return (
    <Box>
      <Stack direction="row" spacing={1} alignItems="center" sx={{ mb: 1 }} useFlexGap flexWrap="wrap">
        <Chip size="small" color={live.status === 'open' ? 'success' : 'default'} label={live.status === 'open' ? 'LIVE · WebSocket' : `WebSocket ${live.status}`} />
        <Chip size="small" variant="outlined" label={`${buf.length} samples`} />
        <Autocomplete multiple size="small" limitTags={2} options={avail.length ? avail : ['p_kw', 'v_pu']} value={fields} onChange={(_, v) => setFields(v.slice(0, 2))} getOptionLabel={(k) => FIELD_LABELS[k] ?? k} sx={{ minWidth: 260 }} renderInput={(p) => <TextField {...p} label="Parameters (max 2)" />} />
      </Stack>
      {buf.length < 2 ? <Typography variant="body2" color="text.secondary" sx={{ py: 4, textAlign: 'center' }}>Waiting for live frames… (the simulator publishes every few seconds; the stream is throttled to ≤ 2 Hz)</Typography> : <EChart height={230} option={opt} ariaLabel="Live trend" />}
    </Box>
  );
}

/* ------------------------------------------------------------------------------------------------ asset detail */
function AssetDetail({ id, refetchMs, th }: { id: string; refetchMs: number | false; th: RmsThresholds }) {
  const q = useAssetDetail(id, refetchMs);
  const tr = useTimeRange();
  const [histFields, setHistFields] = useState<string[]>(['v_pu', 'p_kw']);
  const trend = useTrend(id, histFields, timeRangeParams(tr));
  const d = q.data;
  if (q.isLoading) return <LoadingState message="Loading live values…" />;
  if (q.isError || !d) return <ErrorState error={q.error} onRetry={() => q.refetch()} />;
  const nums = numericValues(d);
  const rows = Object.keys(FIELD_LABELS).filter((k) => nums[k] !== undefined);
  const g = (f: 'v_pu' | 'loading_pct' | 'pf' | 'freq_hz') => nums[f];
  const phase = (keys: string[]) => keys.map((k) => nums[k]);
  return (
    <Stack spacing={2}>
      <Stack direction="row" spacing={1} alignItems="center" useFlexGap flexWrap="wrap">
        <AssetLink asset={d.asset} />
        <StatusChip level={levelToStatus(d.level)} label={STATUS_LABELS[levelToStatus(d.level)]} />
        <DataClassBadge dataClass="measured" origin="simulator" compact />
        <Chip size="small" variant="outlined" label={`${d.stale ? 'STALE · ' : ''}updated ${Math.round(d.age_s)} s ago`} color={d.stale ? 'warning' : 'default'} />
        <Chip size="small" variant="outlined" label={`quality ${d.quality}`} />
      </Stack>
      <Typography variant="body2" color="text.secondary">{d.asset.name}{d.asset.feeder_id ? ` · feeder ${d.asset.feeder_id}` : ''}{d.asset.substation_id ? ` · ${d.asset.substation_id}` : ''}{d.asset.rated_kva ? ` · ${fmtVal('s_kva', d.asset.rated_kva)} kVA` : ''}</Typography>
      <Grid container spacing={1}>
        {(['v_pu', 'loading_pct', 'pf', 'freq_hz'] as const).filter((f) => g(f) !== undefined).map((f) => (
          <Grid key={f} size={{ xs: 6, md: 3 }}><EChart height={170} ariaLabel={`${f} gauge`} option={gaugeOption(gaugeSpec(f, th), g(f))} /></Grid>
        ))}
      </Grid>
      {nums.v_r !== undefined && (
        <Table size="small">
          <TableHead><TableRow><TableCell /><TableCell align="right">R</TableCell><TableCell align="right">Y</TableCell><TableCell align="right">B</TableCell><TableCell align="right">unbalance</TableCell></TableRow></TableHead>
          <TableBody>
            <TableRow><TableCell>Voltage [V]</TableCell>{phase(['v_r', 'v_y', 'v_b']).map((v, i) => <TableCell key={i} align="right" className="mono">{fmtVal('v_r', v)}</TableCell>)}<TableCell align="right" className="mono" sx={{ color: alertColor(d.classes.v_unbalance_pct) }}>{fmtVal('x', nums.v_unbalance_pct)} % <i>derived</i></TableCell></TableRow>
            {nums.i_r !== undefined && <TableRow><TableCell>Current [A]</TableCell>{phase(['i_r', 'i_y', 'i_b']).map((v, i) => <TableCell key={i} align="right" className="mono">{fmtVal('i_r', v)}</TableCell>)}<TableCell align="right" className="mono" sx={{ color: alertColor(d.classes.i_unbalance_pct) }}>{fmtVal('x', nums.i_unbalance_pct)} % <i>derived</i></TableCell></TableRow>}
          </TableBody>
        </Table>
      )}
      <Box>
        <Typography variant="subtitle2" sx={{ mb: 0.5 }}>Live trend</Typography>
        <LiveTrend assetId={id} />
      </Box>
      <Box>
        <Stack direction="row" spacing={1} alignItems="center" sx={{ mb: 0.5 }} useFlexGap flexWrap="wrap">
          <Typography variant="subtitle2">Historical trend</Typography>
          <Autocomplete multiple size="small" limitTags={2} options={rows} value={histFields} onChange={(_, v) => setHistFields(v.slice(0, 2))} getOptionLabel={(k) => FIELD_LABELS[k] ?? k} sx={{ minWidth: 260 }} renderInput={(p) => <TextField {...p} label="Parameters (max 2)" />} />
          <Chip size="small" variant="outlined" label="range follows the top-bar time filter" />
        </Stack>
        {trend.isLoading ? <LoadingState /> : trend.data && trend.data.points.length ? <EChart height={260} ariaLabel="Historical trend" option={trendOption(trend.data.points, histFields, trend.data.bands)} /> : <EmptyState title="No history in this range" />}
      </Box>
      <Table size="small">
        <TableHead><TableRow><TableCell>Parameter</TableCell><TableCell align="right">Value</TableCell><TableCell>Unit</TableCell><TableCell>Class</TableCell></TableRow></TableHead>
        <TableBody>{rows.map((k) => (
          <TableRow key={k}><TableCell>{FIELD_LABELS[k]}</TableCell><TableCell align="right" className="mono" sx={{ color: alertColor(d.classes[k]), fontWeight: alertColor(d.classes[k]) ? 600 : 400 }}>{fmtVal(k, nums[k])}</TableCell><TableCell>{FIELD_UNITS[k]}</TableCell>
            <TableCell>{d.classes[k] ? <StatusChip level={levelToStatus(d.classes[k])} label={d.classes[k] === 'normal' ? 'normal' : d.classes[k]} dot sx={{ height: 20 }} /> : '–'}</TableCell></TableRow>
        ))}</TableBody>
      </Table>
    </Stack>
  );
}

/* ------------------------------------------------------------------------------------------------ compare & rank */
function CompareRank({ selected, assetType }: { selected: string[]; assetType: string }) {
  const tr = useTimeRange();
  const [field, setField] = useState('p_kw');
  const [group, setGroup] = useState<'asset' | 'feeder' | 'substation'>('substation');
  const cmp = useRmsCompare(field, selected, timeRangeParams(tr));
  const rank = useRank(field, assetType, group);
  const fieldOpts = Object.keys(FIELD_LABELS).filter((k) => !['v_unbalance_pct', 'i_unbalance_pct', 'tap_pos'].includes(k));
  return (
    <Grid container spacing={2}>
      <Grid size={12}>
        <Stack direction="row" spacing={1.5} alignItems="center" useFlexGap flexWrap="wrap">
          <TextField select size="small" label="Parameter" value={field} onChange={(e) => setField(e.target.value)} sx={{ minWidth: 220 }}>{fieldOpts.map((k) => <MenuItem key={k} value={k}>{FIELD_LABELS[k]} [{FIELD_UNITS[k]}]</MenuItem>)}</TextField>
          <Chip size="small" variant="outlined" label="time range follows the top-bar filter" /><DataClassBadge dataClass="measured" origin="simulator" compact />
        </Stack>
      </Grid>
      <Grid size={{ xs: 12, lg: 7 }}>
        <Pane title="Asset-wise comparison" sub={selected.length ? `${selected.length} selected asset(s) — tick rows in the live table to add more (max 12)` : 'tick rows in the live table to compare assets'}>
          {selected.length === 0 ? <EmptyState title="No assets selected" description="Go to the Live table and tick two or more assets." /> : cmp.isLoading ? <LoadingState /> : cmp.isError ? <ErrorState error={cmp.error} /> : cmp.data ? (
            <EChart height={360} ariaLabel="Asset comparison" option={{
              grid: { left: 60, right: 24, top: 40, bottom: 56 }, legend: { top: 0, type: 'scroll' }, tooltip: { trigger: 'axis' }, dataZoom: [{ type: 'inside' }, { type: 'slider', height: 16, bottom: 8 }],
              xAxis: { type: 'time' }, yAxis: { type: 'value', name: FIELD_UNITS[field], scale: true },
              series: cmp.data.series.map((s, i) => ({ name: s.asset_id, type: 'line', showSymbol: false, data: s.points, ...(i === 0 && cmp.data!.bands.length ? { markLine: { silent: true, symbol: 'none', data: cmp.data!.bands.map((b) => ({ yAxis: b.value, name: b.label, lineStyle: { color: b.color, type: 'dashed' } })) } } : {}) })),
            }} />
          ) : null}
        </Pane>
      </Grid>
      <Grid size={{ xs: 12, lg: 5 }}>
        <Pane title={`${group === 'asset' ? 'Asset' : group === 'feeder' ? 'Feeder' : 'Substation'}-wise ranking`} sub={`latest ${FIELD_LABELS[field]?.toLowerCase()} · ${rank.data?.aggregation ?? ''} · ${ASSET_TYPES.find((a) => a.key === assetType)?.label}`} action={
          <ToggleButtonGroup exclusive size="small" value={group} onChange={(_, v) => v && setGroup(v)}><ToggleButton value="asset">Asset</ToggleButton><ToggleButton value="feeder">Feeder</ToggleButton><ToggleButton value="substation">Substation</ToggleButton></ToggleButtonGroup>
        }>
          {rank.isLoading ? <LoadingState /> : rank.isError ? <ErrorState error={rank.error} /> : rank.data && rank.data.items.length ? (
            <EChart height={360} ariaLabel="Ranking" option={{
              grid: { left: 110, right: 30, top: 10, bottom: 28 }, tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' } }, xAxis: { type: 'value', name: FIELD_UNITS[field] },
              yAxis: { type: 'category', inverse: true, data: rank.data.items.map((r) => r.id), axisLabel: { fontSize: 10 } },
              series: [{ type: 'bar', barMaxWidth: 14, data: rank.data.items.map((r) => ({ value: r.value, itemStyle: { color: r.color } })) }],
            }} />
          ) : <EmptyState title="No live values" description="Nothing to rank for this parameter and asset type (or all feeds are stale)." />}
        </Pane>
      </Grid>
    </Grid>
  );
}

/* ------------------------------------------------------------------------------------------------ page */
export default function RmsPage() {
  const cfg = useRmsConfig();
  const [tab, setTab] = useState<'live' | 'compare'>('live');
  const [assetType, setAssetType] = useState('feeder');
  const [substation, setSubstation] = useState('');
  const [feeder, setFeeder] = useState('');
  const [q, setQ] = useState('');
  const [onlyViol, setOnlyViol] = useState(false);
  const [level, setLevel] = useState<string>('');
  const [intervalS, setIntervalS] = useState<number | null>(null);
  const [paused, setPaused] = useState(false);
  const [focus, setFocus] = useState<string | null>(null);
  const [sel, setSel] = useState<GridRowSelectionModel>([]);
  const refreshS = intervalS ?? cfg.data?.refresh_interval_s ?? 5;
  const refetchMs = paused ? false : refreshS * 1000;
  const subs = useAssetsLookup('substation');
  const feeders = useAssetsLookup('feeder', substation);
  const latest = useRmsLatest({ asset_type: assetType, substation_id: substation || undefined, feeder_id: feeder || undefined, q: q || undefined, only_violations: onlyViol }, refetchMs);
  const th = cfg.data?.thresholds ?? latest.data?.thresholds;
  const items = useMemo(() => (latest.data?.items ?? []).filter((i) => !level || i.level === level), [latest.data, level]);
  useEffect(() => { if (!focus && items.length) setFocus(items[0].asset_id); }, [items, focus]);

  const cols: GridColDef<RmsItem>[] = useMemo(() => [
    { field: 'asset_id', headerName: 'Asset', width: 150, renderCell: (p) => <AssetLink asset={{ asset_id: p.row.asset_id, asset_type: p.row.asset_type }} /> },
    { field: 'level', headerName: 'Status', width: 120, renderCell: (p) => <StatusChip level={levelToStatus(p.row.level)} label={STATUS_LABELS[levelToStatus(p.row.level)]} /> },
    ...TABLE_FIELDS.map<GridColDef<RmsItem>>((f) => ({
      field: f, headerName: `${FIELD_LABELS[f] ?? f} ${FIELD_UNITS[f] ? `[${FIELD_UNITS[f]}]` : ''}`.trim(), width: f === 'v_ll_kv' ? 120 : 112, type: 'number', align: 'right', headerAlign: 'right',
      valueGetter: (_v, r) => { const v = r.values[f]; return typeof v === 'number' ? v : null; },
      renderCell: (p) => <Box component="span" className="mono" sx={{ color: p.row.stale ? 'text.disabled' : alertColor(p.row.classes[f]), fontWeight: alertColor(p.row.classes[f]) ? 700 : 400 }}>{fmtVal(f, p.value as number | null)}</Box>,
    })),
    { field: 'age_s', headerName: 'Age [s]', width: 80, type: 'number', valueFormatter: (v: number) => Math.round(v).toString() },
  ], []);
  const selected = (sel as (string | number)[]).map(String).slice(0, 12);

  return (
    <Box>
      <Stack direction="row" alignItems="center" spacing={1.5} useFlexGap flexWrap="wrap" sx={{ mb: 0.5 }}>
        <Typography variant="h5">Real-time RMS Monitoring</Typography>
        <DataClassBadge dataClass="measured" origin="simulator" />
      </Stack>
      <Typography variant="body2" color="text.secondary" sx={{ mb: 2, maxWidth: 980 }}>Live voltages, currents, frequency, power, power factor, energy, demand and THD from the RMS/SCADA feed. Values are <b>measured</b>; colours follow the configurable thresholds (Admin → Configuration). Stale feeds turn grey.</Typography>
      <Box sx={{ p: 2, mb: 2, border: 1, borderColor: 'divider', borderRadius: 1, bgcolor: 'background.paper' }}>
        <Stack direction="row" spacing={1.5} useFlexGap flexWrap="wrap" alignItems="center">
          <ToggleButtonGroup exclusive size="small" value={assetType} onChange={(_, v) => { if (v) { setAssetType(v); setFocus(null); setSel([]); setLevel(''); } }} aria-label="Asset type">
            {ASSET_TYPES.map((a) => <ToggleButton key={a.key} value={a.key}>{a.label}</ToggleButton>)}
          </ToggleButtonGroup>
          <TextField select size="small" label="Substation" value={substation} onChange={(e) => { setSubstation(e.target.value); setFeeder(''); }} sx={{ minWidth: 150 }}><MenuItem value="">All</MenuItem>{subs.data?.items.map((s) => <MenuItem key={s.asset_id} value={s.asset_id}>{s.asset_id}</MenuItem>)}</TextField>
          <TextField select size="small" label="Feeder" value={feeder} onChange={(e) => setFeeder(e.target.value)} sx={{ minWidth: 150 }}><MenuItem value="">All</MenuItem>{feeders.data?.items.map((s) => <MenuItem key={s.asset_id} value={s.asset_id}>{s.asset_id}</MenuItem>)}</TextField>
          <TextField size="small" label="Search" value={q} onChange={(e) => setQ(e.target.value)} sx={{ width: 160 }} />
          <FormControlLabel control={<Switch size="small" checked={onlyViol} onChange={(e) => setOnlyViol(e.target.checked)} />} label="Violations only" />
          <TextField select size="small" label="Refresh" value={refreshS} onChange={(e) => setIntervalS(Number(e.target.value))} sx={{ width: 110 }}>{(cfg.data?.refresh_options_s ?? [1, 2, 5, 10, 30, 60]).map((s) => <MenuItem key={s} value={s}>{s} s</MenuItem>)}</TextField>
          <FormControlLabel control={<Switch size="small" checked={paused} onChange={(e) => setPaused(e.target.checked)} />} label="Pause" />
          {latest.dataUpdatedAt ? <Chip size="small" variant="outlined" label={`updated ${new Date(latest.dataUpdatedAt).toLocaleTimeString()}`} /> : null}
        </Stack>
        <Stack direction="row" spacing={0.75} sx={{ mt: 1.5 }} useFlexGap flexWrap="wrap" alignItems="center">
          <Typography variant="caption" color="text.secondary">Filter by status:</Typography>
          <Chip size="small" clickable variant={level === '' ? 'filled' : 'outlined'} label={`All (${latest.data?.total ?? 0})`} onClick={() => setLevel('')} />
          {Object.entries(latest.data?.counts_by_level ?? {}).map(([k, n]) => <Chip key={k} size="small" clickable variant={level === k ? 'filled' : 'outlined'} onClick={() => setLevel(level === k ? '' : k)} label={`${STATUS_LABELS[levelToStatus(k)]} (${n})`} />)}
        </Stack>
      </Box>

      <Tabs value={tab} onChange={(_, v) => setTab(v)} sx={{ mb: 2, borderBottom: 1, borderColor: 'divider' }}><Tab value="live" label="Live table & asset detail" /><Tab value="compare" label={`Compare & rank${selected.length ? ` (${selected.length})` : ''}`} /></Tabs>

      {tab === 'live' && (
        <Grid container spacing={2}>
          <Grid size={{ xs: 12, xl: focus ? 7 : 12 }}>
            {latest.isError ? <ErrorState error={latest.error} onRetry={() => latest.refetch()} /> : (
              <Box sx={{ height: 620 }}>
                <DataGrid<RmsItem> rows={items} columns={cols} getRowId={(r) => r.asset_id} loading={latest.isLoading} density="compact" checkboxSelection disableRowSelectionOnClick
                  rowSelectionModel={sel} onRowSelectionModelChange={setSel} onRowClick={(p) => setFocus(p.row.asset_id)} getRowClassName={(p) => (p.row.asset_id === focus ? 'rms-focus' : '')}
                  initialState={{ pagination: { paginationModel: { pageSize: 50 } } }} pageSizeOptions={[25, 50, 100]}
                  slots={{ noRowsOverlay: () => <EmptyState title="No telemetry" description="No assets of this type are reporting (yet). Start the simulator / check the Integration Hub." /> }}
                  sx={{ border: 1, borderColor: 'divider', '& .MuiDataGrid-columnHeaders': { backgroundColor: 'background.default' }, '& .MuiDataGrid-row': { cursor: 'pointer' }, '& .rms-focus': { backgroundColor: 'action.selected' } }} />
              </Box>
            )}
            {latest.data && latest.data.total === 0 && !latest.isLoading && <Alert severity="info" sx={{ mt: 1 }}>No assets match. Try another asset type or clear the filters.</Alert>}
          </Grid>
          {focus && th && (
            <Grid size={{ xs: 12, xl: 5 }}>
              <Pane title="Asset detail" sub="click any row to inspect it"><AssetDetail id={focus} refetchMs={refetchMs} th={th} /></Pane>
            </Grid>
          )}
        </Grid>
      )}
      {tab === 'compare' && <CompareRank selected={selected} assetType={assetType} />}
    </Box>
  );
}
