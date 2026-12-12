import { Alert, Box, Chip, MenuItem, Paper, Stack, Table, TableBody, TableCell, TableHead, TableRow, TextField, Typography } from '@mui/material';
import { useMemo, useState } from 'react';
import { DataClassBadge } from '@/components/DataClassBadge';
import { EChart } from '@/components/EChart';
import { ErrorState, LoadingState } from '@/components/States';
import { StatCard } from '@/components/StatCard';
import { useApiQuery } from '@/hooks/useApi';
import { Caption, ScopeSelect, bandSeries, fmtNum, fmtTs } from '../losses/analytics';
import type { ForecastResult } from '../losses/types';

const METRICS = [['p_kw', 'Active power (kW)'], ['loading_pct', 'Loading (%)'], ['q_kvar', 'Reactive power (kVAr)'], ['s_kva', 'Apparent power (kVA)'], ['v_pu', 'Voltage (pu)']] as const;

export function ForecastTab() {
  const [scope, setScope] = useState('network');
  const [asset, setAsset] = useState('');
  const [metric, setMetric] = useState('p_kw');
  const [horizon, setHorizon] = useState('24');
  const target = asset.trim() || scope;
  const r = useApiQuery<ForecastResult>('/analytics/forecast', { scope: target, metric, horizon_h: Number(horizon) }, { retry: false });
  const f = r.data;
  const opt = useMemo(() => {
    if (!f) return null;
    const band = bandSeries(f.points);
    return {
      grid: { left: 64, right: 20, top: 40, bottom: 56 }, tooltip: { trigger: 'axis' as const }, legend: { top: 0, data: ['History', 'Forecast', '90 % interval'] },
      dataZoom: [{ type: 'inside' as const }, { type: 'slider' as const, height: 18, bottom: 8 }], xAxis: { type: 'time' as const }, yAxis: { type: 'value' as const, name: f.unit, scale: true },
      series: [
        { name: 'History', type: 'line' as const, showSymbol: false, data: f.history.map((h) => [h.ts, h.value]), itemStyle: { color: '#3b9dff' } },
        { name: 'lower', type: 'line' as const, stack: 'band', symbol: 'none', lineStyle: { opacity: 0 }, data: band.lower, silent: true, tooltip: { show: false } },
        { name: '90 % interval', type: 'line' as const, stack: 'band', symbol: 'none', lineStyle: { opacity: 0 }, areaStyle: { opacity: 0.2, color: '#f59e0b' }, data: band.span, silent: true },
        { name: 'Forecast', type: 'line' as const, showSymbol: false, data: f.points.map((p) => [p.ts, p.yhat]), itemStyle: { color: '#f59e0b' }, lineStyle: { type: 'dashed' as const, width: 2 } },
      ],
    };
  }, [f]);
  const m = f?.metrics ?? {};
  const num = (k: string) => (typeof m[k] === 'number' ? (m[k] as number) : null);
  const cov = num('interval_empirical_coverage_pct') ?? num('coverage_pct');
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
      <Stack direction="row" spacing={1.5} sx={{ alignItems: 'center', flexWrap: 'wrap', rowGap: 1 }}>
        <ScopeSelect value={scope} onChange={(v) => { setScope(v); setAsset(''); }} label="Scope" />
        <TextField size="small" label="…or asset id" placeholder="FDR-SS01-01 / DT-0042 / PTR-SS01-1" value={asset} onChange={(e) => setAsset(e.target.value)} sx={{ minWidth: 260 }} />
        <TextField select size="small" label="Metric" value={metric} onChange={(e) => setMetric(e.target.value)} sx={{ width: 200 }}>{METRICS.map(([k, l]) => <MenuItem key={k} value={k}>{l}</MenuItem>)}</TextField>
        <TextField select size="small" label="Horizon" value={horizon} onChange={(e) => setHorizon(e.target.value)} sx={{ width: 110 }}><MenuItem value="24">24 h</MenuItem><MenuItem value="48">48 h</MenuItem></TextField>
        <DataClassBadge dataClass="forecast" />
      </Stack>
      {r.isError && <ErrorState error={r.error} title="Forecast unavailable" onRetry={() => r.refetch()} />}
      {r.isLoading && <LoadingState message="Forecasting…" minHeight={200} />}
      {f && (
        <>
          <Stack direction="row" spacing={1} sx={{ flexWrap: 'wrap', rowGap: 0.5, alignItems: 'center' }}>
            <Chip size="small" color={f.validated ? 'success' : 'warning'} label={f.validated ? 'Validated engine' : 'NOT validated'} />
            <Chip size="small" variant="outlined" label={`confidence: ${f.confidence}`} />
            <Chip size="small" variant="outlined" label={f.method} />
            <Chip size="small" variant="outlined" label={`history ${(f.history_hours / 24).toFixed(1)} days`} />
            <Chip size="small" variant="outlined" label={`${f.scope.label ?? f.scope.id}${f.scope.n_assets ? ` · ${f.scope.n_assets} assets` : ''}`} />
          </Stack>
          {f.warnings.map((w) => <Alert key={w} severity={f.validated ? 'info' : 'warning'} variant="outlined">{w}</Alert>)}
          <Box sx={{ display: 'grid', gridTemplateColumns: { xs: 'repeat(2, 1fr)', md: 'repeat(5, 1fr)' }, gap: 1.5 }}>
            <StatCard label="MAPE" value={num('mape_pct') == null ? null : `${(num('mape_pct') as number).toFixed(2)} %`} dataClass="forecast" caption={`${String(m.basis ?? 'backtest')}`} />
            <StatCard label="Naive baseline MAPE" value={num('naive_same_hour_yesterday_mape_pct') == null ? null : `${(num('naive_same_hour_yesterday_mape_pct') as number).toFixed(2)} %`} caption="same hour yesterday" />
            <StatCard label="RMSE" value={num('rmse') == null ? null : fmtNum(num('rmse'), 1)} unit={f.unit} />
            <StatCard label="Interval coverage" value={cov == null ? null : `${cov.toFixed(1)} %`} caption="nominal 90 %" />
            <StatCard label="Peak forecast" value={f.points.length ? fmtNum(Math.max(...f.points.map((p) => p.yhat)), 1) : null} unit={f.unit} caption={f.points.length ? fmtTs(f.points.reduce((a, b) => (b.yhat > a.yhat ? b : a)).ts) : undefined} dataClass="forecast" />
          </Box>
          <Paper variant="outlined" sx={{ p: 2 }}>{opt ? <EChart option={opt} height={380} ariaLabel="Forecast with prediction interval" /> : null}</Paper>
          <Paper variant="outlined" sx={{ p: 2 }}>
            <Typography variant="subtitle2" gutterBottom>Contributing factors</Typography>
            <Table size="small"><TableHead><TableRow><TableCell>Factor</TableCell><TableCell align="right">Importance</TableCell><TableCell>Detail</TableCell></TableRow></TableHead>
              <TableBody>{f.contributing_factors.map((c) => <TableRow key={c.factor}><TableCell>{c.factor}</TableCell><TableCell align="right">{c.importance == null ? '—' : `${(c.importance * 100).toFixed(0)} %`}</TableCell><TableCell>{c.detail ?? ''}</TableCell></TableRow>)}</TableBody></Table>
            <Caption>Trained on {f.train_window.start ? `${fmtTs(f.train_window.start)} → ${fmtTs(f.train_window.end)}` : 'available history'}. {f.cache && (f.cache.cached ? `Cached ${Math.round(f.cache.age_s)} s ago.` : 'Freshly computed.')}</Caption>
          </Paper>
        </>
      )}
    </Box>
  );
}
