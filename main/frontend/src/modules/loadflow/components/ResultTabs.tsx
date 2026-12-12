import { Alert, Card, CardContent, CardHeader, Chip, FormControlLabel, MenuItem, Stack, Switch, Table, TableBody, TableCell, TableHead, TableRow, TextField, ToggleButton, ToggleButtonGroup, Typography } from '@mui/material';
import Grid from '@mui/material/Grid2';
import { useMemo, useState } from 'react';
import { AssetLink } from '@/components/AssetLink';
import { EChart } from '@/components/EChart';
import { DataClassBadge } from '@/components/DataClassBadge';
import { EmptyState, ErrorState, LoadingState } from '@/components/States';
import { StatCard } from '@/components/StatCard';
import type { StatusLevel } from '@/lib/status';
import { useProfile, type BusRow, type LineRow, type LoadAttribution, type LoadRow, type RunView, type TrafoRow } from '../api';
import { fmt, levelColor, levelToStatus, loadingBarOption, mwToKw, voltageProfileOption } from '../helpers';
import { ClientGrid, levelCol, numCol } from './ClientGrid';

const Pane = ({ title, sub, children, action }: { title: string; sub?: string; children: React.ReactNode; action?: React.ReactNode }) => (
  <Card variant="outlined">
    <CardHeader title={title} subheader={sub} action={action} titleTypographyProps={{ variant: 'subtitle1' }} subheaderTypographyProps={{ variant: 'caption' }} sx={{ pb: 0 }} />
    <CardContent>{children}</CardContent>
  </Card>
);
const worst = (rows: { level: string }[]): StatusLevel => {
  const rank: Record<StatusLevel, number> = { normal: 0, nocomms: 0, deenergised: 0, warning: 1, high: 2, critical: 3 };
  return rows.reduce<StatusLevel>((w, r) => (rank[levelToStatus(r.level)] > rank[w] ? levelToStatus(r.level) : w), 'normal');
};

/* ================================================================================================ overview */
export function OverviewTab({ run }: { run: RunView }) {
  const r = run.result;
  const s = r.summary;
  const pb = r.power_balance;
  if (!run.converged) {
    return (
      <Alert severity="error">
        The load flow did not converge: {r.errors.map((e) => e.message).join('; ') || 'unknown reason'}. {r.warnings.slice(0, 3).join(' ')}
      </Alert>
    );
  }
  const violCols = [
    levelCol('level', 'Level', 120),
    { field: 'type', headerName: 'Type', width: 130 },
    { field: 'element', headerName: 'Element', flex: 1, minWidth: 160 },
    { field: 'asset_id', headerName: 'Asset', width: 130, renderCell: (p: { value?: string | null }) => (p.value ? <AssetLink asset={{ asset_id: p.value }} /> : null) },
    { field: 'value', headerName: 'Value', width: 100, type: 'number' as const, valueFormatter: (v: number) => fmt(v, 3) },
    { field: 'limit', headerName: 'Limit', width: 90, type: 'number' as const },
    { field: 'unit', headerName: 'Unit', width: 70 },
  ];
  return (
    <Stack spacing={2}>
      <Grid container spacing={2}>
        <Grid size={{ xs: 6, md: 3 }}><StatCard label="Load served" value={fmt(s.total_load_mw, 2)} unit="MW" caption={`${fmt(s.total_load_mvar, 2)} MVAr`} dataClass="calculated" /></Grid>
        <Grid size={{ xs: 6, md: 3 }}><StatCard label="Active losses" value={fmt(s.losses_mw * 1000, 0)} unit="kW" caption={`${fmt(pb.loss_pct_of_generation, 2)} % of generation · ${fmt(s.losses_mvar, 2)} MVAr`} dataClass="calculated" /></Grid>
        <Grid size={{ xs: 6, md: 3 }}><StatCard label="Voltage range" value={`${fmt(s.min_vm_pu, 3)} – ${fmt(s.max_vm_pu, 3)}`} unit="pu" status={worst(r.bus_results.filter((b) => b.status === 'energized'))} caption={`${s.n_de_energized_buses} de-energised buses`} dataClass="calculated" /></Grid>
        <Grid size={{ xs: 6, md: 3 }}><StatCard label="Max loading" value={`${fmt(s.max_line_loading_pct, 0)} / ${fmt(s.max_trafo_loading_pct, 0)}`} unit="% line / trafo" status={worst([...r.line_results, ...r.trafo_results].filter((x) => x.status === 'energized'))} caption={`${s.n_violations} violations · ${s.n_critical} critical`} dataClass="calculated" /></Grid>
      </Grid>
      <Grid container spacing={2}>
        <Grid size={{ xs: 12, md: 5 }}>
          <Pane title="Network power balance" sub={`converged in ${r.iterations ?? '–'} iterations · ${String(r.options.algorithm)}`} action={<DataClassBadge dataClass="calculated" compact />}>
            <Table size="small">
              <TableHead>
                <TableRow><TableCell /><TableCell align="right">P [MW]</TableCell><TableCell align="right">Q [MVAr]</TableCell></TableRow>
              </TableHead>
              <TableBody>
                <TableRow><TableCell>Sources (grid + DER)</TableCell><TableCell align="right" className="mono">{fmt(pb.generation_mw, 4)}</TableCell><TableCell align="right" className="mono">{fmt(pb.generation_mvar, 4)}</TableCell></TableRow>
                <TableRow><TableCell>Load served</TableCell><TableCell align="right" className="mono">{fmt(pb.load_mw, 4)}</TableCell><TableCell align="right" className="mono">{fmt(pb.load_mvar, 4)}</TableCell></TableRow>
                <TableRow><TableCell>Losses (lines + transformers)</TableCell><TableCell align="right" className="mono">{fmt(pb.losses_mw, 4)}</TableCell><TableCell align="right" className="mono">{fmt(pb.losses_mvar, 4)}</TableCell></TableRow>
                <TableRow><TableCell sx={{ fontWeight: 600 }}>Mismatch (must be ≈ 0)</TableCell><TableCell align="right" className="mono" sx={{ fontWeight: 600 }}>{pb.mismatch_mw.toExponential(1)}</TableCell><TableCell align="right" className="mono" sx={{ fontWeight: 600 }}>{pb.mismatch_mvar.toExponential(1)}</TableCell></TableRow>
                {pb.unserved_load_mw > 0 && <TableRow><TableCell>Unserved load (de-energised)</TableCell><TableCell align="right" className="mono" sx={{ color: 'error.main' }}>{fmt(pb.unserved_load_mw, 4)}</TableCell><TableCell /></TableRow>}
              </TableBody>
            </Table>
          </Pane>
        </Grid>
        <Grid size={{ xs: 12, md: 7 }}>
          <Pane title="Violations against operating limits" sub={`voltage band ${r.limits.voltage_normal_low}–${r.limits.voltage_normal_high} pu · loading ≥ ${r.limits.loading_normal_max} % warns, > ${r.limits.loading_high_max} % overload`}>
            {r.violations.length === 0 ? (
              <Typography variant="body2" color="text.secondary">No violations — all energised buses, lines and transformers are within the configured limits.</Typography>
            ) : (
              <ClientGrid rows={r.violations.map((v, i) => ({ ...v, id: `${v.element}-${i}` }))} columns={violCols} getRowId={(x: { id: string }) => x.id} height={Math.min(380, 110 + r.violations.length * 36)} pageSize={10} />
            )}
          </Pane>
        </Grid>
      </Grid>
    </Stack>
  );
}

/* ================================================================================================ voltage profile */
export function ProfileTab({ run, studyId }: { run: RunView; studyId: string | null }) {
  const feeders = useMemo(() => Array.from(new Set(run.result.line_results.filter((l) => l.in_focus !== false).map((l) => l.feeder_id).filter(Boolean) as string[])).sort(), [run]);
  const [feeder, setFeeder] = useState<string>(() => (run.scope.scope === 'feeder' && run.scope.scope_id ? run.scope.scope_id : ''));
  const sel = feeder || feeders[0] || '';
  const prof = useProfile(studyId, sel);
  const lowest = useMemo(
    () => run.result.bus_results.filter((b) => b.status === 'energized' && b.vm_pu !== null && b.in_focus !== false && b.vn_kv > 1).sort((a, b) => (a.vm_pu as number) - (b.vm_pu as number)).slice(0, 15),
    [run],
  );
  const lim = run.result.limits;
  return (
    <Grid container spacing={2}>
      <Grid size={{ xs: 12, lg: 7 }}>
        <Pane title="Voltage profile along the feeder" sub="source → farthest/lowest point · green band = normal, shaded = warning" action={
          <TextField select size="small" label="Feeder" value={sel} onChange={(e) => setFeeder(e.target.value)} sx={{ minWidth: 180 }}>
            {feeders.map((f) => <MenuItem key={f} value={f}>{f}</MenuItem>)}
          </TextField>
        }>
          {prof.isLoading ? <LoadingState message="Tracing the feeder path…" minHeight={300} /> : prof.isError ? <ErrorState error={prof.error} onRetry={() => prof.refetch()} /> : prof.data ? (
            <>
              <EChart option={voltageProfileOption(prof.data, lim)} height={340} ariaLabel="Voltage profile" />
              <Stack direction="row" spacing={1} sx={{ mt: 1 }} useFlexGap flexWrap="wrap">
                <Chip size="small" label={`lowest ${fmt(prof.data.min_vm_pu, 4)} pu`} />
                <Chip size="small" variant="outlined" label={`end bus ${prof.data.end_bus}`} />
                <DataClassBadge dataClass="calculated" compact />
              </Stack>
            </>
          ) : <EmptyState title="Select a feeder" />}
        </Pane>
      </Grid>
      <Grid size={{ xs: 12, lg: 5 }}>
        <Pane title="Lowest 11 kV-level voltages" sub="buses with the largest voltage drop in this study">
          <EChart height={340} ariaLabel="Lowest voltages" option={{
            grid: { left: 130, right: 24, top: 10, bottom: 28 },
            tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' }, valueFormatter: (v: unknown) => Number(v).toFixed(4) },
            xAxis: { type: 'value', min: Math.min(0.9, ...lowest.map((b) => b.vm_pu as number)) - 0.01, name: 'V [pu]' },
            yAxis: { type: 'category', inverse: true, data: lowest.map((b) => b.bus), axisLabel: { fontSize: 10 } },
            series: [{ type: 'bar', barMaxWidth: 14, data: lowest.map((b) => ({ value: b.vm_pu, itemStyle: { color: levelColor(b.level) } })), markLine: { silent: true, symbol: 'none', data: [{ xAxis: lim.voltage_normal_low, lineStyle: { color: lim.colours.warning } }] } }],
          }} />
        </Pane>
      </Grid>
    </Grid>
  );
}

/* ================================================================================================ tables */
export function TablesTab({ run }: { run: RunView }) {
  const [which, setWhich] = useState<'bus' | 'line' | 'trafo' | 'load'>('bus');
  const [focusOnly, setFocusOnly] = useState(true);
  const r = run.result;
  const hasFocus = Object.values(run.focus_counts).some((n) => n > 0) && run.scope.scope !== 'network';
  const f = <T extends { in_focus?: boolean }>(rows: T[]) => (focusOnly && hasFocus ? rows.filter((x) => x.in_focus !== false) : rows);

  const busCols = [
    { field: 'bus', headerName: 'Bus', width: 160 }, { field: 'name', headerName: 'Name', flex: 1, minWidth: 180 },
    numCol('vn_kv', 'Vn [kV]', 3, 90), numCol('vm_pu', 'V [pu]', 4, 100), numCol('vm_kv', 'V [kV]', 3, 100), numCol('va_deg', 'Angle [°]', 3, 100),
    numCol('p_mw', 'P inj [MW]', 4, 110), levelCol(),
  ];
  const lineCols = [
    { field: 'line', headerName: 'Line', width: 190 }, { field: 'feeder_id', headerName: 'Feeder', width: 120 },
    { field: 'from_bus', headerName: 'From', width: 150 }, { field: 'to_bus', headerName: 'To', width: 150 },
    numCol('p_from_mw', 'P from [MW]', 4, 115), numCol('q_from_mvar', 'Q from [MVAr]', 4, 120), numCol('pl_mw', 'P loss [MW]', 5, 115),
    numCol('ql_mvar', 'Q loss [MVAr]', 5, 120), numCol('i_ka', 'I [kA]', 4, 90), numCol('loading_percent', 'Loading [%]', 1, 110), levelCol(),
  ];
  const trafoCols = [
    { field: 'trafo', headerName: 'Transformer', width: 150 }, { field: 'kind', headerName: 'Kind', width: 110 }, { field: 'feeder_id', headerName: 'Feeder', width: 120 },
    numCol('sn_mva', 'Sn [MVA]', 3, 90), numCol('tap_pos', 'Tap', 0, 70), numCol('p_hv_mw', 'P HV [MW]', 4, 105), numCol('q_hv_mvar', 'Q HV [MVAr]', 4, 110),
    numCol('p_lv_mw', 'P LV [MW]', 4, 105), numCol('pl_mw', 'P loss [MW]', 5, 110), numCol('loading_percent', 'Loading [%]', 1, 110), levelCol(),
  ];
  const loadCols = [
    { field: 'load', headerName: 'Load', width: 170 }, { field: 'asset_id', headerName: 'Asset', width: 120, renderCell: (p: { value?: string | null }) => (p.value ? <AssetLink asset={{ asset_id: p.value, asset_type: 'distribution_transformer' }} /> : null) },
    { field: 'feeder_id', headerName: 'Feeder', width: 120 }, numCol('p_mw', 'P [MW]', 4, 110), numCol('q_mvar', 'Q [MVAr]', 4, 110),
    { field: 'served', headerName: 'Served', width: 90, type: 'boolean' as const },
  ];
  return (
    <Stack spacing={1.5}>
      <Stack direction="row" spacing={2} alignItems="center" useFlexGap flexWrap="wrap">
        <ToggleButtonGroup exclusive size="small" value={which} onChange={(_, v) => v && setWhich(v)}>
          <ToggleButton value="bus">Buses ({f(r.bus_results).length})</ToggleButton>
          <ToggleButton value="line">Lines ({f(r.line_results).length})</ToggleButton>
          <ToggleButton value="trafo">Transformers ({f(r.trafo_results).length})</ToggleButton>
          <ToggleButton value="load">Loads ({f(r.load_results).length})</ToggleButton>
        </ToggleButtonGroup>
        {hasFocus && <FormControlLabel control={<Switch size="small" checked={focusOnly} onChange={(e) => setFocusOnly(e.target.checked)} />} label="Selected scope only" />}
        <DataClassBadge dataClass="calculated" compact />
      </Stack>
      {which === 'bus' && <ClientGrid rows={f(r.bus_results)} columns={busCols} getRowId={(x: BusRow) => x.bus} height={520} initialSort={[{ field: 'vm_pu', sort: 'asc' }]} />}
      {which === 'line' && <ClientGrid rows={f(r.line_results)} columns={lineCols} getRowId={(x: LineRow) => x.line} height={520} initialSort={[{ field: 'loading_percent', sort: 'desc' }]} />}
      {which === 'trafo' && <ClientGrid rows={f(r.trafo_results)} columns={trafoCols} getRowId={(x: TrafoRow) => x.trafo} height={520} initialSort={[{ field: 'loading_percent', sort: 'desc' }]} />}
      {which === 'load' && <ClientGrid rows={f(r.load_results)} columns={loadCols} getRowId={(x: LoadRow) => x.load} height={520} initialSort={[{ field: 'p_mw', sort: 'desc' }]} />}
    </Stack>
  );
}

/* ================================================================================================ flows & losses */
export function FlowsTab({ run }: { run: RunView }) {
  const r = run.result;
  const lim = r.limits;
  const focus = (x: { in_focus?: boolean }) => x.in_focus !== false;
  const trafos = r.trafo_results.filter((t) => t.status === 'energized' && focus(t));
  const topT = [...trafos].sort((a, b) => (b.loading_percent ?? 0) - (a.loading_percent ?? 0));
  const feederLines = useMemo(() => Array.from(new Set(r.line_results.filter(focus).map((l) => l.feeder_id).filter(Boolean) as string[])).sort(), [r]);
  const [feeder, setFeeder] = useState('');
  const fsel = feeder || feederLines[0] || '';
  const lines = r.line_results.filter((l) => l.feeder_id === fsel && l.status === 'energized');
  const fl = [...r.losses.by_feeder].filter((x) => feederLines.includes(x.feeder_id) || run.scope.scope === 'network').sort((a, b) => b.p_mw - a.p_mw);
  const topFl = fl.slice(0, 15);
  return (
    <Grid container spacing={2}>
      <Grid size={{ xs: 12, lg: 6 }}>
        <Pane title="Transformer loading" sub="top 25 — colour = loading class, lines = configured limits" action={<DataClassBadge dataClass="calculated" compact />}>
          <EChart height={400} ariaLabel="Transformer loading" option={loadingBarOption(topT.map((t) => ({ id: t.trafo, v: t.loading_percent, level: t.level })), lim)} />
        </Pane>
      </Grid>
      <Grid size={{ xs: 12, lg: 6 }}>
        <Pane title="Active and reactive power flow along the feeder" sub="sending-end P and Q of each line section, in order of supply" action={
          <TextField select size="small" label="Feeder" value={fsel} onChange={(e) => setFeeder(e.target.value)} sx={{ minWidth: 170 }}>{feederLines.map((f) => <MenuItem key={f} value={f}>{f}</MenuItem>)}</TextField>
        }>
          <EChart height={400} ariaLabel="Line power flow" option={{
            grid: { left: 60, right: 56, top: 36, bottom: 70 }, legend: { top: 0 }, tooltip: { trigger: 'axis' },
            xAxis: { type: 'category', data: lines.map((l) => l.to_bus.replace(/\.HV$|\.HEAD$/, '')), axisLabel: { rotate: 35, fontSize: 10 } },
            yAxis: [{ type: 'value', name: 'P [MW]' }, { type: 'value', name: 'Q [MVAr]', splitLine: { show: false } }],
            series: [
              { name: 'P from', type: 'bar', data: lines.map((l) => l.p_from_mw), itemStyle: { color: '#3b9dff' } },
              { name: 'Q from', type: 'line', yAxisIndex: 1, data: lines.map((l) => l.q_from_mvar), itemStyle: { color: '#c77dff' }, symbolSize: 7 },
            ],
          }} />
        </Pane>
      </Grid>
      <Grid size={{ xs: 12, lg: 6 }}>
        <Pane title="Loss distribution by feeder" sub={`top 15 — line (I²R) + distribution-transformer losses · total ${fmt(r.losses.total_p_mw * 1000, 0)} kW / ${fmt(r.losses.total_q_mvar * 1000, 0)} kVAr`}>
          <EChart height={380} ariaLabel="Losses by feeder" option={{
            grid: { left: 54, right: 20, top: 36, bottom: 70 }, legend: { top: 0 }, tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' }, valueFormatter: (v: unknown) => `${Number(v).toFixed(2)} kW` },
            xAxis: { type: 'category', data: topFl.map((x) => x.feeder_id), axisLabel: { rotate: 40, fontSize: 10 } }, yAxis: { type: 'value', name: 'kW' },
            series: [{ name: 'Lines', type: 'bar', stack: 'l', data: topFl.map((x) => (mwToKw(x.line_p_mw) as number)), itemStyle: { color: '#f08a24' } },
                     { name: 'Distribution transformers', type: 'bar', stack: 'l', data: topFl.map((x) => (mwToKw(x.trafo_p_mw) as number)), itemStyle: { color: '#3b9dff' } }],
          }} />
        </Pane>
      </Grid>
      <Grid size={{ xs: 12, lg: 6 }}>
        <Pane title="Share of losses" sub="by element class">
          <EChart height={380} ariaLabel="Loss share" option={{
            tooltip: { trigger: 'item', valueFormatter: (v: unknown) => `${Number(v).toFixed(2)} kW` }, legend: { bottom: 0 },
            series: [{ type: 'pie', radius: ['38%', '66%'], label: { formatter: '{b}\n{d}%' }, data: [
              { name: 'Lines (I²R)', value: r.line_results.reduce((a, l) => a + (l.pl_mw ?? 0), 0) * 1000 },
              { name: 'Distribution transformers', value: r.trafo_results.filter((t) => t.kind === 'distribution').reduce((a, t) => a + (t.pl_mw ?? 0), 0) * 1000 },
              { name: 'Power transformers', value: r.trafo_results.filter((t) => t.kind === 'power').reduce((a, t) => a + (t.pl_mw ?? 0), 0) * 1000 },
            ] }],
          }} />
        </Pane>
      </Grid>
      <Grid size={12}>
        <Pane title="Losses by feeder (table)">
          <ClientGrid rows={fl} getRowId={(x) => x.feeder_id} height={360} initialSort={[{ field: 'p_mw', sort: 'desc' }]} columns={[
            { field: 'feeder_id', headerName: 'Feeder', width: 150, renderCell: (p) => <AssetLink asset={{ asset_id: String(p.value), asset_type: 'feeder' }} /> },
            { ...numCol('line_p_mw', 'Line [MW]', 4, 110) }, { ...numCol('trafo_p_mw', 'DT [MW]', 4, 110) }, { ...numCol('p_mw', 'Total [MW]', 4, 110) },
            { ...numCol('q_mvar', 'Q [MVAr]', 4, 110) }, { ...numCol('load_mw', 'Load [MW]', 3, 110) }, { ...numCol('loss_pct', 'Loss [%]', 2, 100) },
          ]} />
        </Pane>
      </Grid>
    </Grid>
  );
}

/* ================================================================================================ source-wise */
export function SourcesTab({ run }: { run: RunView }) {
  const r = run.result;
  const sources = r.source_contribution.filter((s) => s.kind === 'grid' || Math.abs(s.p_mw) > 1e-9);
  const ids = useMemo(() => Array.from(new Set(r.load_attribution.flatMap((a) => a.sources.map((s) => s.source)))), [r]);
  const focusLoads = new Set(r.load_results.filter((l) => l.in_focus !== false).map((l) => l.load));
  const att = r.load_attribution.filter((a) => focusLoads.has(a.load));
  const rows = att.map((a) => ({ id: a.load, asset_id: a.asset_id, p_mw: a.p_mw, ...Object.fromEntries(a.sources.map((s) => [`s_${s.source}`, s.share_pct])) } as Record<string, unknown> & { id: string }));
  const cols = [
    { field: 'asset_id', headerName: 'Asset (DT)', width: 140, renderCell: (p: { value?: string | null }) => (p.value ? <AssetLink asset={{ asset_id: p.value, asset_type: 'distribution_transformer' }} /> : null) },
    { ...numCol('p_mw', 'Consumption [MW]', 4, 150) },
    ...ids.map((s) => ({ field: `s_${s}`, headerName: `${s} [%]`, width: 130, type: 'number' as const, valueFormatter: (v: number | null) => (v === null || v === undefined ? '–' : fmt(v, 1)) })),
  ];
  const kinds: Record<string, string> = { grid: '#3b9dff', solar: '#f2b134', bess: '#2e9e5b', wind: '#7bd3ea', other: '#8b95a1' };
  const byKind: Record<string, number> = {};
  sources.forEach((s) => { byKind[s.kind] = (byKind[s.kind] ?? 0) + Math.max(s.p_mw, 0); });
  return (
    <Grid container spacing={2}>
      <Grid size={{ xs: 12, md: 5 }}>
        <Pane title="Power source mix" sub="which sources supply the load (flow tracing)" action={<DataClassBadge dataClass="calculated" compact />}>
          <EChart height={300} ariaLabel="Source mix" option={{
            tooltip: { trigger: 'item', valueFormatter: (v: unknown) => `${Number(v).toFixed(3)} MW` }, legend: { bottom: 0 },
            series: [{ type: 'pie', radius: ['40%', '68%'], label: { formatter: '{b}\n{d}%' }, data: Object.entries(byKind).map(([k, v]) => ({ name: k, value: v, itemStyle: { color: kinds[k] } })) }],
          }} />
        </Pane>
      </Grid>
      <Grid size={{ xs: 12, md: 7 }}>
        <Pane title="Sources" sub="generation, the load each source serves and the losses attributed to it">
          <ClientGrid rows={sources} getRowId={(x) => x.source} height={300} columns={[
            { field: 'source', headerName: 'Source', width: 140 }, { field: 'kind', headerName: 'Kind', width: 90 }, { ...numCol('p_mw', 'P [MW]', 4, 100) }, { ...numCol('q_mvar', 'Q [MVAr]', 4, 105) },
            { ...numCol('share_pct', 'Share [%]', 1, 95) }, { ...numCol('served_load_mw', 'Serves [MW]', 4, 115) }, { ...numCol('loss_mw', 'Loss [MW]', 4, 105) },
          ]} />
        </Pane>
      </Grid>
      <Grid size={12}>
        <Pane title="Source-wise consumption per asset" sub="share of each distribution transformer's consumption supplied by each source (grid vs solar/BESS) — flow tracing on the load-flow solution">
          {ids.length <= 1 && <Alert severity="info" sx={{ mb: 1 }}>Only one source is injecting in this snapshot (DER output is zero, e.g. at night), so every asset is 100 % grid-supplied. Run a daytime historical snapshot to see solar sharing.</Alert>}
          <ClientGrid rows={rows} columns={cols} getRowId={(x: { id: string }) => x.id} height={420} initialSort={[{ field: 'p_mw', sort: 'desc' }]} />
        </Pane>
      </Grid>
    </Grid>
  );
}

/* ================================================================================================ assumptions */
export function AssumptionsTab({ run }: { run: RunView }) {
  const snap = run.snapshot;
  return (
    <Grid container spacing={2}>
      <Grid size={{ xs: 12, md: 6 }}>
        <Pane title="How this model was built" sub="calculated results are only as good as these inputs" action={<DataClassBadge dataClass="calculated" compact />}>
          <Stack spacing={0.75} component="ul" sx={{ pl: 2, m: 0 }}>
            {[...run.assumptions, 'Topology = the registry\'s current switch states; loads, slack voltage and tap positions = telemetry at the snapshot time.',
              'Loading % is current-based (pandapower) — not S / rating.'].map((a, i) => <Typography component="li" variant="body2" key={i}>{a}</Typography>)}
          </Stack>
        </Pane>
      </Grid>
      <Grid size={{ xs: 12, md: 6 }}>
        <Pane title="Telemetry snapshot">
          <Table size="small"><TableBody>
            {[['Mode', snap.mode], ['Requested time', snap.requested_ts ?? 'latest'], ['Newest sample used', snap.newest_sample ?? '–'], ['Oldest sample used', snap.oldest_sample ?? '–'],
              ['Tolerance', `${snap.tolerance_min} min`], ['Assets with telemetry', snap.telemetry_assets], ['DT loads from measurements', `${snap.dt_loads_measured} / ${snap.dt_loads_total}`]].map(([k, v]) => (
              <TableRow key={String(k)}><TableCell>{k}</TableCell><TableCell className="mono" align="right">{String(v)}</TableCell></TableRow>
            ))}
          </TableBody></Table>
        </Pane>
      </Grid>
      <Grid size={12}>
        <Pane title={`Data fallbacks (${run.fallbacks.length})`} sub="elements for which measured data was missing and a documented fallback was used — flagged, never hidden">
          {run.fallbacks.length === 0 ? <Typography variant="body2" color="text.secondary">None — every element used measured data or registry attributes.</Typography> : (
            <ClientGrid rows={run.fallbacks.map((f, i) => ({ id: i, ...f }))} getRowId={(x) => x.id} height={Math.min(360, 110 + run.fallbacks.length * 36)} columns={[{ field: 'element', headerName: 'Element', width: 220 }, { field: 'reason', headerName: 'Reason', flex: 1, minWidth: 360 }]} />
          )}
          {run.warnings.length > 0 && <Alert severity="warning" sx={{ mt: 1 }}>{run.warnings.slice(0, 5).join(' · ')}</Alert>}
        </Pane>
      </Grid>
    </Grid>
  );
}

export { Pane };
export type { LoadAttribution };
