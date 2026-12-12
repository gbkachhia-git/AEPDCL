import { Box, Paper, Typography } from '@mui/material';
import { useMemo, useState } from 'react';
import { DataClassBadge } from '@/components/DataClassBadge';
import { EChart } from '@/components/EChart';
import { ErrorState } from '@/components/States';
import { StatCard } from '@/components/StatCard';
import { useApiQuery } from '@/hooks/useApi';
import { Caption, ScopeSelect, WindowBanner, fmtNum, useAnalyticsRange } from './analytics';
import type { LoadFactor, WindowInfo } from './types';

export function LoadFactorTab() {
  const range = useAnalyticsRange();
  const [scope, setScope] = useState('network');
  const r = useApiQuery<LoadFactor & { window: WindowInfo }>('/analytics/losses/load-factor', { ...range, scope });
  const m = r.data?.metrics;
  const ldc = useMemo(() => (m ? {
    grid: { left: 64, right: 16, top: 16, bottom: 36 }, tooltip: { trigger: 'axis' as const },
    xAxis: { type: 'category' as const, name: '% of time load is exceeded', nameLocation: 'middle' as const, nameGap: 24, data: m.load_duration_curve.percent_time_exceeded },
    yAxis: { type: 'value' as const, name: 'kW' }, series: [{ type: 'line' as const, data: m.load_duration_curve.load, showSymbol: false, areaStyle: { opacity: 0.15 } }],
  } : null), [m]);
  const series = useMemo(() => (r.data?.series ? {
    grid: { left: 64, right: 16, top: 16, bottom: 30 }, tooltip: { trigger: 'axis' as const }, xAxis: { type: 'time' as const }, yAxis: { type: 'value' as const, name: 'kW' },
    series: [{ type: 'line' as const, data: r.data.series.map((p) => [p.t, p.p_kw]), showSymbol: false }],
  } : null), [r.data]);
  if (r.isError) return <ErrorState error={r.error} onRetry={() => r.refetch()} />;
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
      <Box sx={{ display: 'flex', gap: 1.5, alignItems: 'center', flexWrap: 'wrap' }}><ScopeSelect value={scope} onChange={setScope} /><DataClassBadge dataClass="calculated" /></Box>
      <WindowBanner window={r.data?.window} />
      {r.data?.error && <Typography color="text.secondary">{r.data.error}</Typography>}
      <Box sx={{ display: 'grid', gridTemplateColumns: { xs: 'repeat(2, 1fr)', md: 'repeat(5, 1fr)' }, gap: 1.5 }}>
        <StatCard label="Peak demand" value={m ? fmtNum(m.peak, 0) : null} unit="kW" loading={r.isLoading} caption={m?.peak_ts ? new Date(m.peak_ts).toLocaleString() : undefined} dataClass="measured" />
        <StatCard label="Average demand" value={m ? fmtNum(m.mean, 0) : null} unit="kW" loading={r.isLoading} />
        <StatCard label="Minimum demand" value={m ? fmtNum(m.min, 0) : null} unit="kW" loading={r.isLoading} />
        <StatCard label="Load factor" value={m ? m.load_factor.toFixed(3) : null} loading={r.isLoading} caption="mean ÷ peak" dataClass="calculated" />
        <StatCard label="Loss-load factor" value={m ? m.loss_load_factor.toFixed(3) : null} loading={r.isLoading} caption={m ? `empirical 0.3·LF+0.7·LF² = ${m.llf_empirical_approx.toFixed(3)}` : 'mean(P²) ÷ peak²'} dataClass="calculated" />
      </Box>
      <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', lg: '1fr 1fr' }, gap: 2 }}>
        <Paper variant="outlined" sx={{ p: 2 }}><Typography variant="subtitle2" gutterBottom>Load-duration curve</Typography>{ldc ? <EChart option={ldc} height={280} ariaLabel="Load duration curve" /> : null}</Paper>
        <Paper variant="outlined" sx={{ p: 2 }}><Typography variant="subtitle2" gutterBottom>Hourly demand</Typography>{series ? <EChart option={series} height={280} ariaLabel="Hourly demand" /> : null}</Paper>
      </Box>
      {r.data?.note && <Caption>{r.data.note} The loss-load factor scales I²R losses: loss over the period = loss at peak × LLF × hours.</Caption>}
    </Box>
  );
}
