import { Typography } from '@mui/material';
import { useMemo } from 'react';
import { EChart } from '@/components/EChart';
import { STATUS_COLORS } from '@/lib/status';
import { fmtDuration } from '../alerts/common';
import type { OutageRow } from './types';

/** Gantt-style timeline: one bar per outage from its telemetry start time to restoration (or "now" while ongoing). */
export function OutageTimeline({ rows, onSelect }: { rows: OutageRow[]; onSelect?: (id: number) => void }) {
  const data = useMemo(() => {
    const list = [...rows].sort((a, b) => new Date(a.started_at).getTime() - new Date(b.started_at).getTime()).slice(-18);
    const now = Date.now();
    return list.map((o) => {
      const s = new Date(o.started_at).getTime();
      const e = o.restored_at ? new Date(o.restored_at).getTime() : Math.max(now, s + o.duration_min * 60_000);
      return { o, s, d: Math.max(e - s, 60_000) };
    });
  }, [rows]);

  const option = useMemo(() => {
    if (!data.length) return null;
    const min = Math.min(...data.map((x) => x.s));
    const max = Math.max(...data.map((x) => x.s + x.d));
    const pad = Math.max((max - min) * 0.04, 60_000);
    return {
      grid: { left: 150, right: 24, top: 10, bottom: 30 },
      tooltip: {
        trigger: 'item' as const,
        formatter: (p: any) => {
          const o: OutageRow | undefined = data[p.dataIndex]?.o;
          return o ? `<b>${o.outage_no}</b> · ${o.asset.name ?? o.root_asset_id}<br/>${o.state.replace('_', ' ')} · ${fmtDuration(o.duration_min)}<br/>${o.customers_affected} consumers · ${o.cause ?? ''}` : '';
        },
      },
      xAxis: { type: 'value' as const, min: min - pad, max: max + pad, axisLabel: { formatter: (v: number) => new Date(v).toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }), hideOverlap: true } },
      yAxis: { type: 'category' as const, data: data.map((x) => `${x.o.outage_no} · ${x.o.root_asset_id}`), axisLabel: { width: 140, overflow: 'truncate' as const } },
      series: [
        { type: 'bar' as const, stack: 'g', silent: true, itemStyle: { opacity: 0 }, data: data.map((x) => x.s) },
        { type: 'bar' as const, stack: 'g', barMaxWidth: 16, data: data.map((x) => ({ value: x.d, itemStyle: { color: x.o.state === 'restored' ? STATUS_COLORS.normal : x.o.state === 'partially_restored' ? STATUS_COLORS.high : STATUS_COLORS.critical, borderRadius: 3 } })) },
      ],
    };
  }, [data]);

  if (!option) return <Typography variant="body2" color="text.secondary" sx={{ py: 3, textAlign: 'center' }}>No outages in the selected period.</Typography>;
  return <EChart option={option} height={Math.max(140, data.length * 26 + 50)} ariaLabel="Outage timeline" onEvents={onSelect ? { click: (p: any) => { const o = data[p.dataIndex]?.o; if (o) onSelect(o.id); } } : undefined} />;
}
