import { Box, MenuItem, Paper, Stack, Table, TableBody, TableCell, TableHead, TableRow, TextField, Typography } from '@mui/material';
import { useMemo, useState } from 'react';
import { DataClassBadge } from '@/components/DataClassBadge';
import { EChart } from '@/components/EChart';
import { ErrorState } from '@/components/States';
import { StatCard } from '@/components/StatCard';
import { useApiQuery } from '@/hooks/useApi';
import { STATUS_COLORS } from '@/lib/status';
import { Caption, ScopeSelect, SevChip, WindowBanner, fmtKwh, fmtPct, fmtNum, sankeySeries, useAnalyticsRange } from './analytics';
import type { LossSummary, LossTrend, RegionRow, SankeyData } from './types';

export function OverviewTab() {
  const range = useAnalyticsRange();
  const [scope, setScope] = useState('network');
  const [depth, setDepth] = useState('auto');
  const [group, setGroup] = useState<'region' | 'zone' | 'circle' | 'division'>('zone');
  const sum = useApiQuery<LossSummary>('/analytics/losses/summary', { ...range, scope }, { refetchInterval: 60_000 });
  const sk = useApiQuery<SankeyData>('/analytics/losses/sankey', { ...range, scope, ...(depth !== 'auto' ? { depth } : {}) });
  const tr = useApiQuery<LossTrend>('/analytics/losses/trend', range);
  const s = sum.data;
  const k = s?.kpis;

  const sankey = useMemo(() => {
    if (!sk.data) return null;
    const ss = sankeySeries(sk.data.nodes, sk.data.links);
    return {
      tooltip: { trigger: 'item' as const, formatter: (p: any) => (p.dataType === 'edge' ? `${ss.label(p.data.source)} → ${ss.label(p.data.target)}<br/><b>${fmtKwh(p.data.value)}</b>` : `${ss.label(p.name)}`) },
      series: [{ type: 'sankey' as const, data: ss.data, links: ss.links, nodeAlign: 'left' as const, emphasis: { focus: 'adjacency' as const }, nodeGap: 8, lineStyle: { color: 'gradient' as const, curveness: 0.5, opacity: 0.45 },
        label: { fontSize: 10, formatter: (p: any) => ss.label(p.name) }, left: 8, right: 150, top: 8, bottom: 8 }],
    };
  }, [sk.data]);

  const trend = useMemo(() => {
    if (!tr.data) return null;
    const p = tr.data.points;
    return {
      grid: { left: 56, right: 56, top: 36, bottom: 32 }, tooltip: { trigger: 'axis' as const }, legend: { top: 0, type: 'scroll' as const },
      xAxis: { type: 'category' as const, data: p.map((x) => (tr.data!.bucket === 'day' ? x.t : new Date(x.t).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }))) },
      yAxis: [{ type: 'value' as const, name: 'kWh' }, { type: 'value' as const, name: '% of input', axisLabel: { formatter: '{value}%' } }],
      series: [
        { name: 'PTR stage', type: 'bar' as const, stack: 'loss', data: p.map((x) => x.ptr_stage_kwh), itemStyle: { color: '#3b9dff' } },
        { name: 'HT line stage', type: 'bar' as const, stack: 'loss', data: p.map((x) => x.ht_line_stage_kwh), itemStyle: { color: '#f59e0b' } },
        { name: 'DT + LT stage', type: 'bar' as const, stack: 'loss', data: p.map((x) => x.dt_lt_stage_kwh), itemStyle: { color: '#a78bfa' } },
        { name: 'Loss % of input', type: 'line' as const, yAxisIndex: 1, data: p.map((x) => x.loss_pct), itemStyle: { color: STATUS_COLORS.critical } },
        { name: 'Technical est. %', type: 'line' as const, yAxisIndex: 1, data: p.map((x) => x.technical_est_pct), lineStyle: { type: 'dashed' as const }, itemStyle: { color: STATUS_COLORS.warning } },
      ],
    };
  }, [tr.data]);

  if (sum.isError) return <ErrorState error={sum.error} onRetry={() => sum.refetch()} />;
  const tb = k?.technical_breakdown ?? {};
  const regs: RegionRow[] = s?.regions?.[group] ?? [];
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
      <Stack direction="row" spacing={1.5} sx={{ alignItems: 'center', flexWrap: 'wrap', rowGap: 1 }}>
        <ScopeSelect value={scope} onChange={setScope} />
        <Box sx={{ flex: 1 }} />
      </Stack>
      <WindowBanner window={s?.window} warnings={s?.warnings} />
      <Box sx={{ display: 'grid', gridTemplateColumns: { xs: 'repeat(2, 1fr)', md: 'repeat(3, 1fr)', xl: 'repeat(6, 1fr)' }, gap: 1.5 }}>
        <StatCard label="Input energy" value={k ? fmtKwh(k.input_kwh) : null} loading={sum.isLoading} dataClass="measured" caption={s?.scope.name} />
        <StatCard label="Billed (pro-rated)" value={k ? fmtKwh(k.billed_kwh) : null} loading={sum.isLoading} dataClass="calculated" caption={s ? `billing ${s.billing.month}` : undefined} />
        <StatCard label="Total loss" value={k ? fmtPct(k.total_loss_pct) : null} loading={sum.isLoading} dataClass="calculated" status={k?.severity === 'critical' ? 'critical' : k?.severity === 'warning' ? 'warning' : k?.severity === 'normal' ? 'normal' : undefined} caption={k ? fmtKwh(k.total_loss_kwh) : undefined} />
        <StatCard label="Technical (estimate)" value={k ? fmtPct(k.technical_pct) : null} loading={sum.isLoading} dataClass="calculated" caption={k ? fmtKwh(k.technical_kwh) : undefined} />
        <StatCard label="Commercial (residual)" value={k ? fmtPct(k.commercial_pct) : null} loading={sum.isLoading} dataClass="calculated" caption={k ? fmtKwh(k.commercial_kwh) : undefined} />
        <StatCard label="AT&C loss" value={k ? fmtPct(k.atc_loss_pct) : null} loading={sum.isLoading} dataClass="calculated" caption="assumes 100 % collection" />
      </Box>
      <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', lg: '2fr 1fr' }, gap: 2 }}>
        <Paper variant="outlined" sx={{ p: 2 }}>
          <Stack direction="row" spacing={1} sx={{ alignItems: 'center', mb: 1, flexWrap: 'wrap' }}>
            <Typography variant="subtitle2" sx={{ flex: 1 }}>Energy balance (Sankey)</Typography>
            <TextField select size="small" label="Detail" value={depth} onChange={(e) => setDepth(e.target.value)} sx={{ width: 150 }}>
              <MenuItem value="auto">Automatic</MenuItem><MenuItem value="1">1 level</MenuItem><MenuItem value="2">2 levels</MenuItem><MenuItem value="3">3 levels</MenuItem>
            </TextField>
            <DataClassBadge dataClass="calculated" compact />
          </Stack>
          {sankey && sk.data!.links.length ? <EChart option={sankey} height={Math.max(360, Math.min(900, sk.data!.nodes.length * 14))} ariaLabel="Energy balance Sankey diagram" /> : <Typography variant="body2" color="text.secondary" sx={{ py: 6, textAlign: 'center' }}>{sk.isLoading ? 'Loading…' : 'No balance for this scope.'}</Typography>}
          {sk.data && sk.data.balance_violations.length > 0 && <Caption>Flow-balance warnings: {sk.data.balance_violations.join('; ')}</Caption>}
        </Paper>
        <Paper variant="outlined" sx={{ p: 2 }}>
          <Typography variant="subtitle2" gutterBottom>Technical loss by element (estimate)</Typography>
          {Object.keys(tb).length ? (
            <Table size="small"><TableBody>
              {Object.entries(tb).map(([name, v]) => (
                <TableRow key={name}><TableCell>{name.replace('_', ' ')}</TableCell><TableCell align="right">{fmtKwh(v)}</TableCell><TableCell align="right">{k?.input_kwh ? fmtPct((v / k.input_kwh) * 100) : '—'}</TableCell></TableRow>
              ))}
            </TableBody></Table>
          ) : <Typography variant="body2" color="text.secondary">No technical estimate available.</Typography>}
          <Typography variant="subtitle2" sx={{ mt: 2 }} gutterBottom>Severity by level</Typography>
          <Table size="small"><TableHead><TableRow><TableCell>Level</TableCell><TableCell align="right">Crit.</TableCell><TableCell align="right">Warn.</TableCell><TableCell align="right">Normal</TableCell><TableCell align="right">?</TableCell></TableRow></TableHead><TableBody>
            {Object.entries(s?.by_level ?? {}).filter(([l]) => l !== 'network').map(([l, v]) => (
              <TableRow key={l}><TableCell>{l}</TableCell><TableCell align="right">{v.critical}</TableCell><TableCell align="right">{v.warning}</TableCell><TableCell align="right">{v.normal}</TableCell><TableCell align="right">{v.unknown}</TableCell></TableRow>
            ))}
          </TableBody></Table>
          {s && <Caption>Thresholds (% of input): {Object.entries(s.thresholds_pct).map(([l, t]) => `${l} ${t.warning}/${t.critical}`).join(' · ')} — editable in Admin → Config.</Caption>}
        </Paper>
      </Box>
      <Paper variant="outlined" sx={{ p: 2 }}>
        <Typography variant="subtitle2" gutterBottom>Loss trend ({tr.data?.bucket ?? '…'})</Typography>
        {trend && tr.data!.points.length ? <EChart option={trend} height={290} ariaLabel="Loss trend" /> : <Typography variant="body2" color="text.secondary" sx={{ py: 4, textAlign: 'center' }}>{tr.isLoading ? 'Loading…' : 'No trend data.'}</Typography>}
        {tr.data && <Caption>{tr.data.note}</Caption>}
      </Paper>
      <Paper variant="outlined" sx={{ p: 2 }}>
        <Stack direction="row" spacing={1.5} sx={{ alignItems: 'center', mb: 1 }}>
          <Typography variant="subtitle2" sx={{ flex: 1 }}>Loss by region</Typography>
          <TextField select size="small" label="Group by" value={group} onChange={(e) => setGroup(e.target.value as typeof group)} sx={{ width: 150 }}>
            <MenuItem value="region">Region</MenuItem><MenuItem value="zone">Zone</MenuItem><MenuItem value="circle">Circle</MenuItem><MenuItem value="division">Division</MenuItem>
          </TextField>
        </Stack>
        <Box sx={{ overflowX: 'auto' }}>
          <Table size="small"><TableHead><TableRow><TableCell>Region</TableCell><TableCell align="right">Substations</TableCell><TableCell align="right">Input</TableCell><TableCell align="right">Total loss</TableCell><TableCell align="right">Technical</TableCell><TableCell align="right">Commercial</TableCell><TableCell align="right">AT&C</TableCell><TableCell>Status</TableCell></TableRow></TableHead>
            <TableBody>{regs.map((r) => (
              <TableRow key={r.id} hover><TableCell>{r.name}</TableCell><TableCell align="right">{r.n_substations}</TableCell><TableCell align="right">{fmtKwh(r.input_kwh)}</TableCell>
                <TableCell align="right">{fmtPct(r.total_loss_pct)}</TableCell><TableCell align="right">{fmtPct(r.technical_pct)}</TableCell><TableCell align="right">{fmtPct(r.commercial_pct)}</TableCell><TableCell align="right">{fmtPct(r.atc_loss_pct)}</TableCell><TableCell><SevChip severity={r.severity} /></TableCell></TableRow>
            ))}</TableBody></Table>
        </Box>
      </Paper>
      {s && (
        <Paper variant="outlined" sx={{ p: 2 }}>
          <Stack direction="row" spacing={1} sx={{ mb: 1, alignItems: 'center' }}><Typography variant="subtitle2">Estimator validation — calculated vs measured stage loss</Typography><DataClassBadge dataClass="calculated" compact /></Stack>
          <Box sx={{ overflowX: 'auto' }}>
            <Table size="small"><TableHead><TableRow><TableCell>Stage</TableCell><TableCell align="right">Measured</TableCell><TableCell align="right">Estimated</TableCell><TableCell align="right">Error</TableCell><TableCell>Basis</TableCell></TableRow></TableHead>
              <TableBody>{([['Power transformers', s.validation.ptr_stage], ['HT lines', s.validation.line_stage], ['Distribution transformers', s.validation.dt_stage]] as const).map(([n, v]) => (
                <TableRow key={n}><TableCell>{n}</TableCell><TableCell align="right">{fmtNum(v.measured_kwh, 0)} kWh</TableCell><TableCell align="right">{fmtNum(v.estimated_kwh, 0)} kWh</TableCell>
                  <TableCell align="right">{v.error_pct == null ? '—' : `${v.error_pct > 0 ? '+' : ''}${v.error_pct}%`}</TableCell><TableCell><Typography variant="caption">{v.what}</Typography></TableCell></TableRow>
              ))}</TableBody></Table>
          </Box>
          <Caption>Measured = register difference between a node's input and its children; Estimated = physics (nameplate iron/copper, section-wise I²R). Large errors point to data issues, not to precision of the method.</Caption>
          {s.excluded.length > 0 && <Caption>{s.excluded.length} branches degraded to leaves (incomplete data): {s.excluded.slice(0, 3).map((e) => `${e.id}: ${e.reason}`).join(' · ')}</Caption>}
        </Paper>
      )}
    </Box>
  );
}
