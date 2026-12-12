import { Box, Button, Chip, IconButton, Paper, Stack, ToggleButton, ToggleButtonGroup, Typography } from '@mui/material';
import CloseIcon from '@mui/icons-material/Close';
import { useEffect, useMemo, useRef, useState } from 'react';
import { Link as RouterLink } from 'react-router-dom';
import { DataClassBadge } from '@/components/DataClassBadge';
import { EChart } from '@/components/EChart';
import { StatusChip } from '@/components/StatusChip';
import { getModules } from '@/modules/registry';
import { useAuth } from '@/stores/auth';
import { telemetrySeries } from './api';
import { LEVEL_LABEL } from './levels';
import { useSld } from './store';
import type { Level, SldNodeData } from './types';

const METRICS = {
  loading_pct: { label: 'Loading %', unit: '%' },
  p_kw: { label: 'Active power kW', unit: 'kW' },
  v_pu: { label: 'Voltage pu', unit: 'pu' },
  i_avg_a: { label: 'Current A', unit: 'A' },
} as const;
type Metric = keyof typeof METRICS;

const fmt = (v: unknown, d = 1, unit = ''): string => (typeof v === 'number' ? `${v.toFixed(d)}${unit ? ' ' + unit : ''}` : '—');
const CHIP: Record<Level, Parameters<typeof StatusChip>[0]['level']> = { normal: 'normal', warning: 'warning', high: 'high', critical: 'critical', no_comms: 'nocomms', de_energised: 'deenergised', stub: 'nocomms', unknown: 'nocomms' };

/** Hook: is a page registered for this route AND allowed for the user? (avoids dead links to modules that are not deployed) */
export function useRouteAvailable(path: string): boolean {
  const can = useAuth((s) => s.can);
  return useMemo(() => getModules().some((m) => m.path === path && can(m.permission)), [path, can]);
}

function Row({ k, v }: { k: string; v: string }) {
  return (
    <Box sx={{ display: 'flex', justifyContent: 'space-between', gap: 1, py: 0.25, borderBottom: 1, borderColor: 'divider' }}>
      <Typography variant="caption" color="text.secondary">{k}</Typography>
      <Typography variant="caption" sx={{ fontVariantNumeric: 'tabular-nums', fontWeight: 600 }}>{v}</Typography>
    </Box>
  );
}

/** Live RMS panel for the selected component: values update through the shared WebSocket; trend from stored telemetry. */
export function LiveRmsPanel({ nodeId, onClose }: { nodeId: string; onClose: () => void }) {
  const node = useSld((s) => s.nodes.find((n) => n.id === nodeId));
  const live = useSld((s) => s.live[nodeId]);
  const d = (node?.data ?? {}) as SldNodeData;
  const assetId = d.asset_id ?? null;
  const [metric, setMetric] = useState<Metric>('loading_pct');
  const [points, setPoints] = useState<[number, number][]>([]);
  const lastVal = useRef<unknown>(null);
  const hasGis = useRouteAvailable('/gis');
  const hasAsset = useRouteAvailable('/assets/:assetId');
  const hasLf = useRouteAvailable('/loadflow');
  const scope = useSld((s) => s.meta?.scope);

  useEffect(() => {
    setPoints([]);
    if (!assetId) return;
    let alive = true;
    telemetrySeries(assetId, [metric], '1h')
      .then((r) => alive && setPoints(r.points.filter((p) => typeof p[metric] === 'number').map((p) => [new Date(p.ts as string).getTime(), p[metric] as number])))
      .catch(() => undefined);
    return () => { alive = false; };
  }, [assetId, metric]);

  const cur = live?.values?.[metric];
  useEffect(() => {
    if (typeof cur === 'number' && cur !== lastVal.current) {
      lastVal.current = cur;
      setPoints((p) => [...p.slice(-239), [Date.now(), cur]]);
    }
  }, [cur]);

  const option = useMemo(() => ({
    grid: { left: 42, right: 10, top: 12, bottom: 22 },
    xAxis: { type: 'time' as const },
    yAxis: { type: 'value' as const, scale: true, name: METRICS[metric].unit, nameGap: 6 },
    tooltip: { trigger: 'axis' as const },
    series: [{ type: 'line' as const, data: points, showSymbol: false, smooth: true, areaStyle: { opacity: 0.12 } }],
  }), [points, metric]);

  const v = live?.values ?? {};
  const age = live?.age_s;
  return (
    <Paper variant="outlined" sx={{ p: 1.5, overflowY: 'auto', height: '100%' }} aria-label="Live RMS">
      <Stack direction="row" alignItems="center" spacing={1}>
        <Box sx={{ flex: 1, minWidth: 0 }}>
          <Typography variant="subtitle2" noWrap>{d.label || nodeId}</Typography>
          <Typography variant="caption" color="text.secondary" noWrap>{assetId ?? 'not linked to an asset'} · {node?.type?.replace(/_/g, ' ')}</Typography>
        </Box>
        <IconButton size="small" onClick={onClose} aria-label="Close live panel"><CloseIcon fontSize="small" /></IconButton>
      </Stack>
      {!assetId || !live ? (
        <Typography variant="body2" color="text.secondary" sx={{ mt: 1 }}>{assetId ? 'No live data yet for this element.' : 'Link the element to a registry asset (Properties) to see live values.'}</Typography>
      ) : (
        <>
          <Stack direction="row" spacing={0.75} sx={{ my: 1 }} flexWrap="wrap" useFlexGap alignItems="center">
            <StatusChip level={CHIP[live.level]} label={LEVEL_LABEL[live.level]} size="small" />
            <DataClassBadge dataClass="measured" />
            {live.gap && <Chip size="small" color="warning" variant="outlined" label="no telemetry" />}
            {live.stale && <Chip size="small" variant="outlined" label="stale" />}
            {live.alarm && <Chip size="small" color="error" label={`${live.alarm.count} alert${live.alarm.count > 1 ? 's' : ''}`} />}
          </Stack>
          {live.has_telemetry ? (
            <>
              <Row k="Voltage R / Y / B (V)" v={`${fmt(v.v_r, 0)} / ${fmt(v.v_y, 0)} / ${fmt(v.v_b, 0)}`} />
              <Row k="Voltage (pu · kV LL)" v={`${fmt(v.v_pu, 3)} · ${fmt(v.v_ll_kv, 2)}`} />
              <Row k="Current R / Y / B (A)" v={`${fmt(v.i_r, 0)} / ${fmt(v.i_y, 0)} / ${fmt(v.i_b, 0)}`} />
              <Row k="Active power" v={fmt(v.p_kw, 0, 'kW')} />
              <Row k="Reactive power" v={fmt(v.q_kvar, 0, 'kVAr')} />
              <Row k="Apparent power" v={fmt(v.s_kva, 0, 'kVA')} />
              <Row k="Power factor" v={fmt(v.pf, 3)} />
              <Row k="Frequency" v={fmt(v.freq_hz, 2, 'Hz')} />
              <Row k="Loading" v={fmt(v.loading_pct, 1, '%')} />
              {v.temp_c != null && <Row k="Oil temperature" v={fmt(v.temp_c, 1, '°C')} />}
              {v.tap_pos != null && <Row k="Tap position" v={String(v.tap_pos)} />}
              <Row k="Energy" v={fmt(v.energy_kwh, 0, 'kWh')} />
              <Row k="Last update" v={age != null ? `${Math.round(age)} s ago` : '—'} />
              <ToggleButtonGroup size="small" exclusive value={metric} onChange={(_, m) => m && setMetric(m)} sx={{ mt: 1.25, flexWrap: 'wrap' }}>
                {(Object.keys(METRICS) as Metric[]).map((m) => <ToggleButton key={m} value={m} sx={{ fontSize: 11, py: 0.25 }}>{METRICS[m].label}</ToggleButton>)}
              </ToggleButtonGroup>
              <EChart option={option} height={150} ariaLabel={`${METRICS[metric].label} trend for ${assetId}`} />
              <Typography variant="caption" color="text.secondary">Last hour of stored telemetry, extended live from the WebSocket stream.</Typography>
            </>
          ) : (
            <Typography variant="body2" color="text.secondary">This element has no telemetry in the database — its colour is derived from the network topology{live.inferred ? ' and its neighbours' : ''}.</Typography>
          )}
        </>
      )}
      <Stack direction="row" spacing={1} sx={{ mt: 1.5 }} flexWrap="wrap" useFlexGap>
        {assetId && hasAsset && <Button size="small" variant="outlined" component={RouterLink} to={`/assets/${encodeURIComponent(assetId)}`}>Asset page</Button>}
        {assetId && hasGis && <Button size="small" variant="outlined" component={RouterLink} to={`/gis?asset=${encodeURIComponent(assetId)}`}>Show on map</Button>}
        {hasLf && scope?.id && <Button size="small" variant="outlined" component={RouterLink} to={`/loadflow?scope=${scope.type}:${encodeURIComponent(scope.id)}`}>Load flow</Button>}
      </Stack>
    </Paper>
  );
}
