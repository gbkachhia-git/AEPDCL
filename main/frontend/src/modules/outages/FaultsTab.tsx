import { Box, Chip, Paper, Stack, Table, TableBody, TableCell, TableHead, TableRow, Typography } from '@mui/material';
import { useMemo } from 'react';
import { AssetLink } from '@/components/AssetLink';
import { DataClassBadge } from '@/components/DataClassBadge';
import { EChart } from '@/components/EChart';
import { ErrorState } from '@/components/States';
import { StatCard } from '@/components/StatCard';
import { useApiQuery } from '@/hooks/useApi';
import { timeRangeParams, useTimeRange } from '@/stores/timeRange';
import { ago, fmtDuration } from '../alerts/common';
import { FAULT_LABEL, type Faults } from './types';

export function FaultsTab({ onOpen }: { onOpen: (id: number) => void }) {
  const tr = useTimeRange();
  const q = useApiQuery<Faults>('/outages/faults', timeRangeParams(tr), { refetchInterval: 30_000 });
  const f = q.data;
  const pie = useMemo(() => !f ? null : {
    tooltip: { trigger: 'item' as const }, legend: { bottom: 0 },
    series: [{ type: 'pie' as const, radius: ['40%', '68%'], data: f.by_fault_type.map((x) => ({ name: FAULT_LABEL[x.fault_type] ?? x.fault_type, value: x.count })), label: { formatter: '{b}: {c}' } }],
  }, [f]);
  if (q.isError) return <ErrorState error={q.error} onRetry={() => q.refetch()} />;
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
      <Stack direction="row" spacing={1.5} sx={{ alignItems: 'center' }}>
        <Typography variant="body2" color="text.secondary">Faults (outages of kind “fault”) in the top-bar time range.</Typography>
        <DataClassBadge dataClass="measured" />
      </Stack>
      <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr 1fr', md: 'repeat(4, 1fr)' }, gap: 1.5 }}>
        <StatCard label="Faults" value={f?.total_faults} loading={q.isLoading} status={f && f.total_faults > 0 ? 'high' : 'normal'} />
        <StatCard label="Faulted feeders" value={f?.faulted_feeders.length} loading={q.isLoading} />
        <StatCard label="Repeat offenders" value={f?.repeat_offenders.length} loading={q.isLoading} status={f && f.repeat_offenders.length > 0 ? 'high' : 'normal'} caption="2 or more faults" />
        <StatCard label="Fault types" value={f?.by_fault_type.length} loading={q.isLoading} />
      </Box>
      <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', lg: '1fr 2fr' }, gap: 2 }}>
        <Paper variant="outlined" sx={{ p: 2 }}>
          <Typography variant="subtitle2" gutterBottom>Faults by type</Typography>
          {pie && f!.total_faults ? <EChart option={pie} height={260} ariaLabel="Faults by type" /> : <Typography variant="body2" color="text.secondary" sx={{ py: 4, textAlign: 'center' }}>No faults in this period.</Typography>}
        </Paper>
        <Paper variant="outlined" sx={{ p: 2, overflowX: 'auto' }}>
          <Typography variant="subtitle2" gutterBottom>Faulted-feeder ranking</Typography>
          <Table size="small">
            <TableHead><TableRow><TableCell>Feeder</TableCell><TableCell align="right">Faults</TableCell><TableCell align="right">Total outage</TableCell><TableCell align="right">Avg duration</TableCell><TableCell align="right">MTBF</TableCell><TableCell align="right">Consumers hit</TableCell><TableCell>Last fault</TableCell></TableRow></TableHead>
            <TableBody>
              {(f?.faulted_feeders ?? []).map((r) => (
                <TableRow key={r.feeder_id} hover>
                  <TableCell><AssetLink asset={{ asset_id: r.feeder_id, asset_type: 'feeder' }} />{r.faults >= 2 && <Chip size="small" color="warning" label="repeat" sx={{ ml: 1 }} />}</TableCell>
                  <TableCell align="right">{r.faults}</TableCell>
                  <TableCell align="right">{fmtDuration(r.total_duration_min)}</TableCell>
                  <TableCell align="right">{fmtDuration(r.avg_duration_min)}</TableCell>
                  <TableCell align="right">{r.mean_time_between_faults_h} h</TableCell>
                  <TableCell align="right">{r.customers_interrupted}</TableCell>
                  <TableCell>{ago(r.last_fault_at)}</TableCell>
                </TableRow>
              ))}
              {f && f.faulted_feeders.length === 0 && <TableRow><TableCell colSpan={7}><Typography variant="body2" color="text.secondary" sx={{ py: 2, textAlign: 'center' }}>No faulted feeders in this period.</Typography></TableCell></TableRow>}
            </TableBody>
          </Table>
        </Paper>
      </Box>
      {f && f.recent_faults.length > 0 && (
        <Paper variant="outlined" sx={{ p: 2 }}>
          <Typography variant="subtitle2" gutterBottom>Most recent faults</Typography>
          {f.recent_faults.map((o) => (
            <Box key={o.id} onClick={() => onOpen(o.id)} sx={{ display: 'flex', gap: 1.5, alignItems: 'center', py: 0.75, borderBottom: 1, borderColor: 'divider', cursor: 'pointer', '&:hover': { bgcolor: 'action.hover' } }}>
              <Typography variant="body2" sx={{ width: 90, fontWeight: 600 }}>{o.outage_no}</Typography>
              <Typography variant="body2" sx={{ flex: 1 }}>{o.asset.name ?? o.root_asset_id} — {FAULT_LABEL[o.fault_type ?? ''] ?? o.fault_type}</Typography>
              <Typography variant="caption" color="text.secondary">{o.customers_affected} consumers · {fmtDuration(o.duration_min)} · {ago(o.started_at)}</Typography>
            </Box>
          ))}
        </Paper>
      )}
    </Box>
  );
}
