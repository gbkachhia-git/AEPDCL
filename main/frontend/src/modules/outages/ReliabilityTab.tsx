import { Box, Paper, Stack, TextField, Typography } from '@mui/material';
import { useMemo, useState } from 'react';
import { DataClassBadge } from '@/components/DataClassBadge';
import { EChart } from '@/components/EChart';
import { ErrorState } from '@/components/States';
import { StatCard } from '@/components/StatCard';
import { useApiQuery } from '@/hooks/useApi';
import { STATUS_COLORS } from '@/lib/status';
import { timeRangeParams, useTimeRange } from '@/stores/timeRange';
import { SelectField, fmtNum } from '../alerts/common';
import type { Reliability } from './types';

export function ReliabilityTab() {
  const tr = useTimeRange();
  const [minDur, setMinDur] = useState('0');
  const [feeder, setFeeder] = useState('');
  const params = useMemo(() => ({ ...timeRangeParams(tr), min_duration_min: Number(minDur), feeder_id: feeder.trim() || undefined }), [tr, minDur, feeder]);
  const q = useApiQuery<Reliability>('/outages/reliability', params, { refetchInterval: 30_000 });
  const r = q.data;

  const worst = useMemo(() => !r ? null : {
    grid: { left: 110, right: 24, top: 10, bottom: 30 }, tooltip: { trigger: 'axis' as const, axisPointer: { type: 'shadow' as const } },
    xAxis: { type: 'value' as const, name: 'customer-minutes lost' },
    yAxis: { type: 'category' as const, inverse: true, data: r.worst_feeders.map((f) => f.feeder_id) },
    series: [{ type: 'bar' as const, data: r.worst_feeders.map((f) => f.customer_minutes), itemStyle: { color: STATUS_COLORS.high, borderRadius: 3 }, barMaxWidth: 18 }],
  }, [r]);
  const trend = useMemo(() => !r ? null : {
    grid: { left: 56, right: 48, top: 28, bottom: 30 }, tooltip: { trigger: 'axis' as const }, legend: { top: 0 },
    xAxis: { type: 'category' as const, data: r.by_day.map((d) => d.day) },
    yAxis: [{ type: 'value' as const, name: 'customer-min' }, { type: 'value' as const, name: 'outages', minInterval: 1 }],
    series: [
      { name: 'Customer-minutes lost', type: 'bar' as const, data: r.by_day.map((d) => d.customer_minutes), itemStyle: { color: STATUS_COLORS.high, borderRadius: 3 } },
      { name: 'Outages', type: 'line' as const, yAxisIndex: 1, data: r.by_day.map((d) => d.outages), itemStyle: { color: STATUS_COLORS.critical } },
    ],
  }, [r]);

  if (q.isError) return <ErrorState error={q.error} onRetry={() => q.refetch()} />;
  const ix = r?.indices;
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
      <Stack direction="row" spacing={1.5} sx={{ alignItems: 'center', flexWrap: 'wrap', rowGap: 1 }}>
        <Typography variant="body2" color="text.secondary">Period follows the top-bar time range.</Typography>
        <SelectField label="Exclude interruptions shorter than" value={minDur} onChange={setMinDur} minWidth={240} options={[{ value: '0', label: 'None (all interruptions)' }, { value: '1', label: '1 minute' }, { value: '5', label: '5 minutes (IEEE-1366 sustained)' }]} />
        <TextField size="small" label="Feeder (optional)" value={feeder} onChange={(e) => setFeeder(e.target.value)} placeholder="FDR-SS01-01" />
        <DataClassBadge dataClass="calculated" />
      </Stack>
      <Box sx={{ display: 'grid', gridTemplateColumns: { xs: 'repeat(2, 1fr)', md: 'repeat(5, 1fr)' }, gap: 1.5 }}>
        <StatCard label="SAIFI" value={ix?.saifi != null ? fmtNum(ix.saifi, null, 3) : null} unit="int./customer" loading={q.isLoading} caption="interruption frequency" />
        <StatCard label="SAIDI" value={ix?.saidi_min != null ? fmtNum(ix.saidi_min, null, 2) : null} unit="min/customer" loading={q.isLoading} caption="interruption duration" />
        <StatCard label="CAIDI" value={ix?.caidi_min != null ? fmtNum(ix.caidi_min, null, 2) : null} unit="min" loading={q.isLoading} caption="average restoration time" />
        <StatCard label="ASAI" value={ix?.asai_pct != null ? ix.asai_pct.toFixed(3) : null} unit="%" loading={q.isLoading} caption="service availability" />
        <StatCard label="MTTR" value={ix?.mttr_min != null ? fmtNum(ix.mttr_min, null, 1) : null} unit="min" loading={q.isLoading} caption={r ? `${r.totals.restored_outages_in_period} restored outages` : undefined} />
      </Box>
      <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', md: 'repeat(3, 1fr)' }, gap: 1.5 }}>
        <StatCard label="Customer-minutes lost" value={r ? Math.round(r.totals.customer_minutes_lost) : null} loading={q.isLoading} />
        <StatCard label="Customers interrupted" value={r?.totals.customers_interrupted} loading={q.isLoading} caption={r ? `${r.totals.outages} outage${r.totals.outages === 1 ? '' : 's'}` : undefined} />
        <StatCard label="Consumers served" value={r?.consumers_served} loading={q.isLoading} caption="denominator N (in scope)" />
      </Box>
      <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', lg: '1fr 1fr' }, gap: 2 }}>
        <Paper variant="outlined" sx={{ p: 2 }}>
          <Typography variant="subtitle2" gutterBottom>Worst feeders (customer-minutes lost)</Typography>
          {worst && r!.worst_feeders.length ? <EChart option={worst} height={Math.max(160, r!.worst_feeders.length * 30 + 50)} ariaLabel="Worst feeders by customer minutes lost" /> : <Typography variant="body2" color="text.secondary" sx={{ py: 4, textAlign: 'center' }}>No interruptions with consumers in this period.</Typography>}
        </Paper>
        <Paper variant="outlined" sx={{ p: 2 }}>
          <Typography variant="subtitle2" gutterBottom>Daily trend</Typography>
          {trend && r!.by_day.length ? <EChart option={trend} height={260} ariaLabel="Daily outages and customer minutes lost" /> : <Typography variant="body2" color="text.secondary" sx={{ py: 4, textAlign: 'center' }}>No data for the selected period.</Typography>}
        </Paper>
      </Box>
      {r && <Typography variant="caption" color="text.secondary">{r.method}</Typography>}
    </Box>
  );
}
