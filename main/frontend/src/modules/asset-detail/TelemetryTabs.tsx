import { Box, Stack, ToggleButton, ToggleButtonGroup, Typography } from '@mui/material';
import { useEffect, useMemo, useRef, useState } from 'react';
import { DataClassBadge } from '@/components/DataClassBadge';
import { EChart } from '@/components/EChart';
import { EmptyState, LoadingState } from '@/components/States';
import { useApiQuery } from '@/hooks/useApi';
import { useLive } from '@/hooks/useLive';
import type { EChartsOption } from '@/lib/echarts';
import { timeRangeParams, useTimeRange } from '@/stores/timeRange';

type Point = { ts: string } & Record<string, number | null | string>;
interface SeriesResp {
  points: Point[];
  bucket: string;
}

const PHASE = { r: '#ef4444', y: '#eab308', b: '#3b82f6' } as const;

function phaseOption(title: string, unit: string, pts: Point[], keys: [string, string, string]): EChartsOption {
  const mk = (k: string, name: string, color: string) => ({
    name,
    type: 'line' as const,
    showSymbol: false,
    lineStyle: { width: 1.8, color },
    itemStyle: { color },
    data: pts.filter((p) => typeof p[k] === 'number').map((p) => [p.ts, p[k] as number]),
  });
  return {
    title: { text: title, textStyle: { fontSize: 12, fontWeight: 600 }, left: 4, top: 0 },
    grid: { left: 54, right: 12, top: 32, bottom: 26 },
    tooltip: { trigger: 'axis', valueFormatter: (v: unknown) => (typeof v === 'number' ? `${v.toFixed(1)} ${unit}` : String(v)) },
    legend: { right: 8, top: 0, itemHeight: 8, textStyle: { fontSize: 11 } },
    xAxis: { type: 'time' },
    yAxis: { type: 'value', scale: true, name: unit, nameGap: 6 },
    series: [mk(keys[0], 'R', PHASE.r), mk(keys[1], 'Y', PHASE.y), mk(keys[2], 'B', PHASE.b)],
  } as EChartsOption;
}

/** Live RMS: the last 15 minutes from the database, then extended frame-by-frame from the WebSocket. */
export function LiveRmsTab({ telemetryId }: { telemetryId: string }) {
  const seed = useApiQuery<SeriesResp>('/telemetry/series', { asset_id: telemetryId, fields: 'v_r,v_y,v_b,i_r,i_y,i_b,p_kw,q_kvar,pf,loading_pct', range: '15m', bucket: 'raw' }, { retry: false });
  const [live, setLive] = useState<Point[]>([]);
  const lastTs = useRef<string>('');
  useEffect(() => setLive([]), [telemetryId]);
  useLive(`telemetry:${telemetryId}`, (f) => {
    const items = (f.type === 'telemetry_batch' ? (f.items as Record<string, unknown>[]) : [f]) as Record<string, unknown>[];
    for (const it of items) {
      if (it.asset_id !== telemetryId || !it.values) continue;
      const ts = String(it.ts ?? new Date().toISOString());
      if (ts === lastTs.current) continue;
      lastTs.current = ts;
      setLive((prev) => [...prev.slice(-299), { ts, ...(it.values as Record<string, number>) }]);
    }
  });
  const pts = useMemo(() => {
    const base = seed.data?.points ?? [];
    const lastSeed = base.length ? new Date(base[base.length - 1].ts).getTime() : 0;
    return [...base, ...live.filter((p) => new Date(p.ts).getTime() > lastSeed)];
  }, [seed.data, live]);

  if (seed.isLoading) return <LoadingState message="Loading recent RMS readings…" />;
  if (!pts.length) return <EmptyState title="No RMS readings" description="This asset has not reported three-phase measurements yet." />;
  const latest = pts[pts.length - 1];
  const big = (label: string, v: unknown, unit: string, digits = 1) => (
    <Box key={label} sx={{ p: 1.5, border: 1, borderColor: 'divider', borderRadius: 1.5, minWidth: 120 }}>
      <Typography variant="caption" color="text.secondary">
        {label}
      </Typography>
      <Typography variant="h6" sx={{ fontVariantNumeric: 'tabular-nums', lineHeight: 1.2 }}>
        {typeof v === 'number' ? v.toLocaleString(undefined, { maximumFractionDigits: digits, minimumFractionDigits: digits }) : '—'}{' '}
        <Typography component="span" variant="caption" color="text.secondary">
          {unit}
        </Typography>
      </Typography>
    </Box>
  );
  return (
    <Stack spacing={2}>
      <Stack direction="row" spacing={1} alignItems="center">
        <DataClassBadge dataClass="measured" origin="simulator" />
        <Typography variant="caption" color="text.secondary">
          {live.length ? `live · ${pts.length} samples in window` : 'last 15 minutes · waiting for live frames'}
        </Typography>
      </Stack>
      <Box sx={{ display: 'flex', gap: 1.25, flexWrap: 'wrap' }}>
        {big('V R', latest.v_r, 'V')}
        {big('V Y', latest.v_y, 'V')}
        {big('V B', latest.v_b, 'V')}
        {big('I R', latest.i_r, 'A')}
        {big('I Y', latest.i_y, 'A')}
        {big('I B', latest.i_b, 'A')}
        {big('P', latest.p_kw, 'kW')}
        {big('Q', latest.q_kvar, 'kVAr')}
        {big('PF', latest.pf, '', 3)}
        {big('Loading', latest.loading_pct, '%')}
      </Box>
      <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', lg: '1fr 1fr' }, gap: 2 }}>
        <EChart option={phaseOption('Phase voltage', 'V', pts, ['v_r', 'v_y', 'v_b'])} height={240} ariaLabel="Three-phase voltage" />
        <EChart option={phaseOption('Phase current', 'A', pts, ['i_r', 'i_y', 'i_b'])} height={240} ariaLabel="Three-phase current" />
      </Box>
    </Stack>
  );
}

const FIELDS: { key: string; label: string; unit: string; digits: number }[] = [
  { key: 'loading_pct', label: 'Loading', unit: '%', digits: 1 },
  { key: 'v_pu', label: 'Voltage', unit: 'pu', digits: 3 },
  { key: 'p_kw', label: 'Active power', unit: 'kW', digits: 1 },
  { key: 'q_kvar', label: 'Reactive power', unit: 'kVAr', digits: 1 },
  { key: 'i_avg_a', label: 'Current', unit: 'A', digits: 1 },
  { key: 'pf', label: 'Power factor', unit: '', digits: 3 },
  { key: 'temp_c', label: 'Temperature', unit: '°C', digits: 1 },
  { key: 'freq_hz', label: 'Frequency', unit: 'Hz', digits: 3 },
  { key: 'energy_kwh', label: 'Energy', unit: 'kWh', digits: 0 },
];

/** History: one small-multiple chart per selected measurement over the global time range. */
export function HistoryTab({ telemetryId, present }: { telemetryId: string; present: string[] }) {
  const tr = useTimeRange();
  const params = timeRangeParams(tr);
  const options = FIELDS.filter((f) => present.includes(f.key));
  const [sel, setSel] = useState<string[]>([]);
  useEffect(() => {
    if (!sel.length && options.length) setSel(options.slice(0, 2).map((o) => o.key));
  }, [options, sel.length]);
  const q = useApiQuery<SeriesResp>('/telemetry/series', { asset_id: telemetryId, fields: sel.join(','), ...params, bucket: 'auto', minmax: true }, { enabled: sel.length > 0, retry: false });
  if (!options.length) return <EmptyState title="No history" description="This asset has not reported telemetry." />;
  return (
    <Stack spacing={1.5}>
      <Stack direction="row" spacing={1.5} alignItems="center" flexWrap="wrap" useFlexGap>
        <ToggleButtonGroup size="small" value={sel} onChange={(_, v: string[]) => v.length && setSel(v)} aria-label="Measurements" sx={{ flexWrap: 'wrap' }}>
          {options.map((o) => (
            <ToggleButton key={o.key} value={o.key} sx={{ textTransform: 'none', py: 0.25 }}>
              {o.label}
            </ToggleButton>
          ))}
        </ToggleButtonGroup>
        <DataClassBadge dataClass="measured" origin="simulator" />
        <Typography variant="caption" color="text.secondary">
          {q.data ? `${q.data.points.length} points · bucket ${q.data.bucket} · range from the top bar` : ''}
        </Typography>
      </Stack>
      {q.isLoading ? (
        <LoadingState message="Loading history…" />
      ) : !q.data?.points.length ? (
        <EmptyState title="No samples in this range" description="Pick a longer range in the top bar." />
      ) : (
        sel.map((k) => {
          const f = FIELDS.find((x) => x.key === k)!;
          const pts = q.data!.points.filter((p) => typeof p[k] === 'number');
          const option: EChartsOption = {
            title: { text: `${f.label}${f.unit ? ` (${f.unit})` : ''}`, textStyle: { fontSize: 12, fontWeight: 600 }, left: 4, top: 0 },
            grid: { left: 56, right: 14, top: 30, bottom: 26 },
            tooltip: { trigger: 'axis', valueFormatter: (v: unknown) => (typeof v === 'number' ? v.toFixed(f.digits) : String(v)) },
            xAxis: { type: 'time' },
            yAxis: { type: 'value', scale: true },
            dataZoom: [{ type: 'inside' }],
            series: [
              { type: 'line', showSymbol: false, sampling: 'lttb', lineStyle: { width: 1.8 }, areaStyle: { opacity: 0.07 }, data: pts.map((p) => [p.ts, p[k] as number]) },
            ],
          } as EChartsOption;
          return <EChart key={k} option={option} height={200} ariaLabel={`${f.label} history`} />;
        })
      )}
    </Stack>
  );
}
