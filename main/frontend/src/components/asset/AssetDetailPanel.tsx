import CloseIcon from '@mui/icons-material/Close';
import ContentCopyIcon from '@mui/icons-material/ContentCopy';
import OpenInNewIcon from '@mui/icons-material/OpenInNew';
import PlaceIcon from '@mui/icons-material/Place';
import WarningAmberIcon from '@mui/icons-material/WarningAmber';
import {
  Alert,
  Box,
  Button,
  Chip,
  Divider,
  FormControlLabel,
  IconButton,
  Link as MuiLink,
  Stack,
  Switch,
  ToggleButton,
  ToggleButtonGroup,
  Tooltip,
  Typography,
} from '@mui/material';
import { useEffect, useMemo, useState } from 'react';
import { Link as RouterLink } from 'react-router-dom';
import { AssetLink, assetTypeIcon, assetTypeLabel } from '@/components/AssetLink';
import { DataClassBadge } from '@/components/DataClassBadge';
import { EChart } from '@/components/EChart';
import { SOURCE_SUPPLY_TYPES, SourceSupply } from './SourceSupply';
import { ErrorState, LoadingState } from '@/components/States';
import { useApiQuery } from '@/hooks/useApi';
import { useLive } from '@/hooks/useLive';
import { useThresholds } from '@/hooks/useThresholds';
import type { EChartsOption } from '@/lib/echarts';
import { isRegistered } from '@/modules/registry';
import { CLASS_LABEL, FALLBACK_COLORS, fmtValue } from '@/modules/gis/mapStyle';
import type { Cls, PanelData } from '@/modules/gis/api';

export interface AssetDetailPanelProps {
  assetId: string;
  /** `drawer` = compact side panel (GIS, SLD, dashboard); `page` = full width with larger chart. */
  variant?: 'drawer' | 'page';
  onClose?: () => void;
  /** "Show on map" — only offered when provided. */
  onLocate?: (p: PanelData) => void;
  /** When provided, linked assets call this instead of navigating (e.g. select on the map). */
  onNavigate?: (assetId: string) => void;
  /** Supply-path toggle (GIS only). */
  showTrace?: boolean;
  onToggleTrace?: (v: boolean) => void;
  /** Hide the header (the page variant renders its own). */
  hideHeader?: boolean;
}

/** `switch` -> `switches`, `busbar` -> `busbars`. */
export function pluralLabel(word: string, n: number): string {
  if (n === 1) return word;
  return /(s|x|z|ch|sh)$/.test(word) ? `${word}es` : `${word}s`;
}

const TREND_PRESETS: { key: string; label: string; field: string; unit: string }[] = [
  { key: 'loading_pct', label: 'Loading %', field: 'loading_pct', unit: '%' },
  { key: 'v_pu', label: 'Voltage pu', field: 'v_pu', unit: 'pu' },
  { key: 'p_kw', label: 'P kW', field: 'p_kw', unit: 'kW' },
  { key: 'q_kvar', label: 'Q kVAr', field: 'q_kvar', unit: 'kVAr' },
  { key: 'i_avg_a', label: 'Current A', field: 'i_avg_a', unit: 'A' },
  { key: 'pf', label: 'PF', field: 'pf', unit: '' },
  { key: 'temp_c', label: 'Temp °C', field: 'temp_c', unit: '°C' },
  { key: 'soc_pct', label: 'SoC %', field: 'soc_pct', unit: '%' },
  { key: 'irradiance_wm2', label: 'Irradiance', field: 'irradiance_wm2', unit: 'W/m²' },
];
const RANGES = ['1h', '6h', '24h', '7d'] as const;

interface Stat {
  key: string;
  label: string;
  unit: string;
  digits: number;
}
const GROUPS: { title: string; items: Stat[] }[] = [
  {
    title: 'Voltage',
    items: [
      { key: 'v_r', label: 'R', unit: 'V', digits: 1 },
      { key: 'v_y', label: 'Y', unit: 'V', digits: 1 },
      { key: 'v_b', label: 'B', unit: 'V', digits: 1 },
      { key: 'v_ll_kv', label: 'L–L', unit: 'kV', digits: 3 },
      { key: 'v_hv_kv', label: 'HV side', unit: 'kV', digits: 3 },
      { key: 'v_pu', label: 'Per-unit', unit: 'pu', digits: 3 },
    ],
  },
  {
    title: 'Current',
    items: [
      { key: 'i_r', label: 'R', unit: 'A', digits: 1 },
      { key: 'i_y', label: 'Y', unit: 'A', digits: 1 },
      { key: 'i_b', label: 'B', unit: 'A', digits: 1 },
      { key: 'i_avg_a', label: 'Average', unit: 'A', digits: 1 },
      { key: 'i_unbalance_pct', label: 'Unbalance', unit: '%', digits: 1 },
    ],
  },
  {
    title: 'Power',
    items: [
      { key: 'p_kw', label: 'Active', unit: 'kW', digits: 1 },
      { key: 'q_kvar', label: 'Reactive', unit: 'kVAr', digits: 1 },
      { key: 's_kva', label: 'Apparent', unit: 'kVA', digits: 1 },
      { key: 'pf', label: 'Power factor', unit: '', digits: 3 },
      { key: 'demand_kw', label: 'Demand', unit: 'kW', digits: 1 },
    ],
  },
  {
    title: 'Energy & quality',
    items: [
      { key: 'energy_kwh', label: 'Active energy', unit: 'kWh', digits: 0 },
      { key: 'energy_kvarh', label: 'Reactive energy', unit: 'kvarh', digits: 0 },
      { key: 'freq_hz', label: 'Frequency', unit: 'Hz', digits: 3 },
      { key: 'thd_v_pct', label: 'THD V', unit: '%', digits: 2 },
      { key: 'thd_i_pct', label: 'THD I', unit: '%', digits: 2 },
    ],
  },
  {
    title: 'Equipment',
    items: [
      { key: 'temp_c', label: 'Oil temp', unit: '°C', digits: 1 },
      { key: 'winding_temp_c', label: 'Winding temp', unit: '°C', digits: 1 },
      { key: 'tap_pos', label: 'Tap position', unit: '', digits: 0 },
      { key: 'soc_pct', label: 'State of charge', unit: '%', digits: 1 },
      { key: 'irradiance_wm2', label: 'Irradiance', unit: 'W/m²', digits: 0 },
      { key: 'module_temp_c', label: 'Module temp', unit: '°C', digits: 1 },
      { key: 'availability_pct', label: 'Availability', unit: '%', digits: 1 },
    ],
  },
];

const fmtAge = (s: number | null | undefined): string => {
  if (s == null) return '—';
  if (s < 90) return `${Math.round(s)} s ago`;
  if (s < 5400) return `${Math.round(s / 60)} min ago`;
  return `${(s / 3600).toFixed(1)} h ago`;
};
const fmtTs = (ts: string | null | undefined): string => (ts ? new Date(ts).toLocaleString() : '—');
const isSim = (origin?: string | null): boolean => !!origin && /^sim/i.test(origin);

export function AssetDetailPanel({ assetId, variant = 'drawer', onClose, onLocate, onNavigate, showTrace, onToggleTrace, hideHeader }: AssetDetailPanelProps) {
  const q = useApiQuery<PanelData>(`/gis/asset/${encodeURIComponent(assetId)}/panel`, undefined, { refetchInterval: 10_000, retry: false });
  const { thresholds, classify, color } = useThresholds();
  const d = q.data;
  const telId = d?.live?.source_asset_id ?? assetId;

  // live frames overlay the polled values between refreshes
  const [liveVals, setLiveVals] = useState<Record<string, unknown>>({});
  const [liveAt, setLiveAt] = useState<number | null>(null);
  useEffect(() => {
    setLiveVals({});
    setLiveAt(null);
  }, [assetId]);
  useLive(`telemetry:${telId}`, (f) => {
    const items = (f.type === 'telemetry_batch' ? (f.items as Record<string, unknown>[]) : [f]) as Record<string, unknown>[];
    for (const it of items) {
      if (it.asset_id === telId && it.values) {
        setLiveVals((prev) => ({ ...prev, ...(it.values as Record<string, unknown>) }));
        setLiveAt(Date.now());
      }
    }
  });
  const values = useMemo(() => ({ ...(d?.live?.values ?? {}), ...liveVals }), [d?.live?.values, liveVals]);

  const [trendKey, setTrendKey] = useState('loading_pct');
  const [range, setRange] = useState<(typeof RANGES)[number]>('6h');
  const available = TREND_PRESETS.filter((p) => values[p.field] != null);
  useEffect(() => {
    if (available.length && !available.some((p) => p.key === trendKey)) setTrendKey(available[0].key);
  }, [available, trendKey]);
  const preset = TREND_PRESETS.find((p) => p.key === trendKey) ?? TREND_PRESETS[0];
  const series = useApiQuery<{ points: Record<string, unknown>[]; bucket: string; data_class: string }>(
    '/telemetry/series',
    { asset_id: telId, fields: preset.field, range, bucket: 'auto' },
    { enabled: !!d && !!d.live, refetchInterval: 30_000, retry: false },
  );

  if (q.isLoading) return <LoadingState message="Loading asset…" />;
  if (q.isError || !d) {
    // the shell's HTTP layer throws ApiError (`status`); fall back to a raw axios error shape
    const err = q.error as { status?: number; response?: { status?: number } } | null;
    const status = err?.status ?? err?.response?.status;
    return <ErrorState error={q.error} title={status === 404 ? `Asset ${assetId} was not found (or is outside your scope)` : 'Could not load the asset'} onRetry={() => q.refetch()} />;
  }

  const snap = d.status_snapshot;
  const cls = snap.cls as Cls;
  const Icon = assetTypeIcon(d.asset_type);
  const statusColor = snap.color || FALLBACK_COLORS[cls] || FALLBACK_COLORS.unknown;
  const loading = (values.loading_pct as number | undefined) ?? snap.loading_pct;
  const compact = variant === 'drawer';
  const ref = (a: { asset_id: string; asset_type?: string | null; name?: string | null }) =>
    onNavigate ? (
      <MuiLink component="button" type="button" underline="hover" onClick={() => onNavigate(a.asset_id)} sx={{ textAlign: 'left', verticalAlign: 'baseline' }}>
        {a.asset_id}
      </MuiLink>
    ) : (
      <AssetLink asset={a} />
    );

  const statColor = (key: string, v: unknown): string | undefined => {
    if (typeof v !== 'number') return undefined;
    if (key === 'v_pu') return color.voltage(v);
    if (key === 'loading_pct') return color.loading(v);
    if (key === 'freq_hz') return color.frequency(v);
    if (key === 'pf') return classify.powerFactor(v) === 'normal' ? undefined : color.loading(95);
    if (key === 'temp_c' || key === 'winding_temp_c') return classify.temperature(v) === 'normal' ? undefined : color.loading(classify.temperature(v) === 'critical' ? 120 : 95);
    return undefined;
  };

  const trendOption: EChartsOption | null = (() => {
    const pts = (series.data?.points ?? []).filter((p) => typeof p[preset.field] === 'number');
    if (!pts.length) return null;
    const markLines =
      preset.field === 'loading_pct'
        ? [thresholds.loading.normalMax, thresholds.loading.warningMax, thresholds.loading.highMax]
        : preset.field === 'v_pu'
          ? [thresholds.voltage.normalLow, thresholds.voltage.normalHigh]
          : [];
    return {
      grid: { left: 48, right: 14, top: 14, bottom: 28 },
      tooltip: { trigger: 'axis', valueFormatter: (v: unknown) => (typeof v === 'number' ? `${v.toFixed(preset.field === 'v_pu' || preset.field === 'pf' ? 3 : 1)} ${preset.unit}` : String(v)) },
      xAxis: { type: 'time' },
      yAxis: { type: 'value', scale: true, name: preset.unit, nameGap: 8 },
      series: [
        {
          name: preset.label,
          type: 'line',
          showSymbol: false,
          smooth: false,
          sampling: 'lttb',
          lineStyle: { width: 2 },
          areaStyle: { opacity: 0.08 },
          data: pts.map((p) => [p.ts as string, p[preset.field] as number]),
          markLine: markLines.length
            ? { silent: true, symbol: 'none', lineStyle: { type: 'dashed', width: 1 }, label: { formatter: '{c}', position: 'insideEndTop' }, data: markLines.map((v) => ({ yAxis: v })) }
            : undefined,
        },
      ],
    } as EChartsOption;
  })();

  const linkButtons: { key: string; label: string; to: string; path: string }[] = [
    { key: 'sld', label: 'Single-line diagram', to: d.links.sld, path: '/sld' },
    { key: 'loadflow', label: 'Load flow', to: d.links.loadflow, path: '/loadflow' },
    { key: 'rms', label: 'RMS monitor', to: d.links.rms, path: '/rms' },
  ].filter((l) => isRegistered(l.path));

  return (
    <Box sx={{ p: compact ? 2 : 0 }} data-testid="asset-detail-panel">
      {!hideHeader && (
        <Stack direction="row" spacing={1.25} alignItems="flex-start">
          <Box sx={{ width: 40, height: 40, borderRadius: 1.5, bgcolor: statusColor, color: '#fff', display: 'grid', placeItems: 'center', flexShrink: 0 }} aria-hidden>
            <Icon />
          </Box>
          <Box sx={{ minWidth: 0, flex: 1 }}>
            <Typography variant={compact ? 'subtitle1' : 'h6'} sx={{ lineHeight: 1.25, fontWeight: 700 }}>
              {d.name}
            </Typography>
            <Stack direction="row" spacing={0.75} alignItems="center" flexWrap="wrap" useFlexGap sx={{ mt: 0.25 }}>
              <Typography variant="caption" sx={{ fontFamily: 'JetBrains Mono, monospace' }}>
                {d.asset_id}
              </Typography>
              <Tooltip title="Copy asset ID">
                <IconButton size="small" aria-label="Copy asset ID" onClick={() => navigator.clipboard?.writeText(d.asset_id)} sx={{ p: 0.25 }}>
                  <ContentCopyIcon sx={{ fontSize: 14 }} />
                </IconButton>
              </Tooltip>
              <Typography variant="caption" color="text.secondary">
                · {assetTypeLabel(d.asset_type)}
              </Typography>
            </Stack>
          </Box>
          {onClose && (
            <IconButton size="small" aria-label="Close panel" onClick={onClose}>
              <CloseIcon />
            </IconButton>
          )}
        </Stack>
      )}

      <Stack direction="row" spacing={0.75} flexWrap="wrap" useFlexGap sx={{ mt: 1.25 }}>
        <Chip size="small" label={CLASS_LABEL[cls] ?? cls} sx={{ bgcolor: statusColor, color: cls === 'warning' ? '#1f2937' : '#fff', fontWeight: 600 }} />
        {snap.position && <Chip size="small" variant="outlined" label={`Position: ${snap.position}`} />}
        <DataClassBadge dataClass="measured" origin={isSim(d.live?.origin) ? 'simulator' : d.live?.origin} />
        {d.synthetic && (
          <Tooltip title="Generated demonstration asset — not a real DISCOM asset.">
            <Chip size="small" variant="outlined" label="Synthetic" />
          </Tooltip>
        )}
      </Stack>

      {d.outage && (
        <Alert severity="error" icon={<WarningAmberIcon />} sx={{ mt: 1.5 }}>
          <b>Outage</b> — {d.outage.source}
          {d.outage.since ? ` since ${fmtTs(d.outage.since)}` : ''}
          {d.outage.cause ? ` · ${d.outage.cause}` : ''}
          {d.outage.affected_consumers != null ? ` · ${d.outage.affected_consumers} consumers affected` : ''}
        </Alert>
      )}

      {loading != null && (
        <Box sx={{ mt: 1.75 }}>
          <Stack direction="row" justifyContent="space-between">
            <Typography variant="caption" color="text.secondary">
              Current loading
            </Typography>
            <Typography variant="caption" sx={{ fontWeight: 700, color: color.loading(loading) }}>
              {loading.toFixed(1)} %
            </Typography>
          </Stack>
          <LoadingBar pct={loading} color={color.loading(loading)} marks={[thresholds.loading.normalMax, thresholds.loading.warningMax, thresholds.loading.highMax]} />
        </Box>
      )}

      <Section title="Identity & connectivity" dense={compact}>
        <KV k="Asset ID" v={d.asset_id} mono />
        <KV k="Name" v={d.name} />
        <KV k="Type" v={assetTypeLabel(d.asset_type)} />
        {d.substation && <KV k="Substation" v={<>{ref(d.substation)} {d.substation.name ? <Muted> · {d.substation.name}</Muted> : null}</>} />}
        {d.feeder && <KV k="Feeder" v={<>{ref(d.feeder)} {d.feeder.name ? <Muted> · {d.feeder.name}</Muted> : null}</>} />}
        <KV k="Upstream" v={d.upstream.length ? <Wrap>{d.upstream.map((u) => <span key={u.asset_id}>{ref(u)}</span>)}</Wrap> : <Muted>none (source)</Muted>} />
        <KV
          k="Downstream"
          v={
            d.downstream_total ? (
              <>
                <Muted>{Object.entries(d.downstream_counts).map(([t, n]) => `${n} ${pluralLabel(assetTypeLabel(t).toLowerCase(), n)}`).join(' · ')}</Muted>
                <Wrap>{d.downstream.slice(0, 8).map((u) => <span key={u.asset_id}>{ref(u)}</span>)}{d.downstream.length > 8 ? <Muted>+{d.downstream.length - 8} more</Muted> : null}</Wrap>
              </>
            ) : (
              <Muted>none</Muted>
            )
          }
        />
        <KV k="Voltage level" v={d.voltage_kv != null ? `${d.voltage_kv} kV` : '—'} />
        <KV k="Rated capacity" v={[d.rated_kva != null ? `${d.rated_kva.toLocaleString()} kVA` : null, d.rated_a != null ? `${d.rated_a.toLocaleString()} A` : null, d.rated_kw != null ? `${d.rated_kw} kW` : null].filter(Boolean).join(' · ') || '—'} />
        {d.phases != null && <KV k="Phases" v={String(d.phases)} />}
        {d.consumer_count != null && d.consumer_count > 0 && <KV k="Consumers served" v={String(d.consumer_count)} />}
        {d.consumer && <KV k="Consumer" v={`${d.consumer.name ?? d.consumer.consumer_id} · ${d.consumer.category ?? ''} · ${d.consumer.connected_load_kw ?? '—'} kW connected`} />}
        {d.org_path?.length ? <KV k="Organisation" v={<Muted>{d.org_path.map((o) => o.name).join(' › ')}</Muted>} /> : null}
        {d.health_score != null && <KV k="Health score" v={d.health_score.toFixed(0)} />}
      </Section>

      <Section title="Live measurements" dense={compact} right={<Typography variant="caption" color="text.secondary">{liveAt ? 'live' : 'polled'} · {fmtAge(d.live?.age_s)}</Typography>}>
        {!d.live ? (
          <Alert severity="warning" variant="outlined">
            No telemetry has been received for this asset.
          </Alert>
        ) : (
          GROUPS.map((g) => {
            const items = g.items.filter((s) => values[s.key] != null);
            if (!items.length) return null;
            return (
              <Box key={g.title} sx={{ mb: 1.25 }}>
                <Typography variant="overline" color="text.secondary">
                  {g.title}
                </Typography>
                <Box sx={{ display: 'grid', gridTemplateColumns: compact ? 'repeat(3, 1fr)' : 'repeat(auto-fill, minmax(130px, 1fr))', gap: 0.75 }}>
                  {items.map((s) => {
                    const v = values[s.key];
                    const c = statColor(s.key, v);
                    return (
                      <Box key={s.key} sx={{ p: 0.75, border: 1, borderColor: 'divider', borderRadius: 1, borderLeft: c ? `3px solid ${c}` : undefined }}>
                        <Typography variant="caption" color="text.secondary" component="div" noWrap>
                          {s.label}
                        </Typography>
                        <Typography variant="body2" sx={{ fontWeight: 600, fontVariantNumeric: 'tabular-nums' }}>
                          {typeof v === 'number' ? v.toLocaleString(undefined, { maximumFractionDigits: s.digits, minimumFractionDigits: s.digits }) : String(v)}{' '}
                          <Typography component="span" variant="caption" color="text.secondary">
                            {s.unit}
                          </Typography>
                        </Typography>
                      </Box>
                    );
                  })}
                </Box>
              </Box>
            );
          })
        )}
      </Section>

      {SOURCE_SUPPLY_TYPES.has(d.asset_type) && (
        <Section title="Source-wise supply" dense={compact}>
          <SourceSupply assetId={d.asset_id} assetType={d.asset_type} />
        </Section>
      )}

      <Section title="Communication" dense={compact}>
        <KV
          k="Status"
          v={
            <Chip
              size="small"
              label={snap.comm === 'ok' ? 'Reporting' : snap.comm === 'stale' ? 'No recent data' : snap.comm === 'none' ? 'Never reported' : 'Not applicable'}
              sx={{ bgcolor: snap.comm === 'ok' ? FALLBACK_COLORS.normal : snap.comm === 'n/a' ? undefined : FALLBACK_COLORS.no_comms, color: snap.comm === 'n/a' ? undefined : '#fff' }}
              variant={snap.comm === 'n/a' ? 'outlined' : 'filled'}
            />
          }
        />
        <KV k="Last communication" v={d.live ? `${fmtTs(d.live.last_seen_at)} (${fmtAge(d.live.age_s)})` : '—'} />
        <KV k="Last sample time" v={d.live ? fmtTs(d.live.ts) : '—'} />
        {d.live?.quality && <KV k="Quality" v={`${d.live.quality}${d.live.origin ? ` · ${d.live.origin}` : ''}`} />}
      </Section>

      <Section title={`Active alarms${d.alarms.length ? ` (${d.alarms.length})` : ''}`} dense={compact}>
        {!d.alarms_available ? (
          <Typography variant="body2" color="text.secondary">
            Alert feed not available yet.
          </Typography>
        ) : d.alarms.length === 0 ? (
          <Typography variant="body2" color="text.secondary">
            No active alarms for this asset.
          </Typography>
        ) : (
          <Stack spacing={0.75}>
            {d.alarms.map((a) => (
              <Box key={a.id} sx={{ p: 1, border: 1, borderColor: 'divider', borderRadius: 1, borderLeft: `4px solid ${sevColor(a.severity)}` }}>
                <Typography variant="body2" sx={{ fontWeight: 600 }}>
                  {a.title}
                </Typography>
                <Typography variant="caption" color="text.secondary">
                  {a.severity} · {a.category.replace(/_/g, ' ')} · {a.state} · {fmtTs(a.raised_at)}
                  {a.value != null ? ` · ${fmtValue(a.value, a.unit)}` : ''}
                </Typography>
              </Box>
            ))}
          </Stack>
        )}
      </Section>

      <Section title="Historical trend" dense={compact} right={<DataClassBadge dataClass="measured" compact />}>
        {!d.live ? (
          <Typography variant="body2" color="text.secondary">
            No history — this asset has not reported telemetry.
          </Typography>
        ) : (
          <>
            <Stack direction="row" spacing={1} flexWrap="wrap" useFlexGap alignItems="center" sx={{ mb: 0.5 }}>
              <ToggleButtonGroup size="small" exclusive value={trendKey} onChange={(_, v) => v && setTrendKey(v)} aria-label="Trend measurement" sx={{ flexWrap: 'wrap' }}>
                {available.map((p) => (
                  <ToggleButton key={p.key} value={p.key} sx={{ py: 0.25, px: 1, textTransform: 'none' }}>
                    {p.label}
                  </ToggleButton>
                ))}
              </ToggleButtonGroup>
              <ToggleButtonGroup size="small" exclusive value={range} onChange={(_, v) => v && setRange(v)} aria-label="Trend range">
                {RANGES.map((r) => (
                  <ToggleButton key={r} value={r} sx={{ py: 0.25, px: 1 }}>
                    {r}
                  </ToggleButton>
                ))}
              </ToggleButtonGroup>
            </Stack>
            {series.isLoading ? (
              <LoadingState message="Loading trend…" minHeight={120} />
            ) : trendOption ? (
              <EChart option={trendOption} height={compact ? 190 : 280} ariaLabel={`${preset.label} trend for ${d.asset_id}`} />
            ) : (
              <Typography variant="body2" color="text.secondary" sx={{ py: 2 }}>
                No stored samples in this range.
              </Typography>
            )}
          </>
        )}
      </Section>

      <Divider sx={{ my: 1.5 }} />
      <Stack spacing={1}>
        {onToggleTrace && (
          <FormControlLabel
            control={<Switch size="small" checked={!!showTrace} onChange={(_, v) => onToggleTrace(v)} />}
            label={<Typography variant="body2">Highlight supply path on map</Typography>}
          />
        )}
        <Stack direction="row" spacing={1} flexWrap="wrap" useFlexGap>
          {onLocate && d.lat != null && (
            <Button size="small" variant="outlined" startIcon={<PlaceIcon />} onClick={() => onLocate(d)}>
              Show on map
            </Button>
          )}
          {compact && (
            <Button size="small" variant="outlined" component={RouterLink} to={d.links.asset} startIcon={<OpenInNewIcon />}>
              Full details
            </Button>
          )}
          {linkButtons.map((l) => (
            <Button key={l.key} size="small" variant="text" component={RouterLink} to={l.to}>
              {l.label}
            </Button>
          ))}
        </Stack>
      </Stack>
      <Typography variant="caption" color="text.disabled" component="div" sx={{ mt: 1 }}>
        Source: telemetry_latest · as of {fmtTs(d.as_of)}
      </Typography>
    </Box>
  );
}

// ------------------------------------------------------------------ small pieces
const sevColor = (s: string): string => ({ critical: FALLBACK_COLORS.critical, high: FALLBACK_COLORS.high, medium: FALLBACK_COLORS.warning, low: '#64748b' })[s] ?? '#64748b';

function Section({ title, children, dense, right }: { title: string; children: React.ReactNode; dense?: boolean; right?: React.ReactNode }) {
  return (
    <Box sx={{ mt: dense ? 2 : 2.5 }}>
      <Stack direction="row" alignItems="center" justifyContent="space-between" sx={{ mb: 0.75 }}>
        <Typography variant="subtitle2">{title}</Typography>
        {right}
      </Stack>
      {children}
    </Box>
  );
}

function KV({ k, v, mono }: { k: string; v: React.ReactNode; mono?: boolean }) {
  return (
    <Box sx={{ display: 'flex', gap: 1, py: 0.35, alignItems: 'baseline', borderBottom: 1, borderColor: 'divider', '&:last-of-type': { borderBottom: 0 } }}>
      <Typography variant="caption" color="text.secondary" sx={{ width: 112, flexShrink: 0 }}>
        {k}
      </Typography>
      <Typography variant="body2" component="div" sx={{ minWidth: 0, wordBreak: 'break-word', fontFamily: mono ? 'JetBrains Mono, monospace' : undefined }}>
        {v}
      </Typography>
    </Box>
  );
}

const Muted = ({ children }: { children: React.ReactNode }) => (
  <Typography component="span" variant="caption" color="text.secondary">
    {children}
  </Typography>
);
const Wrap = ({ children }: { children: React.ReactNode }) => (
  <Box sx={{ display: 'flex', flexWrap: 'wrap', columnGap: 1, rowGap: 0.25 }}>{children}</Box>
);

/** Loading bar 0–120 % with tick marks at the configured limits. */
export function LoadingBar({ pct, color, marks }: { pct: number; color: string; marks: number[] }) {
  const max = 120;
  const w = Math.max(0, Math.min(100, (pct / max) * 100));
  return (
    <Box sx={{ position: 'relative', height: 10, borderRadius: 5, bgcolor: 'action.hover', mt: 0.5 }} role="meter" aria-valuenow={Math.round(pct)} aria-valuemin={0} aria-valuemax={max} aria-label="Loading percentage">
      <Box sx={{ width: `${w}%`, height: '100%', borderRadius: 5, bgcolor: color, transition: 'width 300ms ease' }} />
      {marks.map((m) => (
        <Box key={m} sx={{ position: 'absolute', top: -2, bottom: -2, left: `${(m / max) * 100}%`, width: 1.5, bgcolor: 'text.disabled', opacity: 0.7 }} title={`${m} %`} />
      ))}
    </Box>
  );
}
