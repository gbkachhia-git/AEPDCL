import { Alert, Box, Chip, LinearProgress, Stack, Typography } from '@mui/material';
import { DataClassBadge } from '@/components/DataClassBadge';
import { useApiQuery } from '@/hooks/useApi';

export interface SupplyShare {
  source: string;
  kind?: string;
  p_mw: number | null;
  share_pct: number;
}
export interface SupplyEnd {
  bus: string;
  sources: SupplyShare[];
}
export interface SourceSupplyData {
  asset_id: string;
  asset_type: string;
  basis: 'load' | 'flow' | 'bus' | 'source' | 'open_point' | 'none';
  p_mw: number | null;
  sources: SupplyShare[];
  note: string | null;
  via?: string | null;
  ends?: SupplyEnd[];
  tie?: { feeder_a?: string | null; feeder_b?: string | null } | null;
  alternates?: { tie_id: string; state: string; other_feeder: string | null; other_feeder_p_mw: number | null; other_feeder_sources: SupplyShare[] }[];
  source_summary?: { kind?: string; generation_mw: number; served_load_mw: number | null; attributed_loss_mw: number | null; share_of_supply_pct: number | null };
  snapshot?: { requested_ts?: string | null; newest_sample?: string | null };
}

/** Asset types the load flow can attribute (everything with a branch, bus, load or injection). */
export const SOURCE_SUPPLY_TYPES = new Set([
  'distribution_transformer', 'lt_feeder', 'smart_meter', 'consumer', 'feeder', 'power_transformer', 'circuit_breaker', 'isolator', 'switch',
  'busbar', 'substation', 'grid_source', 'solar_pv', 'wind', 'bess', 'other_der',
]);

const KIND_COLOR: Record<string, string> = { grid: '#3b9dff', solar: '#f2b134', bess: '#2e9e5b', wind: '#7bd3ea', other: '#8b95a1' };
const colorOf = (kind?: string) => KIND_COLOR[kind ?? 'other'] ?? KIND_COLOR.other;
const fmtMw = (v: number | null | undefined) => (v == null ? '–' : Math.abs(v) < 1 ? `${(v * 1000).toFixed(0)} kW` : `${v.toFixed(2)} MW`);

export function ShareBars({ rows, empty }: { rows: SupplyShare[]; empty?: string }) {
  if (!rows.length) return <Typography variant="caption" color="text.secondary">{empty ?? 'No power from any source.'}</Typography>;
  return (
    <Stack spacing={0.75}>
      {rows.map((s) => (
        <Box key={s.source}>
          <Stack direction="row" justifyContent="space-between" alignItems="baseline">
            <Typography variant="caption" sx={{ fontFamily: 'JetBrains Mono, monospace' }}>
              {s.source}
              {s.kind && s.kind !== 'grid' ? ` · ${s.kind}` : ''}
            </Typography>
            <Typography variant="caption" sx={{ fontWeight: 700 }}>
              {s.share_pct.toFixed(1)} %{s.p_mw != null ? ` · ${fmtMw(s.p_mw)}` : ''}
            </Typography>
          </Stack>
          <LinearProgress variant="determinate" value={Math.min(100, Math.max(0, s.share_pct))} aria-label={`${s.source} share`}
            sx={{ height: 7, borderRadius: 4, bgcolor: 'action.hover', '& .MuiLinearProgress-bar': { bgcolor: colorOf(s.kind), borderRadius: 4 } }} />
        </Box>
      ))}
    </Stack>
  );
}

/** "Source-wise supply" of one asset from `/loadflow/asset-sources` (calculated: flow tracing on an AC load flow). */
export function SourceSupply({ assetId, assetType }: { assetId: string; assetType: string }) {
  const enabled = SOURCE_SUPPLY_TYPES.has(assetType);
  const q = useApiQuery<SourceSupplyData>('/loadflow/asset-sources', { asset_id: assetId }, { enabled, retry: false, staleTime: 15_000, refetchInterval: 30_000 });
  if (!enabled) return null;
  if (q.isLoading) return <LinearProgress aria-label="Computing source-wise supply" />;
  if (q.isError) {
    return <Typography variant="body2" color="text.secondary">Source-wise supply is not available for this asset right now ({q.error?.message ?? 'load flow not available'}).</Typography>;
  }
  const d = q.data;
  if (!d || !d.basis) return null;
  const basisLabel = { load: 'consumption', flow: 'power flowing through', bus: 'power arriving at the bus', source: 'generation', open_point: 'open point', none: '' }[d.basis];

  return (
    <Stack spacing={1} data-testid="source-supply">
      <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap" useFlexGap>
        <DataClassBadge dataClass="calculated" compact />
        {d.p_mw != null && d.basis !== 'none' && d.basis !== 'open_point' && <Chip size="small" variant="outlined" label={`${basisLabel}: ${fmtMw(d.p_mw)}`} />}
        {d.via && <Chip size="small" variant="outlined" label={`via ${d.via}`} />}
      </Stack>

      {d.basis === 'source' && d.source_summary && (
        <Stack spacing={0.25}>
          <Typography variant="body2">
            Generation <b>{fmtMw(d.source_summary.generation_mw)}</b> · serves load <b>{fmtMw(d.source_summary.served_load_mw)}</b> · losses attributed <b>{fmtMw(d.source_summary.attributed_loss_mw)}</b>
            {d.source_summary.share_of_supply_pct != null ? ` · ${d.source_summary.share_of_supply_pct.toFixed(1)} % of all supply in this study` : ''}
          </Typography>
        </Stack>
      )}

      {(d.basis === 'load' || d.basis === 'flow' || d.basis === 'bus') && <ShareBars rows={d.sources} empty="No source supplies this asset in the solved snapshot." />}

      {d.basis === 'open_point' && (
        <Stack spacing={1}>
          {d.tie && (d.tie.feeder_a || d.tie.feeder_b) && <Typography variant="body2">Tie point between <b>{d.tie.feeder_a}</b> and <b>{d.tie.feeder_b}</b> — currently open.</Typography>}
          {(d.ends ?? []).map((e) => (
            <Box key={e.bus}>
              <Typography variant="caption" color="text.secondary">Side {e.bus} is supplied by</Typography>
              <ShareBars rows={e.sources} empty="De-energised side." />
            </Box>
          ))}
        </Stack>
      )}

      {d.alternates && d.alternates.length > 0 && (
        <Box>
          <Typography variant="caption" color="text.secondary">Alternate feeding (tie points of this feeder)</Typography>
          {d.alternates.map((a) => (
            <Box key={a.tie_id} sx={{ mt: 0.5, p: 1, border: 1, borderColor: 'divider', borderRadius: 1 }}>
              <Typography variant="body2">
                <b>{a.tie_id}</b> · <span>{a.state}</span> · other side <b>{a.other_feeder ?? '–'}</b>
                {a.other_feeder_p_mw != null ? ` (${fmtMw(a.other_feeder_p_mw)} now)` : ''}
              </Typography>
              <Typography variant="caption" color="text.secondary">
                {a.other_feeder_sources.length ? `Back-feed would come from: ${a.other_feeder_sources.map((s) => `${s.source} ${s.share_pct.toFixed(0)} %`).join(', ')}` : 'Other feeder not in this study scope.'}
              </Typography>
            </Box>
          ))}
        </Box>
      )}

      {d.note && <Alert severity="info" variant="outlined" sx={{ py: 0 }}>{d.note}</Alert>}
      <Typography variant="caption" color="text.disabled">
        Proportional flow sharing on an AC load flow (calculated from the telemetry snapshot, not a meter reading).
      </Typography>
    </Stack>
  );
}
