import { useEffect, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { Box, Chip, Divider, List, ListItem, ListItemText, Typography } from '@mui/material'
import { useQuery } from '@tanstack/react-query'
import { get } from '../api/client'
import { useSimStatus } from '../api/hooks'
import { EChart } from '../components/EChart'
import { SimControls } from '../components/SimControls'
import { EmptyState, ErrorBox, KeyValueGrid, LevelChip, PageHeader, Section, SeverityChip, StateChip, StatCard } from '../components/common'
import { fmtAgo, fmtClock, fmtInt, fmtPower, fmtTime, asItems } from '../lib/format'
import { STATUS_COLORS } from '../lib/colors'
import { liveStats, sumLatest, useLive } from '../live/liveStore'

interface Pt {
  t: number
  demand: number
  gen: number
}

export default function Dashboard() {
  const nav = useNavigate()
  const { data: st, error, refetch } = useSimStatus(2000)
  const tick = useLive((s) => s.tick)
  const connected = useLive((s) => s.connected)
  const [series, setSeries] = useState<Pt[]>([])
  const stRef = useRef(st)
  stRef.current = st

  // sample the live (WebSocket) aggregates every 2 s; fall back to /sim/status totals if no frames yet
  useEffect(() => {
    const id = setInterval(() => {
      const wsDemand = sumLatest('substation', 'p_kw')
      const solar = sumLatest('solar_pv', 'p_kw') ?? 0
      const bess = sumLatest('bess', 'p_kw', (e) => (e.values?.p_kw ?? 0) > 0) ?? 0
      const totals = stRef.current?.totals
      const demand = wsDemand ?? (typeof totals?.demand_kw === 'number' ? totals.demand_kw : null)
      const gen = wsDemand !== null ? solar + bess : typeof totals?.generation_kw === 'number' ? totals.generation_kw : null
      if (demand === null || gen === null || stRef.current?.state === 'stopped') return
      setSeries((s) => [...s.slice(-149), { t: Date.now(), demand: demand / 1000, gen: gen / 1000 }])
    }, 2000)
    return () => clearInterval(id)
  }, [])

  const events = useQuery({ queryKey: ['events-recent'], queryFn: async () => asItems(await get('/events', { limit: 8 })), refetchInterval: 5000 })
  const alarms = useQuery({ queryKey: ['alarms-active'], queryFn: async () => asItems(await get('/alarms', { state: 'active', limit: 8 })), refetchInterval: 5000 })

  if (error && !st) return <ErrorBox error={error} onRetry={() => refetch()} />

  const c = st?.counts ?? {}
  const t = st?.totals ?? {}
  const gens = (c.solar ?? 0) + (c.bess ?? 0)
  const stats = liveStats()
  void tick

  const option = {
    legend: { data: ['Demand (MW)', 'Generation (MW)'] },
    xAxis: { type: 'time' },
    yAxis: { type: 'value', name: 'MW', scale: false },
    dataZoom: [],
    series: [
      { name: 'Demand (MW)', type: 'line', showSymbol: false, smooth: true, areaStyle: { opacity: 0.12 }, lineStyle: { width: 2 }, itemStyle: { color: '#4aa3ee' }, data: series.map((p) => [p.t, +p.demand.toFixed(3)]) },
      { name: 'Generation (MW)', type: 'line', showSymbol: false, smooth: true, areaStyle: { opacity: 0.12 }, lineStyle: { width: 2 }, itemStyle: { color: '#f5b83d' }, data: series.map((p) => [p.t, +p.gen.toFixed(3)]) },
    ],
  }

  const alarmsActive = t.active_alarms ?? 0
  const outages = t.active_outages ?? 0

  return (
    <>
      <PageHeader
        title="Simulator Dashboard"
        subtitle="State of the simulated DISCOM network and its connection to the Grid Intelligence Platform."
        actions={<SimControls />}
      />

      <Box className="grid gap-3 grid-cols-2 md:grid-cols-3 xl:grid-cols-6" sx={{ mb: 2 }}>
        <StatCard label="Substations" value={fmtInt(c.substations)} onClick={() => nav('/network')} />
        <StatCard label="Feeders" value={fmtInt(c.feeders)} onClick={() => nav('/network')} />
        <StatCard label="Transformers" value={fmtInt((c.power_transformers ?? 0) + (c.distribution_transformers ?? 0))} sub={`${fmtInt(c.power_transformers)} power · ${fmtInt(c.distribution_transformers)} distribution`} onClick={() => nav('/telemetry')} />
        <StatCard label="Smart meters" value={fmtInt(c.meters)} sub={`${fmtInt(c.consumers)} consumers`} onClick={() => nav('/telemetry')} />
        <StatCard label="Generation sources" value={fmtInt(gens)} sub={`${fmtInt(c.solar)} solar · ${fmtInt(c.bess)} BESS`} onClick={() => nav('/telemetry')} />
        <StatCard label="Switches" value={fmtInt(c.switches)} onClick={() => nav('/switching')} />
      </Box>

      <Box className="grid gap-3 grid-cols-2 md:grid-cols-3 xl:grid-cols-6" sx={{ mb: 2 }}>
        <StatCard label="Total demand" value={fmtPower(t.demand_kw)} sub={t.demand_kvar != null ? fmtPower(t.demand_kvar, 'kVAr') : undefined} color="#4aa3ee" />
        <StatCard label="Total generation" value={fmtPower(t.generation_kw)} color="#f5b83d" />
        <StatCard label="Active alarms" value={fmtInt(alarmsActive)} color={alarmsActive ? STATUS_COLORS.high : STATUS_COLORS.normal} onClick={() => nav('/events')} />
        <StatCard label="Active outages" value={fmtInt(outages)} color={outages ? STATUS_COLORS.critical : STATUS_COLORS.normal} onClick={() => nav('/events')} />
        <StatCard label="Active scenarios" value={fmtInt(t.active_scenarios)} color={t.active_scenarios ? STATUS_COLORS.warning : undefined} onClick={() => nav('/scenarios')} />
        <StatCard label="Simulator" value={<StateChip state={st?.state} />} sub={`${st?.speed ?? 1}× · tick ${st?.tick_s ?? '—'} s`} />
      </Box>

      <Box className="grid gap-3 xl:grid-cols-3" sx={{ mb: 2 }}>
        <Box className="xl:col-span-2">
          <Section
            title="Live demand vs generation"
            actions={<Chip size="small" variant="outlined" label={connected ? `WebSocket · ${fmtInt(stats.assets)} assets` : 'WebSocket offline — using status totals'} />}
          >
            {series.length < 2 ? (
              <EmptyState>{st?.state === 'running' ? 'Collecting live samples…' : 'Simulator is not running — start it to see live data.'}</EmptyState>
            ) : (
              <EChart option={option} height={280} />
            )}
          </Section>
        </Box>
        <Box className="flex flex-col gap-3">
          <Section title="Connected main application">
            <Box className="flex items-center gap-2" sx={{ mb: 1 }}>
              <LevelChip level={st?.main_app?.connected ? 'normal' : 'nocomm'} label={st?.main_app?.connected ? 'Connected' : 'Not connected'} />
              <Typography variant="caption" color="text.secondary">
                seen within the last 60 s
              </Typography>
            </Box>
            <KeyValueGrid
              cols={1}
              data={{
                'last API call': fmtAgo(st?.main_app?.last_api_call_at),
                'last ingest seen': fmtAgo(st?.main_app?.last_ingest_seen_at),
                'WebSocket clients': st?.ws_clients ?? 0,
              }}
            />
          </Section>
          <Section title="MQTT publishing">
            <Box className="flex items-center gap-2" sx={{ mb: 1 }}>
              <LevelChip level={st?.mqtt?.connected ? 'normal' : 'critical'} label={st?.mqtt?.connected ? 'Broker connected' : 'Broker disconnected'} />
              <Typography variant="caption" color="text.secondary">
                {st?.mqtt?.host}
                {st?.mqtt?.port ? `:${st.mqtt.port}` : ''}
              </Typography>
            </Box>
            <KeyValueGrid
              cols={1}
              data={{
                'messages published': fmtInt(st?.mqtt?.published_total),
                'dropped': fmtInt(st?.mqtt?.dropped_total ?? 0),
                'last publish': fmtAgo(st?.mqtt?.last_publish_at),
                'sim time': fmtTime(st?.sim_time),
                ...(st?.mqtt?.last_error ? { 'last error': st.mqtt.last_error } : {}),
              }}
            />
          </Section>
        </Box>
      </Box>

      <Box className="grid gap-3 md:grid-cols-2">
        <Section title="Active alarms" pad={false} actions={<Chip size="small" clickable label="View all" onClick={() => nav('/events')} />}>
          {alarms.data?.length ? (
            <List dense disablePadding>
              {alarms.data.map((a: any, i: number) => (
                <Box key={a.alarm_id ?? i}>
                  {i > 0 && <Divider component="li" />}
                  <ListItem secondaryAction={<SeverityChip severity={a.severity} />}>
                    <ListItemText
                      primary={`${a.asset_id} — ${String(a.type ?? '').replace(/_/g, ' ')}`}
                      secondary={`${a.message ?? ''} · ${fmtClock(a.raised_at)}`}
                      primaryTypographyProps={{ fontSize: 14 }}
                      secondaryTypographyProps={{ fontSize: 12 }}
                    />
                  </ListItem>
                </Box>
              ))}
            </List>
          ) : (
            <EmptyState>No active alarms</EmptyState>
          )}
        </Section>
        <Section title="Recent events" pad={false} actions={<Chip size="small" clickable label="View all" onClick={() => nav('/events')} />}>
          {events.data?.length ? (
            <List dense disablePadding>
              {events.data.map((e: any, i: number) => (
                <Box key={e.event_id ?? i}>
                  {i > 0 && <Divider component="li" />}
                  <ListItem secondaryAction={<SeverityChip severity={e.severity} />}>
                    <ListItemText
                      primary={e.title ?? e.type}
                      secondary={`${e.asset_id ?? ''} · ${fmtClock(e.ts)}`}
                      primaryTypographyProps={{ fontSize: 14 }}
                      secondaryTypographyProps={{ fontSize: 12 }}
                    />
                  </ListItem>
                </Box>
              ))}
            </List>
          ) : (
            <EmptyState>No events yet</EmptyState>
          )}
        </Section>
      </Box>
    </>
  )
}
