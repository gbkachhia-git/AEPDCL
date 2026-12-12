import { Alert, Box, Button, Chip, Paper, Stack, Tab, Table, TableBody, TableCell, TableHead, TableRow, Tabs, TextField, Typography } from '@mui/material';
import { useMemo, useState } from 'react';
import { AssetLink } from '@/components/AssetLink';
import { DataClassBadge } from '@/components/DataClassBadge';
import { EChart } from '@/components/EChart';
import { ErrorState } from '@/components/States';
import { StatCard } from '@/components/StatCard';
import { useApiQuery } from '@/hooks/useApi';
import { useBreadcrumbLabel } from '@/stores/breadcrumbs';
import { Caption, ExportButtons, ScopeSelect, WindowBanner, fmtKwh, fmtNum, fmtPct, fmtRs, useAnalyticsRange } from '../losses/analytics';
import type { Categories, DerPerf, EnergyMix, LfSources, PeriodTable } from '../losses/types';

const SRC_COLORS = { grid: '#3b9dff', solar: '#f59e0b', bess_discharge: '#a78bfa', bess_charge: '#7c6bb3' };

function MixTab() {
  const range = useAnalyticsRange();
  const [scope, setScope] = useState('network');
  const r = useApiQuery<EnergyMix>('/analytics/energy/summary', { ...range, scope }, { refetchInterval: 60_000 });
  const m = r.data;
  const pie = useMemo(() => (m ? {
    tooltip: { trigger: 'item' as const, formatter: (p: any) => `${p.name}<br/>${fmtKwh(p.value)} (${p.percent}%)` },
    series: [{ type: 'pie' as const, radius: ['45%', '72%'], data: m.mix.filter((x) => x.kwh > 0).map((x) => ({ name: x.label, value: x.kwh, itemStyle: { color: SRC_COLORS[x.source as keyof typeof SRC_COLORS] } })), label: { formatter: '{b}\n{d}%' } }],
  } : null), [m]);
  const tl = useMemo(() => (m ? {
    grid: { left: 60, right: 16, top: 34, bottom: 30 }, tooltip: { trigger: 'axis' as const }, legend: { top: 0 },
    xAxis: { type: 'category' as const, data: m.timeline.points.map((p) => (m.timeline.bucket === 'day' ? p.t : new Date(p.t).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }))) },
    yAxis: { type: 'value' as const, name: 'kWh' },
    series: [
      { name: 'Grid import', type: 'bar' as const, stack: 's', data: m.timeline.points.map((p) => p.grid), itemStyle: { color: SRC_COLORS.grid } },
      { name: 'Solar', type: 'bar' as const, stack: 's', data: m.timeline.points.map((p) => p.solar), itemStyle: { color: SRC_COLORS.solar } },
      { name: 'Battery discharge', type: 'bar' as const, stack: 's', data: m.timeline.points.map((p) => p.bess_discharge), itemStyle: { color: SRC_COLORS.bess_discharge } },
      { name: 'Demand served', type: 'line' as const, data: m.timeline.points.map((p) => p.demand), itemStyle: { color: '#22c7b8' } },
    ],
  } : null), [m]);
  const prof = useMemo(() => (m ? {
    grid: { left: 60, right: 16, top: 34, bottom: 30 }, tooltip: { trigger: 'axis' as const }, legend: { top: 0 },
    xAxis: { type: 'category' as const, name: 'hour (IST)', data: m.hourly_profile_ist.map((p) => p.hour_ist) }, yAxis: { type: 'value' as const, name: 'kWh per hour' },
    series: [
      { name: 'Grid import', type: 'line' as const, stack: 'p', areaStyle: {}, showSymbol: false, data: m.hourly_profile_ist.map((p) => p.grid), itemStyle: { color: SRC_COLORS.grid } },
      { name: 'Solar', type: 'line' as const, stack: 'p', areaStyle: {}, showSymbol: false, data: m.hourly_profile_ist.map((p) => p.solar), itemStyle: { color: SRC_COLORS.solar } },
      { name: 'Battery discharge', type: 'line' as const, stack: 'p', areaStyle: {}, showSymbol: false, data: m.hourly_profile_ist.map((p) => p.bess_discharge), itemStyle: { color: SRC_COLORS.bess_discharge } },
    ],
  } : null), [m]);
  if (r.isError) return <ErrorState error={r.error} onRetry={() => r.refetch()} />;
  const t = m?.totals;
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
      <Stack direction="row" spacing={1.5} sx={{ alignItems: 'center', flexWrap: 'wrap', rowGap: 1 }}>
        <ScopeSelect value={scope} onChange={setScope} /><DataClassBadge dataClass="calculated" /><Box sx={{ flex: 1 }} />
        <ExportButtons url="/analytics/energy/export" params={{ ...range, scope }} base="energy_by_source" />
      </Stack>
      <WindowBanner window={m?.window} warnings={m?.warnings} />
      <Box sx={{ display: 'grid', gridTemplateColumns: { xs: 'repeat(2, 1fr)', md: 'repeat(3, 1fr)', xl: 'repeat(6, 1fr)' }, gap: 1.5 }}>
        <StatCard label="Grid import" value={t ? fmtKwh(t.grid_kwh) : null} loading={r.isLoading} dataClass="measured" />
        <StatCard label="Solar generation" value={t ? fmtKwh(t.solar_kwh) : null} loading={r.isLoading} dataClass="measured" />
        <StatCard label="Battery net" value={t ? fmtKwh(t.bess_discharge_kwh - t.bess_charge_kwh) : null} loading={r.isLoading} dataClass="measured" caption={t ? `+${fmtKwh(t.bess_discharge_kwh)} / −${fmtKwh(t.bess_charge_kwh)}` : undefined} />
        <StatCard label="Demand served" value={t ? fmtKwh(t.demand_served_kwh) : null} loading={r.isLoading} dataClass="calculated" />
        <StatCard label="Renewable share" value={t ? fmtPct(t.renewable_share_pct, 1) : null} loading={r.isLoading} dataClass="calculated" />
        <StatCard label="Blended cost of supply" value={m ? (m.cost.blended_rs_per_kwh == null ? null : `Rs ${m.cost.blended_rs_per_kwh.toFixed(2)}`) : null} unit="/kWh" loading={r.isLoading} dataClass="calculated" caption="assumed tariffs" />
      </Box>
      <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', lg: '1fr 2fr' }, gap: 2 }}>
        <Paper variant="outlined" sx={{ p: 2 }}><Typography variant="subtitle2" gutterBottom>Source mix</Typography>{pie && t && t.gross_supply_kwh > 0 ? <EChart option={pie} height={290} ariaLabel="Source mix" /> : null}
          {m && <Table size="small"><TableHead><TableRow><TableCell>Source</TableCell><TableCell align="right">Energy</TableCell><TableCell align="right">Share</TableCell><TableCell align="right">Rs/kWh*</TableCell></TableRow></TableHead><TableBody>
            {m.mix.map((x) => <TableRow key={x.source}><TableCell>{x.label}</TableCell><TableCell align="right">{fmtKwh(x.kwh)}</TableCell><TableCell align="right">{fmtPct(x.share_pct, 1)}</TableCell><TableCell align="right">{x.rs_per_kwh_assumed.toFixed(2)}</TableCell></TableRow>)}
          </TableBody></Table>}
          {m && <Caption>*{m.cost.note}. Total {fmtRs(m.cost.total_rs)} for the window. Edit tariffs in Admin → Config (analytics).</Caption>}</Paper>
        <Paper variant="outlined" sx={{ p: 2 }}><Typography variant="subtitle2" gutterBottom>Energy by source ({m?.timeline.bucket ?? '…'})</Typography>{tl ? <EChart option={tl} height={340} ariaLabel="Energy by source over time" /> : null}</Paper>
      </Box>
      <Paper variant="outlined" sx={{ p: 2 }}><Typography variant="subtitle2" gutterBottom>Average hourly profile by source (IST)</Typography>{prof ? <EChart option={prof} height={260} ariaLabel="Hourly profile by source" /> : null}</Paper>
    </Box>
  );
}

function PeriodsTab() {
  const [scope, setScope] = useState('network');
  const r = useApiQuery<PeriodTable>('/analytics/energy/periods', { scope });
  if (r.isError) return <ErrorState error={r.error} onRetry={() => r.refetch()} />;
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
      <Stack direction="row" spacing={1.5} sx={{ alignItems: 'center' }}><ScopeSelect value={scope} onChange={setScope} /><DataClassBadge dataClass="calculated" /></Stack>
      <Alert severity="info" variant="outlined">{r.data?.note ?? 'Month-to-date and year-to-date cover only the history stored in the platform; the coverage column shows how much of each period is real data.'}</Alert>
      <Paper variant="outlined" sx={{ overflowX: 'auto' }}>
        <Table size="small" aria-label="Consumption by period"><TableHead><TableRow><TableCell>Period</TableCell><TableCell align="right">Covered</TableCell><TableCell align="right">Grid import</TableCell><TableCell align="right">Solar</TableCell><TableCell align="right">Battery net</TableCell><TableCell align="right">Demand served</TableCell><TableCell align="right">Blended Rs/kWh*</TableCell></TableRow></TableHead>
          <TableBody>{(r.data?.periods ?? []).map((p) => (
            <TableRow key={p.period}><TableCell>{p.label}</TableCell>
              {p.error ? <TableCell colSpan={6}><Typography variant="body2" color="text.secondary">{p.error}</Typography></TableCell> : (<>
                <TableCell align="right"><Chip size="small" color={(p.window?.coverage_pct ?? 0) >= 99 ? 'success' : 'warning'} variant="outlined" label={`${p.window?.hours} h · ${p.window?.coverage_pct}%`} /></TableCell>
                <TableCell align="right">{fmtKwh(p.totals?.grid_kwh)}</TableCell><TableCell align="right">{fmtKwh(p.totals?.solar_kwh)}</TableCell>
                <TableCell align="right">{fmtKwh((p.totals?.bess_discharge_kwh ?? 0) - (p.totals?.bess_charge_kwh ?? 0))}</TableCell><TableCell align="right">{fmtKwh(p.totals?.demand_served_kwh)}</TableCell>
                <TableCell align="right">{p.cost?.blended_rs_per_kwh == null ? '—' : p.cost.blended_rs_per_kwh.toFixed(2)}</TableCell></>)}
            </TableRow>))}</TableBody></Table>
      </Paper>
      <Caption>*assumed tariffs (configurable). A period shorter than requested is reported with its real coverage — never extrapolated.</Caption>
    </Box>
  );
}

function DerTab() {
  const range = useAnalyticsRange();
  const [scope, setScope] = useState('network');
  const r = useApiQuery<DerPerf>('/analytics/energy/der', { ...range, scope });
  if (r.isError) return <ErrorState error={r.error} onRetry={() => r.refetch()} />;
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
      <Stack direction="row" spacing={1.5} sx={{ alignItems: 'center' }}><ScopeSelect value={scope} onChange={setScope} /><DataClassBadge dataClass="measured" /></Stack>
      <WindowBanner window={r.data?.window} warnings={r.data?.warnings} />
      <Paper variant="outlined" sx={{ overflowX: 'auto' }}>
        <Table size="small" aria-label="DER performance"><TableHead><TableRow><TableCell>Asset</TableCell><TableCell>Type</TableCell><TableCell align="right">Capacity kW</TableCell><TableCell align="right">Energy</TableCell><TableCell align="right">Peak kW</TableCell><TableCell align="right">Capacity factor</TableCell><TableCell align="right">Avg irradiance W/m²</TableCell><TableCell align="right">Self-consumed ≥</TableCell></TableRow></TableHead>
          <TableBody>{(r.data?.items ?? []).map((d) => (
            <TableRow key={d.asset_id} hover><TableCell><AssetLink asset={{ asset_id: d.asset_id, asset_type: d.type, name: d.name }} /></TableCell><TableCell>{d.type}</TableCell><TableCell align="right">{fmtNum(d.capacity_kw, 0)}</TableCell>
              <TableCell align="right">{fmtKwh(d.energy_kwh)}</TableCell><TableCell align="right">{fmtNum(d.peak_kw, 0)}</TableCell><TableCell align="right">{fmtPct(d.capacity_factor_pct, 1)}</TableCell>
              <TableCell align="right">{fmtNum(d.avg_irradiance_wm2, 0)}</TableCell><TableCell align="right">{fmtKwh(d.self_consumption_lower_bound_kwh)}</TableCell></TableRow>))}</TableBody></Table>
      </Paper>
      <Typography variant="subtitle2">Reverse flow on host feeders</Typography>
      <Paper variant="outlined" sx={{ overflowX: 'auto' }}>
        <Table size="small"><TableHead><TableRow><TableCell>Feeder</TableCell><TableCell align="right">Reverse hours</TableCell><TableCell align="right">Reverse energy</TableCell><TableCell align="right">Minimum P kW</TableCell><TableCell align="right">Hours observed</TableCell></TableRow></TableHead>
          <TableBody>{(r.data?.reverse_flow ?? []).map((f) => <TableRow key={f.feeder_id}><TableCell><AssetLink asset={{ asset_id: f.feeder_id, asset_type: 'feeder', name: f.name }} /></TableCell><TableCell align="right">{f.reverse_hours}</TableCell><TableCell align="right">{fmtKwh(f.reverse_energy_kwh)}</TableCell><TableCell align="right">{fmtNum(f.min_p_kw, 0)}</TableCell><TableCell align="right">{f.hours_observed}</TableCell></TableRow>)}
            {(r.data?.reverse_flow.length ?? 0) === 0 && <TableRow><TableCell colSpan={5}><Typography variant="body2" color="text.secondary">No DER-hosting feeders in this scope.</Typography></TableCell></TableRow>}</TableBody></Table>
      </Paper>
    </Box>
  );
}

function BillingTab() {
  const r = useApiQuery<Categories>('/analytics/energy/categories', {});
  const opt = useMemo(() => (r.data?.by_category ? {
    grid: { left: 70, right: 16, top: 34, bottom: 30 }, tooltip: { trigger: 'axis' as const }, legend: { top: 0 }, xAxis: { type: 'category' as const, data: r.data.by_category.map((c) => c.category) }, yAxis: { type: 'value' as const, name: 'kWh' },
    series: [{ name: 'Metered (AMI)', type: 'bar' as const, data: r.data.by_category.map((c) => c.metered_kwh), itemStyle: { color: '#3b9dff' } }, { name: 'Billed', type: 'bar' as const, data: r.data.by_category.map((c) => c.billed_kwh), itemStyle: { color: '#2e9e5b' } }],
  } : null), [r.data]);
  if (r.isError) return <ErrorState error={r.error} onRetry={() => r.refetch()} />;
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
      <Stack direction="row" spacing={1.5} sx={{ alignItems: 'center' }}><Chip label={`Billing month ${r.data?.month ?? '—'}`} variant="outlined" /><DataClassBadge dataClass="measured" /></Stack>
      {(r.data?.warnings ?? []).map((w) => <Caption key={w}>{w}</Caption>)}
      <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', lg: '1fr 1fr' }, gap: 2 }}>
        <Paper variant="outlined" sx={{ p: 2 }}>{opt ? <EChart option={opt} height={300} ariaLabel="Metered versus billed energy by category" /> : null}</Paper>
        <Paper variant="outlined" sx={{ p: 2, overflowX: 'auto' }}>
          <Table size="small"><TableHead><TableRow><TableCell>Category</TableCell><TableCell align="right">Consumers</TableCell><TableCell align="right">Metered</TableCell><TableCell align="right">Billed</TableCell><TableCell align="right">Billing efficiency</TableCell></TableRow></TableHead>
            <TableBody>{(r.data?.by_category ?? []).map((c) => <TableRow key={c.category}><TableCell>{c.category}</TableCell><TableCell align="right">{c.consumers}</TableCell><TableCell align="right">{fmtKwh(c.metered_kwh)}</TableCell><TableCell align="right">{fmtKwh(c.billed_kwh)}</TableCell><TableCell align="right">{fmtPct(c.billing_efficiency_pct, 1)}</TableCell></TableRow>)}</TableBody></Table>
        </Paper>
      </Box>
    </Box>
  );
}

function LfTab() {
  const [scope, setScope] = useState<'network' | 'substation' | 'feeder'>('network');
  const [id, setId] = useState('');
  const [go, setGo] = useState(0);
  const r = useApiQuery<LfSources>('/analytics/energy/loadflow-sources', { scope, ...(id ? { scope_id: id } : {}), _: go }, { enabled: go > 0 });
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
      <Alert severity="info" variant="outlined">This view is <b>calculated</b> by the AC load flow from the latest measured P/Q (source tracing: which generator — grid, solar, battery — supplies each load). It is separate from the register-based measured mix.</Alert>
      <Stack direction="row" spacing={1.5} sx={{ alignItems: 'center', flexWrap: 'wrap', rowGap: 1 }}>
        {(['network', 'substation', 'feeder'] as const).map((s) => <Chip key={s} label={s} color={scope === s ? 'primary' : 'default'} onClick={() => setScope(s)} />)}
        {scope !== 'network' && <TextField size="small" label={scope === 'feeder' ? 'Feeder id' : 'Substation id'} placeholder={scope === 'feeder' ? 'FDR-SS01-01' : 'SS01'} value={id} onChange={(e) => setId(e.target.value)} />}
        <Button variant="contained" size="small" disabled={r.isFetching || (scope !== 'network' && !id)} onClick={() => setGo((g) => g + 1)}>{r.isFetching ? 'Running…' : 'Run load flow'}</Button><DataClassBadge dataClass="calculated" />
      </Stack>
      {r.isError && <ErrorState error={r.error} />}
      {r.data && !r.data.available && <Alert severity="warning">{r.data.reason ?? 'Load flow unavailable.'}</Alert>}
      {r.data?.available && (
        <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', lg: '1fr 1fr' }, gap: 2 }}>
          <Paper variant="outlined" sx={{ p: 2 }}><Typography variant="subtitle2" gutterBottom>Source contribution</Typography>
            <Table size="small"><TableHead><TableRow><TableCell>Source</TableCell><TableCell>Kind</TableCell><TableCell align="right">P MW</TableCell><TableCell align="right">Share</TableCell></TableRow></TableHead>
              <TableBody>{(r.data.source_contribution ?? []).map((s) => <TableRow key={s.source}><TableCell>{s.source}</TableCell><TableCell>{s.kind}</TableCell><TableCell align="right">{fmtNum(s.p_mw, 3)}</TableCell><TableCell align="right">{fmtPct(s.share_pct, 1)}</TableCell></TableRow>)}</TableBody></Table></Paper>
          <Paper variant="outlined" sx={{ p: 2 }}><Typography variant="subtitle2" gutterBottom>Loads most supplied by embedded sources</Typography>
            <Table size="small"><TableHead><TableRow><TableCell>Load</TableCell><TableCell align="right">P MW</TableCell><TableCell align="right">Non-grid share</TableCell></TableRow></TableHead>
              <TableBody>{(r.data.loads_most_supplied_by_embedded_sources ?? []).map((l) => <TableRow key={l.asset_id}><TableCell>{l.asset_id}</TableCell><TableCell align="right">{fmtNum(l.p_mw, 3)}</TableCell><TableCell align="right">{fmtPct(l.non_grid_share_pct, 1)}</TableCell></TableRow>)}</TableBody></Table></Paper>
        </Box>
      )}
      {r.data?.note && <Caption>{r.data.note}</Caption>}
    </Box>
  );
}

const TABS = ['Source mix', 'Periods (MTD / YTD)', 'DER & reverse flow', 'Billing view', 'Load-flow sources'] as const;

export default function EnergyPage() {
  const [tab, setTab] = useState(0);
  useBreadcrumbLabel('Source-wise energy');
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
      <Box sx={{ display: 'flex', alignItems: 'center', gap: 1.5, flexWrap: 'wrap' }}><Typography variant="h5" sx={{ flex: 1, minWidth: 260 }}>Source-wise energy analytics</Typography></Box>
      <Typography variant="body2" color="text.secondary">Grid import, solar and battery energy from cumulative registers over whole-hour windows; cost uses configurable assumed tariffs.</Typography>
      <Tabs value={tab} onChange={(_, v) => setTab(v)} variant="scrollable" scrollButtons="auto" aria-label="Energy analytics sections">{TABS.map((t) => <Tab key={t} label={t} />)}</Tabs>
      {tab === 0 && <MixTab />}{tab === 1 && <PeriodsTab />}{tab === 2 && <DerTab />}{tab === 3 && <BillingTab />}{tab === 4 && <LfTab />}
    </Box>
  );
}
