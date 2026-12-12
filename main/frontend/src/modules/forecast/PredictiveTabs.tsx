import { Alert, Box, Button, Chip, Divider, Drawer, IconButton, MenuItem, Paper, Stack, Table, TableBody, TableCell, TableHead, TableRow, TextField, Typography } from '@mui/material';
import CloseIcon from '@mui/icons-material/Close';
import RefreshIcon from '@mui/icons-material/Refresh';
import { useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { AssetLink } from '@/components/AssetLink';
import { DataClassBadge } from '@/components/DataClassBadge';
import { ErrorState, EmptyState } from '@/components/States';
import { StatCard } from '@/components/StatCard';
import { StatusChip } from '@/components/StatusChip';
import { useApi, useApiQuery } from '@/hooks/useApi';
import { useAuth } from '@/stores/auth';
import { Caption, fmtNum, fmtPct, fmtTs, riskToLevel, sevToLevel, WindowBanner } from '../losses/analytics';
import type { AnalyticsStatus, Anomalies, AnomalyRow, Health, HealthDetail, HealthRow, OverloadRow, Overloads } from '../losses/types';

/* ------------------------------------------------------------------ "computing…" state for heavy analyses */
type MaybeComputing = { computing?: boolean; error?: string | null; message?: string | null } | undefined;
/** react-query `refetchInterval`: poll every 5 s while the backend reports the first result is still being computed. */
const pollWhileComputing = (q: { state: { data?: unknown } }) => ((q.state.data as MaybeComputing)?.computing ? 5000 : false);

function ComputingBanner({ d, what }: { d: MaybeComputing; what: string }) {
  if (d?.error) return <Alert severity="error">The {what} could not be computed: {d.error}. It will be retried automatically.</Alert>;
  return (
    <Alert severity="info" role="status">
      {d?.message || `The ${what} is being computed in the background.`} This view refreshes automatically — no need to reload.
    </Alert>
  );
}

/* ------------------------------------------------------------------ overloads */
function OverloadTable({ rows, empty }: { rows: OverloadRow[]; empty: string }) {
  if (!rows.length) return <Typography variant="body2" color="text.secondary" sx={{ py: 2 }}>{empty}</Typography>;
  return (
    <Box sx={{ overflowX: 'auto' }}>
      <Table size="small" aria-label="Predicted overloads"><TableHead><TableRow><TableCell>Asset</TableCell><TableCell align="right">Latest 24 h peak</TableCell><TableCell align="right">Forecast peak</TableCell><TableCell>Peak at</TableCell><TableCell>First crossing</TableCell><TableCell>Risk</TableCell><TableCell>Method</TableCell><TableCell>Recommended action</TableCell></TableRow></TableHead>
        <TableBody>{rows.map((o) => (
          <TableRow key={o.asset_id} hover><TableCell><AssetLink asset={{ asset_id: o.asset_id, asset_type: o.asset_type, name: o.name }} showName /></TableCell>
            <TableCell align="right">{fmtPct(o.latest_24h_peak_loading_pct, 0)}</TableCell><TableCell align="right">{fmtPct(o.forecast_peak_loading_pct, 0)}</TableCell><TableCell>{fmtTs(o.forecast_peak_ts)}</TableCell>
            <TableCell>{o.first_crossing_ts ? fmtTs(o.first_crossing_ts) : o.first_risk_ts ? `upper bound ${fmtTs(o.first_risk_ts)}` : '—'}</TableCell>
            <TableCell><StatusChip level={riskToLevel(o.risk_level)} label={o.risk_level.toUpperCase()} /></TableCell>
            <TableCell><Chip size="small" variant="outlined" color={o.validated ? 'success' : 'warning'} label={o.validated ? 'validated' : `projection · ${o.confidence}`} /></TableCell>
            <TableCell sx={{ minWidth: 280 }}><Typography variant="caption">{o.evidence} {o.recommended_action}</Typography></TableCell></TableRow>))}</TableBody></Table>
    </Box>
  );
}

export function OverloadsTab() {
  const [horizon, setHorizon] = useState('24');
  const r = useApiQuery<Overloads>('/analytics/overloads', { horizon_h: Number(horizon) }, { refetchInterval: pollWhileComputing });
  if (r.isError) return <ErrorState error={r.error} onRetry={() => r.refetch()} />;
  const o = r.data;
  if ((o as MaybeComputing)?.computing || (o as MaybeComputing)?.error) return <ComputingBanner d={o as MaybeComputing} what="overload screening" />;
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
      <Stack direction="row" spacing={1.5} sx={{ alignItems: 'center', flexWrap: 'wrap' }}>
        <TextField select size="small" label="Horizon" value={horizon} onChange={(e) => setHorizon(e.target.value)} sx={{ width: 110 }}><MenuItem value="24">24 h</MenuItem><MenuItem value="48">48 h</MenuItem></TextField>
        <DataClassBadge dataClass="forecast" />
        <Typography variant="body2" color="text.secondary">Transformers and feeders whose forecast loading reaches the limit within the horizon.</Typography>
      </Stack>
      <WindowBanner warnings={o?.warnings} cache={o?.cache} />
      <Box sx={{ display: 'grid', gridTemplateColumns: { xs: 'repeat(2, 1fr)', md: 'repeat(5, 1fr)' }, gap: 1.5 }}>
        <StatCard label="High risk" value={o?.counts.high ?? null} loading={r.isLoading} status="critical" caption="forecast crosses limit" />
        <StatCard label="Medium risk" value={o?.counts.medium ?? null} loading={r.isLoading} status="high" caption="upper bound crosses" />
        <StatCard label="Watch" value={o?.counts.low ?? null} loading={r.isLoading} status="warning" caption="close to warning band" />
        <StatCard label="Assets screened" value={o?.n_assets_screened ?? null} loading={r.isLoading} />
        <StatCard label="Limit" value={o ? `${(o.limit_fraction * 100).toFixed(0)} %` : null} loading={r.isLoading} caption="of rating (Admin → Config)" />
      </Box>
      <Paper variant="outlined" sx={{ p: 2 }}>
        <Typography variant="subtitle2" gutterBottom>Predicted overloads</Typography>
        <OverloadTable rows={o?.items ?? []} empty="No asset is predicted to reach its limit within the horizon." />
      </Paper>
      <Paper variant="outlined" sx={{ p: 2 }}>
        <Typography variant="subtitle2" gutterBottom>Closest to the limit (for awareness)</Typography>
        <OverloadTable rows={o?.closest_to_limit ?? []} empty="No data." />
      </Paper>
    </Box>
  );
}

/* ------------------------------------------------------------------ anomalies */
export function AnomaliesTab() {
  const [kind, setKind] = useState('loading');
  const [sel, setSel] = useState<AnomalyRow | null>(null);
  const r = useApiQuery<Anomalies>('/analytics/anomalies', { kind }, { retry: false, refetchInterval: pollWhileComputing });
  if (r.isError) return <ErrorState error={r.error} onRetry={() => r.refetch()} />;
  const a = r.data;
  if ((a as MaybeComputing)?.computing || (a as MaybeComputing)?.error) return <ComputingBanner d={a as MaybeComputing} what="anomaly scan" />;
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
      <Stack direction="row" spacing={1.5} sx={{ alignItems: 'center', flexWrap: 'wrap' }}>
        <TextField select size="small" label="Signal" value={kind} onChange={(e) => setKind(e.target.value)} sx={{ width: 190 }}>
          <MenuItem value="loading">Loading</MenuItem><MenuItem value="voltage">Voltage</MenuItem><MenuItem value="consumption">Consumption (feeder/substation)</MenuItem><MenuItem value="losses">Feeder stage losses</MenuItem>
        </TextField>
        <DataClassBadge dataClass="ai_inferred" />
        <Typography variant="body2" color="text.secondary">Deviations from each asset's own seasonal pattern (robust z-score, drift, step changes).</Typography>
      </Stack>
      <WindowBanner warnings={a?.warnings} cache={a?.cache} extra={a && <Chip size="small" variant="outlined" label={`${a.n_flagged} flagged of ${a.n_analysed} analysed`} />} />
      {r.isLoading && <Typography variant="body2" color="text.secondary">Scanning assets… (first run takes a few seconds)</Typography>}
      {a && a.items.length === 0 && <EmptyState title="No anomalies" description="No asset deviates materially from its own pattern in the analysed window." />}
      {a && a.items.length > 0 && (
        <Paper variant="outlined" sx={{ overflowX: 'auto' }}>
          <Table size="small" aria-label="Anomalies"><TableHead><TableRow><TableCell>Asset</TableCell><TableCell>Severity</TableCell><TableCell align="right">Score</TableCell><TableCell>Confidence</TableCell><TableCell>What was found</TableCell></TableRow></TableHead>
            <TableBody>{a.items.map((i) => (
              <TableRow key={i.asset_id} hover sx={{ cursor: 'pointer' }} onClick={() => setSel(i)}>
                <TableCell onClick={(e) => e.stopPropagation()}><AssetLink asset={{ asset_id: i.asset_id, asset_type: i.asset_type, name: i.name }} showName /></TableCell>
                <TableCell><StatusChip level={sevToLevel(i.severity)} label={i.severity.toUpperCase()} /></TableCell><TableCell align="right">{fmtNum(i.anomaly_score, 0)}</TableCell>
                <TableCell><Chip size="small" variant="outlined" color={i.confidence === 'low' ? 'warning' : 'default'} label={i.confidence} /></TableCell>
                <TableCell sx={{ minWidth: 320 }}><Typography variant="body2">{i.explanation}</Typography></TableCell></TableRow>))}</TableBody></Table>
        </Paper>
      )}
      <Caption>{a?.method}</Caption>
      <Drawer anchor="right" open={!!sel} onClose={() => setSel(null)} PaperProps={{ sx: { width: { xs: '100%', sm: 460 }, p: 2 } }}>
        {sel && (
          <Box sx={{ display: 'flex', flexDirection: 'column', gap: 1.5 }}>
            <Stack direction="row" sx={{ alignItems: 'center' }}><Typography variant="h6" sx={{ flex: 1 }}>{sel.name}</Typography><IconButton onClick={() => setSel(null)} aria-label="Close details"><CloseIcon /></IconButton></Stack>
            <Stack direction="row" spacing={1}><DataClassBadge dataClass="ai_inferred" /><StatusChip level={sevToLevel(sel.severity)} label={sel.severity.toUpperCase()} /><Chip size="small" variant="outlined" label={`confidence ${sel.confidence}`} /></Stack>
            <Typography variant="body2">{sel.explanation}</Typography>
            <Typography variant="caption" color="text.secondary">{sel.summary}</Typography>
            {sel.top_interval && <Table size="small"><TableBody>
              <TableRow><TableCell>From</TableCell><TableCell>{fmtTs(sel.top_interval.start)}</TableCell></TableRow><TableRow><TableCell>To</TableCell><TableCell>{fmtTs(sel.top_interval.end)}</TableCell></TableRow>
              <TableRow><TableCell>Direction</TableCell><TableCell>{sel.top_interval.direction}</TableCell></TableRow>
              <TableRow><TableCell>Peak value vs expected</TableCell><TableCell>{fmtNum(sel.top_interval.peak_value, 3)} vs {fmtNum(sel.top_interval.expected_at_peak, 3)} {sel.unit}</TableCell></TableRow></TableBody></Table>}
            {sel.contributing_factors.length > 0 && <><Divider /><Typography variant="subtitle2">Contributing factors</Typography>{sel.contributing_factors.map((c, i) => <Typography key={i} variant="body2">• {String(c.detail ?? c.factor ?? JSON.stringify(c))}</Typography>)}</>}
            <Caption>History analysed: {(sel.history_hours / 24).toFixed(1)} days. {a?.warnings[0]}</Caption>
          </Box>)}
      </Drawer>
    </Box>
  );
}

/* ------------------------------------------------------------------ health */
export function HealthTab() {
  const [kind, setKind] = useState('all');
  const [risk, setRisk] = useState('');
  const [q, setQ] = useState('');
  const [sel, setSel] = useState<HealthRow | null>(null);
  const r = useApiQuery<Health>('/analytics/health', { kind, limit: 100, ...(risk ? { risk } : {}), ...(q ? { q } : {}) }, { refetchInterval: pollWhileComputing });
  if (r.isError) return <ErrorState error={r.error} onRetry={() => r.refetch()} />;
  const h = r.data;
  if ((h as MaybeComputing)?.computing || (h as MaybeComputing)?.error) return <ComputingBanner d={h as MaybeComputing} what="transformer health assessment" />;
  const rl = (k: string) => riskToLevel(k);
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
      <Stack direction="row" spacing={1.5} sx={{ alignItems: 'center', flexWrap: 'wrap', rowGap: 1 }}>
        <TextField select size="small" label="Transformers" value={kind} onChange={(e) => setKind(e.target.value)} sx={{ width: 190 }}><MenuItem value="all">All</MenuItem><MenuItem value="power">Power transformers</MenuItem><MenuItem value="distribution">Distribution transformers</MenuItem></TextField>
        <TextField select size="small" label="Risk" value={risk} onChange={(e) => setRisk(e.target.value)} sx={{ width: 150 }}><MenuItem value="">All</MenuItem><MenuItem value="critical">Critical</MenuItem><MenuItem value="high">High</MenuItem><MenuItem value="medium">Medium</MenuItem><MenuItem value="low">Low</MenuItem></TextField>
        <TextField size="small" label="Search" value={q} onChange={(e) => setQ(e.target.value)} />
        <DataClassBadge dataClass="calculated" />
      </Stack>
      <WindowBanner warnings={h?.warnings} cache={h?.cache} />
      <Box sx={{ display: 'grid', gridTemplateColumns: { xs: 'repeat(2, 1fr)', md: 'repeat(5, 1fr)' }, gap: 1.5 }}>
        <StatCard label="Assessed" value={h?.n_assessed ?? null} loading={r.isLoading} />
        <StatCard label="Critical" value={h?.counts.critical ?? null} loading={r.isLoading} status="critical" />
        <StatCard label="High" value={h?.counts.high ?? null} loading={r.isLoading} status="high" />
        <StatCard label="Medium" value={h?.counts.medium ?? null} loading={r.isLoading} status="warning" />
        <StatCard label="Low (healthy)" value={h?.counts.low ?? null} loading={r.isLoading} status="normal" />
      </Box>
      <Paper variant="outlined" sx={{ overflowX: 'auto' }}>
        <Table size="small" aria-label="Transformer health ranking"><TableHead><TableRow><TableCell>#</TableCell><TableCell>Transformer</TableCell><TableCell align="right">Score</TableCell><TableCell>Risk</TableCell><TableCell align="right">Priority</TableCell><TableCell align="right">Consumers</TableCell><TableCell align="right">Indicative life (yr)</TableCell><TableCell>Main driver</TableCell></TableRow></TableHead>
          <TableBody>{(h?.items ?? []).map((i) => (
            <TableRow key={i.asset_id} hover sx={{ cursor: 'pointer' }} onClick={() => setSel(i)}><TableCell>{i.rank}</TableCell><TableCell onClick={(e) => e.stopPropagation()}><AssetLink asset={{ asset_id: i.asset_id, asset_type: i.asset_type, name: i.name }} showName /></TableCell>
              <TableCell align="right">{fmtNum(i.score, 1)}</TableCell><TableCell><StatusChip level={rl(i.risk_class)} label={i.risk_class.toUpperCase()} /></TableCell><TableCell align="right">{fmtNum(i.priority_index, 1)}</TableCell>
              <TableCell align="right">{i.consumers_affected ?? '—'}</TableCell><TableCell align="right">{fmtNum(i.remaining_life_years_indicative, 1)}</TableCell><TableCell sx={{ minWidth: 260 }}><Typography variant="caption">{i.top_driver ?? '—'}</Typography></TableCell></TableRow>))}</TableBody></Table>
      </Paper>
      <HealthDrawer row={sel} onClose={() => setSel(null)} />
    </Box>
  );
}

function HealthDrawer({ row, onClose }: { row: HealthRow | null; onClose: () => void }) {
  const d = useApiQuery<HealthDetail>(row ? `/analytics/health/${encodeURIComponent(row.asset_id)}` : '/analytics/health/_', undefined, { enabled: !!row });
  const a = d.data?.assessment;
  return (
    <Drawer anchor="right" open={!!row} onClose={onClose} PaperProps={{ sx: { width: { xs: '100%', sm: 520 }, p: 2 } }}>
      {row && (
        <Box sx={{ display: 'flex', flexDirection: 'column', gap: 1.5 }}>
          <Stack direction="row" sx={{ alignItems: 'center' }}><Box sx={{ flex: 1 }}><Typography variant="h6">{row.name}</Typography><Typography variant="caption" color="text.secondary">{row.asset_id} · {row.rated_kva ?? '—'} kVA</Typography></Box><StatusChip level={riskToLevel(row.risk_class)} label={`${row.risk_class.toUpperCase()} · ${fmtNum(row.score, 0)}`} /><IconButton onClick={onClose} aria-label="Close details"><CloseIcon /></IconButton></Stack>
          <DataClassBadge dataClass="calculated" />
          {a && (<>
            <Typography variant="subtitle2">Why this score</Typography>
            <Table size="small"><TableHead><TableRow><TableCell>Component</TableCell><TableCell align="right">Score</TableCell><TableCell align="right">Weight</TableCell><TableCell>Detail</TableCell></TableRow></TableHead>
              <TableBody>{a.components.map((c) => <TableRow key={c.name}><TableCell>{c.name.replace('_', ' ')}</TableCell><TableCell align="right">{fmtNum(c.score, 0)}</TableCell><TableCell align="right">{(c.weight * 100).toFixed(0)} %</TableCell><TableCell><Typography variant="caption">{c.detail}</Typography></TableCell></TableRow>)}</TableBody></Table>
            {a.drivers.length > 0 && <><Divider /><Typography variant="subtitle2">Drivers</Typography>{a.drivers.slice(0, 5).map((x, i) => <Typography key={i} variant="body2">• {x.explanation}</Typography>)}</>}
            {a.recommendations.length > 0 && <><Divider /><Typography variant="subtitle2">Recommended actions</Typography>{a.recommendations.map((x, i) => <Typography key={i} variant="body2">• {x}</Typography>)}</>}
            <Divider /><Typography variant="subtitle2">Remaining life (indicative)</Typography>
            <Typography variant="body2">{String(a.remaining_life.years ?? '—')} years · {String(a.remaining_life.basis ?? '')}</Typography>
            <Caption>Data completeness {fmtNum(a.data_completeness_pct, 0)} %. {d.data?.caveat}</Caption>
            {a.warnings.map((w) => <Alert key={w} severity="info" variant="outlined">{w}</Alert>)}
          </>)}
        </Box>)}
    </Drawer>
  );
}

/* ------------------------------------------------------------------ status */
export function StatusTab() {
  const qc = useQueryClient();
  const api = useApi();
  const can = useAuth((s) => s.can);
  const canManage = can(['admin:config', 'alerts:configure']);
  const [busy, setBusy] = useState(false);
  const r = useApiQuery<AnalyticsStatus>('/analytics/status', undefined, { refetchInterval: 30_000 });
  const s = r.data;
  const refresh = async () => { setBusy(true); try { await api.post('/analytics/refresh'); setTimeout(() => qc.invalidateQueries(), 4000); } finally { setBusy(false); } };
  if (r.isError) return <ErrorState error={r.error} onRetry={() => r.refetch()} />;
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
      <Alert severity={s && s.ht_history_days >= s.forecast_engine_min_days ? 'success' : 'warning'} variant="outlined">
        Forecast mode: <b>{s?.forecast_mode ?? '…'}</b> · stored high-resolution history {s ? `${s.ht_history_days.toFixed(1)} days` : '…'} (the validated engine needs {s?.forecast_engine_min_days ?? 14}).
      </Alert>
      <Stack direction="row" spacing={1} sx={{ alignItems: 'center' }}>
        <Button variant="outlined" size="small" startIcon={<RefreshIcon />} disabled={!canManage || busy} onClick={refresh}>Recompute cached analytics now</Button>
        <Caption>Scheduled every {s?.refresh_min ?? 30} min. {canManage ? '' : 'Requires the admin:config or alerts:configure permission.'}</Caption>
      </Stack>
      <Paper variant="outlined" sx={{ p: 2, overflowX: 'auto' }}>
        <Typography variant="subtitle2" gutterBottom>Telemetry coverage by asset type</Typography>
        <Table size="small"><TableHead><TableRow><TableCell>Type</TableCell><TableCell>First</TableCell><TableCell>Last</TableCell><TableCell align="right">Days</TableCell></TableRow></TableHead>
          <TableBody>{Object.entries(s?.data_coverage ?? {}).map(([t, v]) => <TableRow key={t}><TableCell>{t}</TableCell><TableCell>{fmtTs(v.first)}</TableCell><TableCell>{fmtTs(v.last)}</TableCell><TableCell align="right">{v.days.toFixed(2)}</TableCell></TableRow>)}</TableBody></Table>
      </Paper>
      <Paper variant="outlined" sx={{ p: 2, overflowX: 'auto' }}>
        <Typography variant="subtitle2" gutterBottom>Cached results</Typography>
        <Table size="small"><TableHead><TableRow><TableCell>Kind</TableCell><TableCell>Status</TableCell><TableCell align="right">Items</TableCell><TableCell align="right">Compute ms</TableCell><TableCell>Computed</TableCell></TableRow></TableHead>
          <TableBody>{(s?.cached_results ?? []).map((c, i) => <TableRow key={i}><TableCell>{c.kind}</TableCell><TableCell><StatusChip level={c.status === 'ok' ? 'normal' : 'critical'} label={c.status} /></TableCell><TableCell align="right">{c.n_items ?? '—'}</TableCell><TableCell align="right">{fmtNum(c.duration_ms, 0)}</TableCell><TableCell>{fmtTs(c.computed_at)}</TableCell></TableRow>)}
            {(s?.cached_results.length ?? 0) === 0 && <TableRow><TableCell colSpan={5}><Typography variant="body2" color="text.secondary">Nothing cached yet.</Typography></TableCell></TableRow>}</TableBody></Table>
      </Paper>
    </Box>
  );
}
