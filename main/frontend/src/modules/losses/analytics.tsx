import { Alert, Box, Button, Chip, MenuItem, Stack, TextField, Tooltip, Typography } from '@mui/material';
import DownloadIcon from '@mui/icons-material/Download';
import { useMemo, useState, type ReactNode } from 'react';
import { StatusChip } from '@/components/StatusChip';
import { useApiQuery } from '@/hooks/useApi';
import { api } from '@/lib/http';
import type { StatusLevel } from '@/lib/status';
import { timeRangeParams, useTimeRange } from '@/stores/timeRange';
import type { CacheMeta, RegionRow, Sev, WindowInfo } from './types';

/* -------------------------------------------------------------------------- pure helpers (unit-tested) */
export function fmtKwh(v: number | null | undefined, digits = 1): string {
  if (v == null || !Number.isFinite(v)) return '—';
  const a = Math.abs(v);
  if (a >= 1e6) return `${(v / 1e6).toFixed(2)} GWh`;
  if (a >= 1e3) return `${(v / 1e3).toFixed(digits)} MWh`;
  return `${v.toFixed(0)} kWh`;
}
export const fmtPct = (v: number | null | undefined, digits = 2): string => (v == null || !Number.isFinite(v) ? '—' : `${v.toFixed(digits)} %`);
export const fmtNum = (v: number | null | undefined, digits = 1): string => (v == null || !Number.isFinite(v) ? '—' : v.toLocaleString(undefined, { maximumFractionDigits: digits }));
export const fmtRs = (v: number | null | undefined): string => (v == null || !Number.isFinite(v) ? '—' : `Rs ${v >= 1e5 ? `${(v / 1e5).toFixed(2)} lakh` : v.toLocaleString(undefined, { maximumFractionDigits: 0 })}`);
export const fmtTs = (iso: string | null | undefined): string => (iso ? new Date(iso).toLocaleString([], { dateStyle: 'short', timeStyle: 'short' }) : '—');

/** Loss/anomaly severity vocabulary -> the shared status colours ("unknown" is shown grey, never green). */
export function sevToLevel(s: string | null | undefined): StatusLevel {
  switch ((s || '').toLowerCase()) {
    case 'critical': return 'critical';
    case 'major': case 'high': return 'high';
    case 'warning': case 'medium': return 'warning';
    case 'normal': case 'low': return 'normal';
    default: return 'nocomms';
  }
}
export const riskToLevel = (r: string): StatusLevel => ({ critical: 'critical', high: 'high', medium: 'warning', low: 'normal', none: 'normal' } as Record<string, StatusLevel>)[r] ?? 'nocomms';

/** Percentage of `part` in `total`, null-safe. */
export const share = (part: number | null | undefined, total: number | null | undefined): number | null =>
  part == null || total == null || total <= 0 ? null : (part / total) * 100;

export const SANKEY_COLORS: Record<string, string> = { node: '#3b9dff', technical_loss: '#e6c229', commercial_loss: '#d64545', billed: '#2e9e5b', delivered: '#2e9e5b' };

/** Convert the backend Sankey into ECharts data (names are ids; labels come from a lookup). */
export function sankeySeries(nodes: { id: string; label: string; kind: string }[], links: { source: string; target: string; value: number }[]) {
  const label = new Map(nodes.map((n) => [n.id, n.label]));
  return {
    data: nodes.map((n) => ({ name: n.id, itemStyle: { color: SANKEY_COLORS[n.kind] ?? '#8b95a1' } })),
    links,
    label: (id: string) => label.get(id) ?? id,
  };
}

/** Interval band for ECharts: a transparent lower series stacked with (upper-lower). */
export function bandSeries(points: { ts: string; lower: number; upper: number }[]) {
  return {
    lower: points.map((p) => [p.ts, p.lower]),
    span: points.map((p) => [p.ts, Math.max(p.upper - p.lower, 0)]),
  };
}

/* -------------------------------------------------------------------------- hooks / components */
export function useAnalyticsRange(): Record<string, string> {
  const tr = useTimeRange();
  return useMemo(() => timeRangeParams(tr), [tr]);
}

export async function downloadFile(url: string, params: Record<string, unknown>, filename: string): Promise<void> {
  const res = await api.get(url, { params, responseType: 'blob' });
  const href = URL.createObjectURL(res.data as Blob);
  const a = document.createElement('a');
  a.href = href;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(href);
}

export function ExportButtons({ url, params, base }: { url: string; params: Record<string, unknown>; base: string }) {
  const [busy, setBusy] = useState<string | null>(null);
  const run = async (fmt: 'csv' | 'xlsx') => {
    setBusy(fmt);
    try { await downloadFile(url, { ...params, format: fmt }, `${base}.${fmt}`); } finally { setBusy(null); }
  };
  return (
    <Stack direction="row" spacing={1}>
      <Button size="small" variant="outlined" startIcon={<DownloadIcon />} disabled={busy !== null} onClick={() => run('csv')}>CSV</Button>
      <Button size="small" variant="outlined" startIcon={<DownloadIcon />} disabled={busy !== null} onClick={() => run('xlsx')}>Excel</Button>
    </Stack>
  );
}

export function SevChip({ severity, label }: { severity: Sev | string; label?: string }) {
  return <StatusChip level={sevToLevel(severity)} label={label ?? (severity === 'unknown' ? 'UNKNOWN' : String(severity).toUpperCase())} />;
}

/** Analysis window + coverage + backend warnings, always visible so a limited period is never a silent claim. */
export function WindowBanner({ window, warnings, cache, extra }: { window?: WindowInfo; warnings?: string[]; cache?: CacheMeta; extra?: ReactNode }) {
  const lines = [...(window?.warnings ?? []), ...(warnings ?? [])];
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 1 }}>
      <Stack direction="row" spacing={1} sx={{ alignItems: 'center', flexWrap: 'wrap', rowGap: 0.5 }}>
        {window && (
          <>
            <Chip size="small" variant="outlined" label={`${fmtTs(window.from)} → ${fmtTs(window.to)}`} />
            <Chip size="small" variant="outlined" label={`${window.hours} h`} />
            <Tooltip title="Share of the requested period that is covered by stored telemetry">
              <Chip size="small" color={window.coverage_pct >= 99 ? 'success' : 'warning'} variant="outlined" label={`coverage ${window.coverage_pct}%`} />
            </Tooltip>
          </>
        )}
        {cache && <Chip size="small" variant="outlined" label={cache.cached ? `cached ${Math.round(cache.age_s)} s ago` : `computed ${fmtTs(cache.computed_at)}`} />}
        {extra}
      </Stack>
      {lines.length > 0 && (
        <Alert severity="info" variant="outlined" sx={{ '& .MuiAlert-message': { width: '100%' } }}>
          {lines.slice(0, 6).map((w, i) => <Typography key={i} variant="body2">{w}</Typography>)}
        </Alert>
      )}
    </Box>
  );
}

export function ScopeSelect({ value, onChange, label = 'Scope' }: { value: string; onChange: (v: string) => void; label?: string }) {
  const regionsQ = useApiQuery<{ items: RegionRow[] }>('/analytics/losses/regions', { group_by: 'region' }, { staleTime: 120_000 });
  const zones = useApiQuery<{ items: RegionRow[] }>('/analytics/losses/regions', { group_by: 'zone' }, { staleTime: 120_000 });
  const subs = useApiQuery<{ items: { id: string; name: string | null }[] }>('/analytics/losses/ranking', { level: 'substation', page_size: 100, sort: 'id' }, { staleTime: 120_000 });
  return (
    <TextField select size="small" label={label} value={value} onChange={(e) => onChange(e.target.value)} sx={{ minWidth: 200 }}>
      <MenuItem value="network">Whole network</MenuItem>
      {(regionsQ.data?.items ?? []).filter((r) => r.id !== 'unassigned').map((r) => <MenuItem key={r.id} value={`region:${r.id}`}>{r.name} (region)</MenuItem>)}
      {(zones.data?.items ?? []).map((z) => <MenuItem key={z.id} value={`zone:${z.id}`}>{z.name}</MenuItem>)}
      {(subs.data?.items ?? []).map((s) => <MenuItem key={s.id} value={`substation:${s.id}`}>{s.name ?? s.id}</MenuItem>)}
    </TextField>
  );
}

export function Caption({ children }: { children: ReactNode }) {
  return <Typography variant="caption" color="text.secondary" sx={{ display: 'block' }}>{children}</Typography>;
}
