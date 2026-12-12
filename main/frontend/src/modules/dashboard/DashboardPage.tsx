import { Alert, Box, Card, CardActionArea, Chip, Skeleton, ToggleButton, ToggleButtonGroup, Tooltip, Typography } from '@mui/material';
import ElectricalServicesIcon from '@mui/icons-material/ElectricalServices';
import TimelineIcon from '@mui/icons-material/Timeline';
import TransformIcon from '@mui/icons-material/Transform';
import HomeWorkIcon from '@mui/icons-material/HomeWork';
import ElectricMeterIcon from '@mui/icons-material/ElectricMeter';
import WbSunnyIcon from '@mui/icons-material/WbSunny';
import BoltIcon from '@mui/icons-material/Bolt';
import { useQueryClient } from '@tanstack/react-query';
import { useEffect, useMemo, useState, type ElementType } from 'react';
import { Link as RouterLink } from 'react-router-dom';
import { ErrorState, StatusChip } from '@/components';
import { EChart } from '@/components/EChart';
import { api } from '@/lib/http';
import { isRegistered } from '@/modules/registry';
import { alarmsOption, demandOption, distributionOption, energySourceOption } from './charts';
import { useDashboardInsights, useDashboardSeries, useDashboardSummary } from './api';
import { ChartCard } from './components/ChartCard';
import { ExportMenu } from './components/ExportMenu';
import { InsightsPanel } from './components/InsightsPanel';
import { KpiTile } from './components/KpiTile';
import { TopList, type Col } from './components/TopList';
import { VIEW_HINT, VIEW_KPIS, VIEW_LABEL, fmtAge, fmtNumber, fmtTime, insightsForView, resolveDrilldown } from './helpers';
import type { Kpi, Summary, ViewKey } from './types';

const VIEW_KEY = 'discom.dashboard.view';
const INFRA_ICONS: Record<string, ElementType> = {
  substations: ElectricalServicesIcon, feeders: TimelineIcon, distribution_transformers: TransformIcon, consumers: HomeWorkIcon,
  smart_meters: ElectricMeterIcon, der_installations: WbSunnyIcon, network_capacity_mva: BoltIcon,
};
const GRID = (min: number) => ({ display: 'grid', gap: 2, gridTemplateColumns: `repeat(auto-fill, minmax(${min}px, 1fr))` });

function readStoredView(): ViewKey | null {
  try {
    const v = localStorage.getItem(VIEW_KEY);
    return v === 'executive' || v === 'operational' || v === 'engineering' ? v : null;
  } catch {
    return null;
  }
}

/** Compact "what the network is made of" strip — every figure from the asset registry, each a drill-down. */
function InfraStrip({ s, loading }: { s?: Summary; loading: boolean }) {
  const ids = s?.groups.infrastructure ?? ['substations', 'feeders', 'distribution_transformers', 'consumers', 'smart_meters', 'der_installations', 'network_capacity_mva'];
  return (
    <Box sx={{ display: 'grid', gap: 1.5, gridTemplateColumns: { xs: 'repeat(2, 1fr)', sm: 'repeat(4, 1fr)', lg: `repeat(${ids.length}, 1fr)` } }} aria-label="Grid infrastructure">
      {ids.map((id) => {
        const k: Kpi | undefined = s?.kpis[id];
        const Icon = INFRA_ICONS[id] ?? BoltIcon;
        const to = k ? resolveDrilldown(k.drilldown, isRegistered) : null;
        const inner = (
          <Box sx={{ p: 1.5, display: 'flex', alignItems: 'center', gap: 1.25 }}>
            <Icon sx={{ color: 'text.secondary' }} />
            <Box sx={{ minWidth: 0 }}>
              {loading || !k ? (
                <Skeleton width={60} height={28} />
              ) : (
                <Typography className="mono" sx={{ fontSize: '1.25rem', fontWeight: 600, lineHeight: 1.2 }}>
                  {fmtNumber(k.value as number, 1)}
                  {k.unit && <Typography component="span" variant="caption" color="text.secondary"> {k.unit}</Typography>}
                </Typography>
              )}
              <Typography variant="caption" color="text.secondary" sx={{ display: 'block', lineHeight: 1.25 }}>{k?.label ?? '…'}</Typography>
            </Box>
          </Box>
        );
        return (
          <Card key={id}>
            {to ? <CardActionArea component={RouterLink} to={to} aria-label={`${k?.label}: open details`}>{inner}</CardActionArea> : inner}
          </Card>
        );
      })}
    </Box>
  );
}

const fmtLoad = (r: { loading_pct?: number }) => (r.loading_pct != null ? `${r.loading_pct.toFixed(1)} %` : '—');
const colsLoad: Col[] = [
  { key: 'name', label: 'Name' },
  { key: 'loading_pct', label: 'Loading', align: 'right', render: fmtLoad },
  { key: 'rated_kva', label: 'Rated kVA', align: 'right', render: (r) => fmtNumber(r.rated_kva, 0) },
  { key: 'feeder_id', label: 'Feeder' },
];
const colsVolt: Col[] = [
  { key: 'name', label: 'Name' },
  { key: 'v_pu', label: 'Voltage', align: 'right', render: (r) => (r.v_pu != null ? `${r.v_pu.toFixed(3)} pu` : '—') },
  { key: 'class', label: 'Class', render: (r) => <StatusChip level={String(r.class).endsWith('critical') ? 'critical' : 'warning'} label={String(r.class).replace('_', ' ')} /> },
];
const colsComm: Col[] = [
  { key: 'name', label: 'Name' },
  { key: 'age_s', label: 'Silent for', align: 'right', render: (r) => fmtAge(r.age_s) },
  { key: 'reason', label: 'Reason' },
];
const colsOut: Col[] = [
  { key: 'name', label: 'Name' },
  { key: 'consumers', label: 'Consumers', align: 'right', render: (r) => fmtNumber(r.consumers, 0) },
  { key: 'ts', label: 'Since', render: (r) => fmtTime(r.ts) },
];

export default function DashboardPage() {
  const sum = useDashboardSummary();
  const series = useDashboardSeries();
  const insights = useDashboardInsights();
  const qc = useQueryClient();
  const [override, setOverride] = useState<ViewKey | null>(readStoredView);
  const s = sum.data;
  const view: ViewKey = override ?? s?.default_view ?? 'executive';
  useEffect(() => {
    try {
      if (override) localStorage.setItem(VIEW_KEY, override);
    } catch { /* storage unavailable — view just isn't remembered */ }
  }, [override]);
  const items = useMemo(() => insightsForView(insights.data?.items ?? [], view, view === 'executive' ? 7 : 8), [insights.data, view]);
  const ts = series.data;
  const kpi = (id: string) => s?.kpis[id];
  const loading = sum.isLoading;

  const refreshInsights = async () => {
    await api.get('/dashboard/insights', { params: { refresh: true } });
    await qc.invalidateQueries({ queryKey: ['/dashboard/insights'] });
  };

  if (sum.isError && !s) return <ErrorState error={sum.error} title="Dashboard unavailable" onRetry={() => sum.refetch()} />;
  const L = s?.lists;
  const cov = s?.coverage;
  const vk = VIEW_KPIS[view];

  const demandCard = (
    <ChartCard title="Demand and generation" subtitle={`net import at substations · DER output · ${s?.range.bucket ?? ''} buckets`} dataClass="measured" loading={series.isLoading} empty={!ts || ts.demand_generation.length === 0}
      emptyText="No substation telemetry in the selected range.">
      {ts && <EChart option={demandOption(ts.demand_generation)} height={290} ariaLabel="Demand and generation over time" />}
    </ChartCard>
  );
  const energyCard = (
    <ChartCard title="Energy by source" subtitle="integrated from bucket-average power (indicative)" dataClass="calculated" loading={series.isLoading} empty={!ts || ts.energy_by_source.length === 0}>
      {ts && <EChart option={energySourceOption(ts.energy_by_source)} height={290} ariaLabel="Energy by source" />}
    </ChartCard>
  );
  const loadCard = (key: 'transformers' | 'feeders', title: string) => (
    <ChartCard title={title} subtitle={`live loading · ${ts?.loading_distribution[key]?.n ?? 0} assets · coloured by class`} dataClass="measured" loading={series.isLoading} empty={!ts || (ts.loading_distribution[key]?.n ?? 0) === 0} minHeight={240}>
      {ts && <EChart option={distributionOption(ts.loading_distribution[key].bins, 'loading %')} height={240} ariaLabel={title} />}
    </ChartCard>
  );
  const voltCard = (key: 'distribution_transformers' | 'feeders', title: string) => (
    <ChartCard title={title} subtitle={`live voltage · ${ts?.voltage_distribution[key]?.n ?? 0} assets`} dataClass="measured" loading={series.isLoading} empty={!ts || (ts.voltage_distribution[key]?.n ?? 0) === 0} minHeight={240}>
      {ts && <EChart option={distributionOption(ts.voltage_distribution[key].bins, 'voltage pu')} height={240} ariaLabel={title} />}
    </ChartCard>
  );
  const alarmCard = (
    <ChartCard title="Alarms over time" subtitle="new alerts per bucket, by severity" dataClass="measured" loading={series.isLoading}
      empty={!ts || !ts.alarms_over_time.available || ts.alarms_over_time.points.length === 0} emptyText={ts && !ts.alarms_over_time.available ? 'Alert module not available.' : 'No alerts were raised in this range.'} minHeight={240}>
      {ts && <EChart option={alarmsOption(ts.alarms_over_time.points)} height={240} ariaLabel="Alarms over time" />}
    </ChartCard>
  );
  const listCards = (
    <>
      <TopList title="Overloaded transformers" rows={L?.overloaded_transformers ?? []} total={kpi('overloaded_transformers')?.value as number ?? 0} cols={colsLoad}
        viewAll={kpi('overloaded_transformers')?.drilldown} emptyText="No transformer is above its loading limit." />
      <TopList title="Low-voltage locations" rows={L?.low_voltage ?? []} total={kpi('low_voltage_locations')?.value as number ?? 0} cols={colsVolt}
        viewAll={kpi('low_voltage_locations')?.drilldown} emptyText="All monitored buses are above the normal band." />
      <TopList title="Communication failures" rows={L?.comm_failures ?? []} total={kpi('communication_failures')?.value as number ?? 0} cols={colsComm}
        viewAll={kpi('communication_failures')?.drilldown} emptyText="All assets are reporting." />
      <TopList title="Active outages" rows={L?.outages ?? []} total={kpi('active_outages')?.value as number ?? 0} cols={colsOut}
        viewAll={kpi('active_outages')?.drilldown} emptyText="No supply loss detected." />
    </>
  );

  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2.5 }}>
      <Box sx={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 1.5 }}>
        <Box sx={{ flex: 1, minWidth: 260 }}>
          <Typography variant="h5" component="h1" sx={{ fontWeight: 650 }}>Grid operations dashboard</Typography>
          <Typography variant="body2" color="text.secondary">
            {VIEW_HINT[view]} · {s ? `data as of ${fmtTime(s.as_of)}` : 'loading…'}
            {sum.isFetching && s ? ' · updating…' : ''}
          </Typography>
        </Box>
        <ToggleButtonGroup exclusive size="small" value={view} onChange={(_, v) => v && setOverride(v)} aria-label="Dashboard view">
          {(['executive', 'operational', 'engineering'] as ViewKey[]).map((v) => (
            <ToggleButton key={v} value={v} aria-label={`${VIEW_LABEL[v]} view`}>
              {VIEW_LABEL[v]}
              {s?.default_view === v && <Chip size="small" label="default" sx={{ ml: 0.75, height: 16, fontSize: '0.62rem' }} />}
            </ToggleButton>
          ))}
        </ToggleButtonGroup>
        <ExportMenu view={view} />
      </Box>

      {s?.stale && (
        <Alert severity="warning">
          Live telemetry is not arriving: figures show the <b>last-known values</b> (as of {fmtTime(s.as_of)}). Check the Integration Hub connectors.
        </Alert>
      )}
      {cov?.partial && (
        <Alert severity="info">
          The selected range extends beyond the telemetry held in the database ({cov.covered_pct ?? 0}% covered
          {cov.first_ts ? `, from ${fmtTime(cov.first_ts)}` : ''}): range figures (energy, peak, losses) cover the available data only.
        </Alert>
      )}

      <InfraStrip s={s} loading={loading} />

      {view === 'executive' && (
        <>
          <Box sx={GRID(250)}>{vk.headline.map((id) => <KpiTile key={id} kpi={kpi(id)} loading={loading} />)}</Box>
          <Box sx={{ display: 'grid', gap: 2, gridTemplateColumns: { xs: '1fr', lg: '2fr 1fr' } }}>
            {demandCard}
            <Box sx={{ display: 'grid', gap: 2, gridTemplateColumns: { xs: '1fr 1fr', lg: '1fr' }, alignContent: 'start' }}>
              {vk.status.map((id) => <KpiTile key={id} kpi={kpi(id)} loading={loading} />)}
            </Box>
          </Box>
          <Box sx={{ display: 'grid', gap: 2, gridTemplateColumns: { xs: '1fr', lg: '3fr 2fr' }, alignItems: 'start' }}>
            <InsightsPanel data={insights.data} loading={insights.isLoading} items={items} onRefresh={refreshInsights} />
            {energyCard}
          </Box>
        </>
      )}

      {view === 'operational' && (
        <>
          <Box sx={GRID(230)}>{vk.headline.map((id) => <KpiTile key={id} kpi={kpi(id)} loading={loading} />)}</Box>
          <Typography variant="overline" color="text.secondary">Needs attention</Typography>
          <Box sx={GRID(230)}>{vk.status.map((id) => <KpiTile key={id} kpi={kpi(id)} loading={loading} />)}</Box>
          <Box sx={{ display: 'grid', gap: 2, gridTemplateColumns: { xs: '1fr', lg: '1fr 1fr' } }}>{listCards}</Box>
          <Box sx={{ display: 'grid', gap: 2, gridTemplateColumns: { xs: '1fr', lg: '1fr 1fr' }, alignItems: 'start' }}>
            {demandCard}
            {alarmCard}
          </Box>
          <InsightsPanel data={insights.data} loading={insights.isLoading} items={items} title="Recommended corrective actions" onRefresh={refreshInsights} />
        </>
      )}

      {view === 'engineering' && (
        <>
          <Box sx={GRID(250)}>{vk.headline.map((id) => <KpiTile key={id} kpi={kpi(id)} loading={loading} />)}</Box>
          <Box sx={{ display: 'grid', gap: 2, gridTemplateColumns: { xs: '1fr', lg: '1fr 1fr' } }}>
            {loadCard('transformers', 'Transformer loading distribution')}
            {loadCard('feeders', 'Feeder loading distribution')}
            {voltCard('distribution_transformers', 'DT secondary voltage distribution')}
            {voltCard('feeders', 'Feeder voltage distribution')}
          </Box>
          <Box sx={GRID(230)}>{vk.status.map((id) => <KpiTile key={id} kpi={kpi(id)} loading={loading} />)}</Box>
          <Box sx={{ display: 'grid', gap: 2, gridTemplateColumns: { xs: '1fr', lg: '1fr 1fr' } }}>
            <TopList title="Overloaded transformers" rows={[...(L?.overloaded_transformers ?? []), ...(L?.high_loaded_transformers ?? [])].slice(0, 10)}
              total={(kpi('high_loaded_transformers')?.value as number) ?? 0} cols={colsLoad} viewAll={kpi('high_loaded_transformers')?.drilldown} emptyText="No transformer above the warning level." />
            <TopList title="Low-voltage locations" rows={L?.low_voltage ?? []} total={(kpi('low_voltage_locations')?.value as number) ?? 0} cols={colsVolt}
              viewAll={kpi('low_voltage_locations')?.drilldown} emptyText="All monitored buses are above the normal band." />
          </Box>
          {demandCard}
          <InsightsPanel data={insights.data} loading={insights.isLoading} items={items} title="Analytics: forecasts, risks and loss hotspots" onRefresh={refreshInsights} />
        </>
      )}

      {s && (
        <Tooltip describeChild title={Object.entries(s.definitions).map(([k, v]) => `${k.replace(/_/g, ' ')}: ${v}`).join('\n')}>
          <Typography variant="caption" color="text.secondary" sx={{ cursor: 'help', alignSelf: 'flex-start' }}>
            How these figures are calculated (hover) · range {s.range.key} · source: {s.source}
          </Typography>
        </Tooltip>
      )}
    </Box>
  );
}
