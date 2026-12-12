import { Box, Button, Divider, Drawer, IconButton, MenuItem, Paper, Stack, Table, TableBody, TableCell, TableHead, TablePagination, TableRow, TableSortLabel, TextField, Typography } from '@mui/material';
import CloseIcon from '@mui/icons-material/Close';
import { useMemo, useState } from 'react';
import { Link as RouterLink } from 'react-router-dom';
import { AssetLink } from '@/components/AssetLink';
import { DataClassBadge } from '@/components/DataClassBadge';
import { EChart } from '@/components/EChart';
import { ErrorState } from '@/components/States';
import { useApiQuery } from '@/hooks/useApi';
import { Caption, ExportButtons, SevChip, WindowBanner, fmtKwh, fmtPct, useAnalyticsRange } from './analytics';
import type { LossNode, LossRanking } from './types';

type Level = 'feeder' | 'dt' | 'substation';
const SORTS: { key: string; label: string; align?: 'right' }[] = [
  { key: 'id', label: 'Asset' }, { key: 'input_kwh', label: 'Input', align: 'right' }, { key: 'loss_pct', label: 'Total loss', align: 'right' },
  { key: 'technical_pct', label: 'Technical', align: 'right' }, { key: 'commercial_pct', label: 'Commercial', align: 'right' }, { key: 'atc_pct', label: 'AT&C', align: 'right' },
];

export function RankingTab() {
  const range = useAnalyticsRange();
  const [level, setLevel] = useState<Level>('feeder');
  const [sort, setSort] = useState('-loss_pct');
  const [sev, setSev] = useState('');
  const [q, setQ] = useState('');
  const [page, setPage] = useState(0);
  const [size, setSize] = useState(25);
  const [sel, setSel] = useState<LossNode | null>(null);
  const params = useMemo(() => ({ ...range, level, sort, page: page + 1, page_size: size, ...(sev ? { severity: sev } : {}), ...(q ? { q } : {}) }), [range, level, sort, page, size, sev, q]);
  const r = useApiQuery<LossRanking>('/analytics/losses/ranking', params, { placeholderData: (p) => p });
  const toggle = (k: string) => { setSort((s) => (s === `-${k}` ? k : `-${k}`)); setPage(0); };
  if (r.isError) return <ErrorState error={r.error} onRetry={() => r.refetch()} />;
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
      <Stack direction="row" spacing={1.5} sx={{ flexWrap: 'wrap', rowGap: 1, alignItems: 'center' }}>
        <TextField select size="small" label="Level" value={level} onChange={(e) => { setLevel(e.target.value as Level); setPage(0); }} sx={{ width: 170 }}>
          <MenuItem value="feeder">Feeders</MenuItem><MenuItem value="dt">Distribution transformers</MenuItem><MenuItem value="substation">Substations</MenuItem>
        </TextField>
        <TextField select size="small" label="Severity" value={sev} onChange={(e) => { setSev(e.target.value); setPage(0); }} sx={{ width: 150 }}>
          <MenuItem value="">All</MenuItem><MenuItem value="critical">Critical</MenuItem><MenuItem value="warning">Warning</MenuItem><MenuItem value="normal">Normal</MenuItem><MenuItem value="unknown">Unknown</MenuItem>
        </TextField>
        <TextField size="small" label="Search id / name" value={q} onChange={(e) => { setQ(e.target.value); setPage(0); }} />
        <Box sx={{ flex: 1 }} />
        {r.data && Object.entries(r.data.facets).map(([k, v]) => <SevChip key={k} severity={k} label={`${k} ${v}`} />)}
        <ExportButtons url="/analytics/losses/export" params={{ ...range, level }} base={`loss_${level}`} />
      </Stack>
      <WindowBanner window={r.data?.window} warnings={r.data?.warnings} />
      <Paper variant="outlined" sx={{ overflowX: 'auto' }}>
        <Table size="small" aria-label={`${level} loss ranking`}>
          <TableHead><TableRow>
            {SORTS.map((c) => (
              <TableCell key={c.key} align={c.align} sortDirection={sort.replace('-', '') === c.key ? (sort.startsWith('-') ? 'desc' : 'asc') : false}>
                <TableSortLabel active={sort.replace('-', '') === c.key} direction={sort.startsWith('-') ? 'desc' : 'asc'} onClick={() => toggle(c.key)}>{c.label}</TableSortLabel>
              </TableCell>
            ))}
            <TableCell>Zone</TableCell><TableCell>Status</TableCell><TableCell>Suspected cause</TableCell>
          </TableRow></TableHead>
          <TableBody>
            {(r.data?.items ?? []).map((n) => (
              <TableRow key={n.id} hover sx={{ cursor: 'pointer' }} onClick={() => setSel(n)}>
                <TableCell onClick={(e) => e.stopPropagation()}><AssetLink asset={{ asset_id: n.id, asset_type: n.asset_type, name: n.name }} showName /></TableCell>
                <TableCell align="right">{fmtKwh(n.input_kwh)}</TableCell><TableCell align="right">{fmtPct(n.cumulative_loss_pct)}</TableCell>
                <TableCell align="right">{fmtPct(n.technical_loss_pct)}</TableCell><TableCell align="right">{fmtPct(n.commercial_loss_pct)}</TableCell><TableCell align="right">{fmtPct(n.atc_loss_pct)}</TableCell>
                <TableCell>{n.zone ?? '—'}</TableCell><TableCell><SevChip severity={n.severity} /></TableCell><TableCell><Typography variant="caption">{n.suspected_cause}</Typography></TableCell>
              </TableRow>
            ))}
            {!r.isLoading && (r.data?.items.length ?? 0) === 0 && <TableRow><TableCell colSpan={9}><Typography variant="body2" color="text.secondary" sx={{ py: 3, textAlign: 'center' }}>No assets match.</Typography></TableCell></TableRow>}
          </TableBody>
        </Table>
        <TablePagination component="div" count={r.data?.total ?? 0} page={page} onPageChange={(_, p) => setPage(p)} rowsPerPage={size} onRowsPerPageChange={(e) => { setSize(Number(e.target.value)); setPage(0); }} rowsPerPageOptions={[10, 25, 50, 100]} />
      </Paper>
      <NodeDrawer node={sel} onClose={() => setSel(null)} />
    </Box>
  );
}

function NodeDrawer({ node, onClose }: { node: LossNode | null; onClose: () => void }) {
  const range = useAnalyticsRange();
  const d = useApiQuery<{ node: LossNode; children: LossNode[]; n_children: number; feeder_stage_loss_trend: { t: string; stage_loss_pct: number | null }[] | null; method_note: string }>(
    node ? `/analytics/losses/node/${encodeURIComponent(node.id)}` : '/analytics/losses/node/_', range, { enabled: !!node });
  const n = d.data?.node ?? node;
  const trend = d.data?.feeder_stage_loss_trend;
  const opt = useMemo(() => (trend ? {
    grid: { left: 44, right: 12, top: 12, bottom: 24 }, tooltip: { trigger: 'axis' as const }, xAxis: { type: 'category' as const, data: trend.map((p) => new Date(p.t).toLocaleTimeString([], { hour: '2-digit' })) },
    yAxis: { type: 'value' as const, axisLabel: { formatter: '{value}%' } }, series: [{ type: 'line' as const, data: trend.map((p) => p.stage_loss_pct), smooth: true, areaStyle: { opacity: 0.15 } }],
  } : null), [trend]);
  return (
    <Drawer anchor="right" open={!!node} onClose={onClose} PaperProps={{ sx: { width: { xs: '100%', sm: 520 }, p: 2 } }}>
      {n && (
        <Box sx={{ display: 'flex', flexDirection: 'column', gap: 1.5 }}>
          <Stack direction="row" sx={{ alignItems: 'center' }}>
            <Box sx={{ flex: 1 }}><Typography variant="h6">{n.name ?? n.id}</Typography><Typography variant="caption" color="text.secondary">{n.id} · {n.level}</Typography></Box>
            <SevChip severity={n.severity} /><IconButton onClick={onClose} aria-label="Close details"><CloseIcon /></IconButton>
          </Stack>
          <DataClassBadge dataClass="calculated" />
          <Typography variant="body2">{n.evidence}</Typography>
          <Table size="small"><TableBody>
            {([['Input', fmtKwh(n.input_kwh)], ['Delivered (children / meters)', fmtKwh(n.output_kwh)], ['Billed (pro-rated)', fmtKwh(n.billed_kwh)], ['Stage loss (measured)', `${fmtKwh(n.stage_loss_kwh)} · ${fmtPct(n.stage_loss_pct)}`],
              ['Technical estimate (own stage)', fmtKwh(n.technical_own_kwh)], ['Total loss', `${fmtKwh(n.cumulative_loss_kwh)} · ${fmtPct(n.cumulative_loss_pct)}`], ['Commercial residual', `${fmtKwh(n.commercial_loss_kwh)} · ${fmtPct(n.commercial_loss_pct)}`],
              ['AT&C', fmtPct(n.atc_loss_pct)], ['Peak loading', n.peak_loading_pct == null ? '—' : fmtPct(n.peak_loading_pct, 0)]] as const).map(([a, b]) => (
              <TableRow key={a}><TableCell>{a}</TableCell><TableCell align="right">{b}</TableCell></TableRow>))}
          </TableBody></Table>
          {n.capped_to_supply && <Typography variant="caption" color="warning.main">Meters registered more energy than this DT supplied ({n.dead_hours ?? 0} dead hours in the window): billed energy capped at supply.</Typography>}
          {n.flags.length > 0 && <Caption>Flags: {n.flags.join(', ')}</Caption>}
          {opt && <><Divider /><Typography variant="subtitle2">Hourly stage loss (feeder head − DTs)</Typography><EChart option={opt} height={170} ariaLabel="Hourly stage loss" /></>}
          {(d.data?.children.length ?? 0) > 0 && (
            <>
              <Divider /><Typography variant="subtitle2">Worst children ({d.data!.n_children})</Typography>
              <Table size="small"><TableBody>{d.data!.children.slice(0, 8).map((c) => (
                <TableRow key={c.id}><TableCell><AssetLink asset={{ asset_id: c.id, asset_type: c.asset_type, name: c.name }} /></TableCell><TableCell align="right">{fmtPct(c.cumulative_loss_pct)}</TableCell><TableCell><SevChip severity={c.severity} /></TableCell></TableRow>))}</TableBody></Table>
            </>
          )}
          <Stack direction="row" spacing={1}>
            <Button size="small" variant="outlined" component={RouterLink} to={`/gis?layer=losses&asset=${encodeURIComponent(n.id)}`}>Show on map</Button>
            {n.level !== 'substation' && <Button size="small" variant="outlined" component={RouterLink} to={`/loadflow?scope=${n.level === 'feeder' ? 'feeder' : 'feeder'}&scope_id=${encodeURIComponent(n.level === 'feeder' ? n.id : (n.feeder_id ?? n.id))}`}>Run load flow</Button>}
          </Stack>
          {d.data && <Caption>{d.data.method_note}</Caption>}
        </Box>
      )}
    </Drawer>
  );
}
