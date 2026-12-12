import { Alert, Box, Chip, Paper, Stack, Table, TableBody, TableCell, TableHead, TableRow, Typography } from '@mui/material';
import { Link as RouterLink } from 'react-router-dom';
import { AssetLink } from '@/components/AssetLink';
import { DataClassBadge } from '@/components/DataClassBadge';
import { ErrorState } from '@/components/States';
import { StatCard } from '@/components/StatCard';
import { useApiQuery } from '@/hooks/useApi';
import { SevChip, WindowBanner, fmtNum, useAnalyticsRange } from './analytics';
import type { ScreenRow, Screens, WindowInfo } from './types';

type Col = { key: string; label: string; fmt?: (v: any) => string; asset?: 'dt' | 'meter' | 'feeder' };

function ScreenTable({ title, rows, cols, empty }: { title: string; rows: ScreenRow[]; cols: Col[]; empty: string }) {
  return (
    <Paper variant="outlined" sx={{ p: 2 }}>
      <Stack direction="row" spacing={1} sx={{ alignItems: 'center', mb: 1 }}><Typography variant="subtitle2" sx={{ flex: 1 }}>{title}</Typography><Chip size="small" label={rows.length} /></Stack>
      {rows.length === 0 ? <Typography variant="body2" color="text.secondary">{empty}</Typography> : (
        <Box sx={{ overflowX: 'auto' }}>
          <Table size="small"><TableHead><TableRow>{cols.map((c) => <TableCell key={c.key}>{c.label}</TableCell>)}<TableCell>Severity</TableCell><TableCell>Evidence and recommended action</TableCell></TableRow></TableHead>
            <TableBody>{rows.slice(0, 50).map((r, i) => (
              <TableRow key={i} hover>
                {cols.map((c) => {
                  const v = r[c.key];
                  const id = typeof v === 'string' ? v : null;
                  return <TableCell key={c.key}>{c.asset && id ? <AssetLink asset={{ asset_id: id, asset_type: c.asset === 'dt' ? 'distribution_transformer' : c.asset === 'meter' ? 'smart_meter' : 'feeder' }} /> : c.fmt ? c.fmt(v) : String(v ?? '—')}</TableCell>;
                })}
                <TableCell><SevChip severity={r.severity === 'info' ? 'normal' : r.severity} /></TableCell>
                <TableCell sx={{ minWidth: 340 }}><Typography variant="body2">{r.evidence}</Typography><Typography variant="caption" color="text.secondary">{r.action}</Typography></TableCell>
              </TableRow>))}</TableBody></Table>
          {rows.length > 50 && <Typography variant="caption" color="text.secondary">Showing the first 50 of {rows.length}.</Typography>}
        </Box>)}
    </Paper>
  );
}

export function ScreensTab() {
  const range = useAnalyticsRange();
  const r = useApiQuery<Screens & { window: WindowInfo }>('/analytics/losses/screens', { ...range, limit: 100 });
  const s = r.data;
  if (r.isError) return <ErrorState error={r.error} onRetry={() => r.refetch()} />;
  const sm = s?.summary ?? {};
  const pct = (v: unknown) => (typeof v === 'number' ? `${v.toFixed(1)} %` : '—');
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
      <Stack direction="row" spacing={1} sx={{ alignItems: 'center' }}><DataClassBadge dataClass="ai_inferred" /><Typography variant="body2" color="text.secondary">Rule-based screens that point to places worth inspecting — not proof of theft.</Typography></Stack>
      <WindowBanner window={s?.window} />
      {s && <Alert severity="warning" variant="outlined">{s.caveat}</Alert>}
      <Box sx={{ display: 'grid', gridTemplateColumns: { xs: 'repeat(2, 1fr)', md: 'repeat(5, 1fr)' }, gap: 1.5 }}>
        <StatCard label="Billing shortfall" value={sm.billing_shortfall_consumers ?? null} loading={r.isLoading} caption={`${fmtNum(Number(sm.unbilled_kwh_window_flagged ?? 0), 0)} kWh unbilled (window)`} />
        <StatCard label="DT unexplained / negative" value={sm.dt_flags ?? null} loading={r.isLoading} caption="stage loss vs technical estimate" />
        <StatCard label="Low consumption meters" value={sm.low_consumption_meters ?? null} loading={r.isLoading} />
        <StatCard label="Flat / dead meters" value={sm.flat_or_dead_meters ?? null} loading={r.isLoading} />
        <StatCard label="DTs excluded (outage)" value={sm.dt_excluded_interrupted ?? null} loading={r.isLoading} caption="interrupted supply / data gaps" />
      </Box>
      <ScreenTable title="Consumers billed below AMI-metered energy" rows={s?.billing_shortfall ?? []} empty="No consumer is below the billing-ratio threshold."
        cols={[{ key: 'consumer_id', label: 'Consumer' }, { key: 'meter_id', label: 'Meter', asset: 'meter' }, { key: 'dt_id', label: 'DT', asset: 'dt' }, { key: 'category', label: 'Category' }, { key: 'billing_ratio', label: 'Billed/metered', fmt: (v) => (typeof v === 'number' ? `${(v * 100).toFixed(1)} %` : '—') }, { key: 'unbilled_kwh_window', label: 'Unbilled kWh', fmt: (v) => fmtNum(v, 0) }]} />
      <ScreenTable title="DTs whose stage loss the technical estimate does not explain" rows={s?.dt_unexplained ?? []} empty="No energised DT deviates beyond the threshold."
        cols={[{ key: 'dt_id', label: 'DT', asset: 'dt' }, { key: 'kind', label: 'Kind' }, { key: 'stage_loss_pct', label: 'Stage loss', fmt: pct }, { key: 'technical_est_pct', label: 'Technical est.', fmt: pct }, { key: 'unexplained_pp', label: 'Unexplained (pp)', fmt: (v) => fmtNum(v, 1) }]} />
      <ScreenTable title="Meters with very low or outlier consumption" rows={s?.low_consumption ?? []} empty="No meter is a low-consumption outlier."
        cols={[{ key: 'meter_id', label: 'Meter', asset: 'meter' }, { key: 'dt_id', label: 'DT', asset: 'dt' }, { key: 'category', label: 'Category' }, { key: 'utilisation_pct', label: 'Utilisation', fmt: pct }, { key: 'peer_z', label: 'Peer z', fmt: (v) => fmtNum(v, 1) }]} />
      <ScreenTable title="Flat or dead meters" rows={s?.flat_or_dead ?? []} empty="No meter shows a stuck or dead profile."
        cols={[{ key: 'meter_id', label: 'Meter', asset: 'meter' }, { key: 'kind', label: 'Kind' }, { key: 'zero_hours', label: 'Zero hours' }]} />
      <ScreenTable title="DTs excluded from the ranking (supply interruption / data gap)" rows={s?.dt_interrupted ?? []} empty="No DT was interrupted in the window."
        cols={[{ key: 'dt_id', label: 'DT', asset: 'dt' }, { key: 'dead_hours', label: 'Dead hours' }, { key: 'missing_hours', label: 'Missing hours' }]} />
      <Typography variant="caption" color="text.secondary">Thresholds (Admin → Config): {s ? Object.entries(s.thresholds).map(([k, v]) => `${k} ${v}`).join(' · ') : '…'} · <RouterLink to="/admin/config">edit</RouterLink></Typography>
    </Box>
  );
}
