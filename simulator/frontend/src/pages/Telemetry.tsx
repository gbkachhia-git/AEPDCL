import { useEffect, useMemo, useState } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import {
  Box,
  Chip,
  FormControl,
  InputLabel,
  MenuItem,
  Select,
  Tab,
  Table,
  TableBody,
  TableCell,
  TableContainer,
  TableHead,
  TablePagination,
  TableRow,
  Tabs,
  TextField,
  Typography,
} from '@mui/material'
import { useQuery } from '@tanstack/react-query'
import { get, type Rec } from '../api/client'
import { useSimStatus } from '../api/hooks'
import { AssetPicker } from '../components/AssetPicker'
import { EChart, gaugeOption } from '../components/EChart'
import { EmptyState, ErrorBox, KeyValueGrid, LevelChip, Loading, PageHeader, Section, StatCard } from '../components/common'
import { STATUS_COLORS, frequencyLevel, loadingLevel, pfLevel, tempLevel, voltageLevel, colorForLevel, type Level } from '../lib/colors'
import { asItems, fmtClock, fmtEnergy, fmtNum, fmtPower, fmtTime } from '../lib/format'
import { getLatest, getLatestByType, getSeries, watchAsset, useLive, type Envelope } from '../live/liveStore'

const TYPES = [
  { key: 'substation', label: 'Substations' },
  { key: 'power_transformer', label: 'Power transformers' },
  { key: 'feeder', label: 'Feeders' },
  { key: 'distribution_transformer', label: 'Distribution transformers' },
  { key: 'smart_meter', label: 'Smart meters' },
  { key: 'solar_pv', label: 'Solar PV' },
  { key: 'bess', label: 'BESS' },
]

interface Col {
  key: string
  label: string
  render: (v: Rec) => { text: string; level?: Level }
}

const num = (digits: number, unit = '') => (k: string) => (v: Rec) => ({ text: fmtNum(v[k], digits, unit) })
const C = {
  v_pu: { key: 'v_pu', label: 'Voltage (pu)', render: (v: Rec) => ({ text: fmtNum(v.v_pu, 3), level: voltageLevel(v.v_pu) }) },
  v_r: { key: 'v_r', label: 'V (R) V', render: (v: Rec) => ({ text: fmtNum(v.v_r, 1) }) },
  p_kw: { key: 'p_kw', label: 'P', render: (v: Rec) => ({ text: fmtPower(v.p_kw) }) },
  q_kvar: { key: 'q_kvar', label: 'Q', render: (v: Rec) => ({ text: fmtPower(v.q_kvar, 'kVAr') }) },
  s_kva: { key: 's_kva', label: 'S', render: (v: Rec) => ({ text: fmtPower(v.s_kva, 'kVA') }) },
  pf: { key: 'pf', label: 'PF', render: (v: Rec) => ({ text: fmtNum(v.pf, 3), level: pfLevel(v.pf) }) },
  loading: { key: 'loading_pct', label: 'Loading', render: (v: Rec) => ({ text: fmtNum(v.loading_pct, 1, '%'), level: loadingLevel(v.loading_pct) }) },
  freq: { key: 'freq_hz', label: 'Freq', render: (v: Rec) => ({ text: fmtNum(v.freq_hz, 3, 'Hz'), level: frequencyLevel(v.freq_hz) }) },
  temp: { key: 'temp_c', label: 'Temp', render: (v: Rec) => ({ text: fmtNum(v.temp_c, 1, '°C'), level: tempLevel(v.temp_c) }) },
  i_avg: { key: 'i_avg_a', label: 'I avg', render: num(1, 'A')('i_avg_a') },
  tap: { key: 'tap_pos', label: 'Tap', render: num(0)('tap_pos') },
  unb: { key: 'i_unbalance_pct', label: 'I unbal.', render: num(1, '%')('i_unbalance_pct') },
  kwh: { key: 'energy_kwh', label: 'Energy', render: (v: Rec) => ({ text: fmtEnergy(v.energy_kwh) }) },
  supply: { key: 'supply_ok', label: 'Supply', render: (v: Rec) => (v.supply_ok === false ? { text: 'NO SUPPLY', level: 'critical' as Level } : v.supply_ok === true ? { text: 'OK', level: 'normal' as Level } : { text: '—' }) },
  irr: { key: 'irradiance_wm2', label: 'Irradiance', render: num(0, 'W/m²')('irradiance_wm2') },
  modt: { key: 'module_temp_c', label: 'Module temp', render: num(1, '°C')('module_temp_c') },
  avail: { key: 'availability_pct', label: 'Availability', render: num(0, '%')('availability_pct') },
  soc: { key: 'soc_pct', label: 'SoC', render: num(1, '%')('soc_pct') },
  mode: { key: 'mode', label: 'Mode', render: (v: Rec) => ({ text: String(v.mode ?? '—') }) },
}
const COLS: Record<string, Col[]> = {
  substation: [C.v_pu, C.p_kw, C.q_kvar, C.pf, C.loading, C.freq],
  power_transformer: [C.v_pu, C.p_kw, C.s_kva, C.loading, C.temp, C.tap],
  feeder: [C.v_pu, C.i_avg, C.p_kw, C.q_kvar, C.pf, C.loading],
  distribution_transformer: [C.v_pu, C.p_kw, C.pf, C.loading, C.temp, C.unb],
  smart_meter: [C.v_r, C.p_kw, C.pf, C.kwh, C.supply],
  solar_pv: [C.p_kw, C.irr, C.modt, C.avail, C.kwh],
  bess: [C.p_kw, C.soc, C.mode, C.kwh],
}

const HIST_FIELDS: Record<string, string[]> = {
  substation: ['p_kw', 'q_kvar', 'v_pu', 'loading_pct', 'freq_hz'],
  power_transformer: ['p_kw', 'loading_pct', 'temp_c', 'v_pu'],
  feeder: ['p_kw', 'q_kvar', 'i_avg_a', 'v_pu', 'loading_pct', 'pf'],
  distribution_transformer: ['p_kw', 'loading_pct', 'temp_c', 'v_pu', 'pf'],
  smart_meter: ['p_kw', 'v_r', 'pf'],
  solar_pv: ['p_kw', 'irradiance_wm2', 'module_temp_c'],
  bess: ['p_kw', 'soc_pct'],
}

const RANGES = [
  { key: '1h', label: 'Last 1 h', ms: 3600e3, res: '5m' },
  { key: '6h', label: 'Last 6 h', ms: 6 * 3600e3, res: '5m' },
  { key: '24h', label: 'Last 24 h', ms: 24 * 3600e3, res: '15m' },
  { key: '7d', label: 'Last 7 d', ms: 7 * 24 * 3600e3, res: '1h' },
]

const pv = (p: Rec, k: string): number | null => {
  const x = p?.values?.[k] ?? p?.[k]
  return typeof x === 'number' && Number.isFinite(x) ? x : null
}

/* ------------------------------ latest table ------------------------------ */

function LatestTable({ type, selected, onPick }: { type: string; selected?: string; onPick: (id: string) => void }) {
  const tick = useLive((s) => s.tick)
  const [page, setPage] = useState(0)
  const [rows, setRows] = useState(25)
  const [filter, setFilter] = useState('')
  const q = useQuery({
    queryKey: ['latest', type],
    queryFn: async () => asItems<Envelope>(await get('/telemetry/latest', { asset_type: type, limit: 1000 })),
    refetchInterval: 5000,
  })
  useEffect(() => setPage(0), [type, filter])

  const merged = useMemo(() => {
    const m = new Map<string, Envelope>()
    for (const e of q.data ?? []) m.set(e.asset_id, e)
    for (const e of getLatestByType(type)) {
      const prev = m.get(e.asset_id)
      if (!prev || new Date(e.ts) >= new Date(prev.ts)) m.set(e.asset_id, e)
    }
    return [...m.values()].sort((a, b) => a.asset_id.localeCompare(b.asset_id))
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [q.data, type, tick])

  const filtered = filter ? merged.filter((e) => e.asset_id.toLowerCase().includes(filter.toLowerCase())) : merged
  const cols = COLS[type] ?? []
  const view = filtered.slice(page * rows, page * rows + rows)

  return (
    <Section
      title={`Latest ${TYPES.find((t) => t.key === type)?.label ?? type} (${filtered.length})`}
      pad={false}
      actions={<TextField size="small" placeholder="Filter by ID" value={filter} onChange={(e) => setFilter(e.target.value)} sx={{ width: 180 }} />}
    >
      {q.error ? (
        <Box sx={{ p: 2 }}>
          <ErrorBox error={q.error} onRetry={() => q.refetch()} />
        </Box>
      ) : q.isLoading ? (
        <Loading />
      ) : !filtered.length ? (
        <EmptyState>No telemetry for this asset type yet. Start the simulator.</EmptyState>
      ) : (
        <>
          <TableContainer>
            <Table size="small">
              <TableHead>
                <TableRow>
                  <TableCell>Asset</TableCell>
                  <TableCell>Sim time</TableCell>
                  {cols.map((c) => (
                    <TableCell key={c.key} align="right">
                      {c.label}
                    </TableCell>
                  ))}
                  <TableCell>Quality</TableCell>
                </TableRow>
              </TableHead>
              <TableBody>
                {view.map((e) => (
                  <TableRow key={e.asset_id} hover selected={e.asset_id === selected} onClick={() => onPick(e.asset_id)} sx={{ cursor: 'pointer' }}>
                    <TableCell sx={{ fontWeight: 600 }}>{e.asset_id}</TableCell>
                    <TableCell>{fmtClock(e.ts)}</TableCell>
                    {cols.map((c) => {
                      const r = c.render(e.values ?? {})
                      return (
                        <TableCell key={c.key} align="right" sx={{ fontVariantNumeric: 'tabular-nums', color: r.level && r.level !== 'normal' ? colorForLevel(r.level) : undefined, fontWeight: r.level && r.level !== 'normal' ? 600 : undefined }}>
                          {r.text}
                        </TableCell>
                      )
                    })}
                    <TableCell>{e.quality && e.quality !== 'good' ? <Chip size="small" color="warning" label={e.quality} /> : <Typography variant="caption" color="text.secondary">good</Typography>}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </TableContainer>
          <TablePagination
            component="div"
            count={filtered.length}
            page={page}
            onPageChange={(_, p) => setPage(p)}
            rowsPerPage={rows}
            onRowsPerPageChange={(e) => {
              setRows(Number(e.target.value))
              setPage(0)
            }}
            rowsPerPageOptions={[10, 25, 50, 100]}
          />
        </>
      )}
    </Section>
  )
}

/* ------------------------------ asset detail ------------------------------ */

const loadingBands: Array<[number, string]> = [
  [80 / 150, STATUS_COLORS.normal],
  [90 / 150, STATUS_COLORS.warning],
  [100 / 150, STATUS_COLORS.high],
  [1, STATUS_COLORS.critical],
]
const voltBands: Array<[number, string]> = [
  [0.25, STATUS_COLORS.critical],
  [0.375, STATUS_COLORS.warning],
  [0.625, STATUS_COLORS.normal],
  [0.75, STATUS_COLORS.warning],
  [1, STATUS_COLORS.critical],
]
const pfBands: Array<[number, string]> = [
  [0.8, STATUS_COLORS.critical],
  [0.9, STATUS_COLORS.warning],
  [1, STATUS_COLORS.normal],
]
const tempBands: Array<[number, string]> = [
  [85 / 120, STATUS_COLORS.normal],
  [95 / 120, STATUS_COLORS.warning],
  [1, STATUS_COLORS.critical],
]

function Detail({ assetId }: { assetId: string }) {
  const tick = useLive((s) => s.tick)
  const { data: st } = useSimStatus()
  const [range, setRange] = useState('6h')
  const [field, setField] = useState('p_kw')

  const meta = useQuery({ queryKey: ['asset', assetId], queryFn: () => get(`/network/assets/${encodeURIComponent(assetId)}`) })
  const rest = useQuery({
    queryKey: ['latest-one', assetId],
    queryFn: async () => asItems<Envelope>(await get('/telemetry/latest', { asset_id: assetId }))[0],
    refetchInterval: 5000,
  })

  useEffect(() => {
    watchAsset(assetId)
    return () => watchAsset(null)
  }, [assetId])

  const type: string = meta.data?.asset_type ?? rest.data?.asset_type ?? getLatest(assetId)?.asset_type ?? ''
  const fields = HIST_FIELDS[type] ?? ['p_kw', 'q_kvar', 'v_pu', 'loading_pct']
  useEffect(() => {
    if (!fields.includes(field)) setField(fields[0])
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [type])

  const live = getLatest(assetId) ?? rest.data
  const v: Rec = live?.values ?? {}
  const series = getSeries(assetId)
  void tick

  const r = RANGES.find((x) => x.key === range)!
  const toIso = st?.sim_time ?? new Date().toISOString()
  const fromIso = new Date(new Date(toIso).getTime() - r.ms).toISOString()
  const hist = useQuery({
    queryKey: ['history', assetId, range, field, Math.floor(new Date(toIso).getTime() / 60000)],
    queryFn: () => get('/telemetry/history', { asset_id: assetId, from: fromIso, to: toIso, resolution: r.res, fields: field }),
    enabled: !!type,
  })
  const points: Rec[] = hist.data?.points ?? asItems(hist.data)

  const xs = series.map((p) => p.t)
  const line = (name: string, k: string, color?: string, yAxisIndex = 0) => ({
    name,
    type: 'line',
    showSymbol: false,
    yAxisIndex,
    lineStyle: { width: 1.8 },
    itemStyle: color ? { color } : undefined,
    data: series.map((p, i) => [xs[i], typeof p.v[k] === 'number' ? p.v[k] : null]),
  })
  const hasPhaseV = series.some((p) => typeof p.v.v_r === 'number')
  const hasPhaseI = series.some((p) => typeof p.v.i_r === 'number')

  const gauges: Array<{ name: string; opt: Rec }> = []
  if (typeof v.loading_pct === 'number') gauges.push({ name: 'Loading', opt: gaugeOption({ value: v.loading_pct, max: 150, unit: '%', name: 'Loading', bands: loadingBands }) })
  if (typeof v.v_pu === 'number') gauges.push({ name: 'Voltage', opt: gaugeOption({ value: v.v_pu, min: 0.8, max: 1.2, unit: 'pu', name: 'Voltage', bands: voltBands, decimals: 3 }) })
  if (typeof v.pf === 'number') gauges.push({ name: 'Power factor', opt: gaugeOption({ value: v.pf, max: 1, unit: '', name: 'Power factor', bands: pfBands, decimals: 3 }) })
  if (typeof v.temp_c === 'number') gauges.push({ name: 'Temperature', opt: gaugeOption({ value: v.temp_c, max: 120, unit: '°C', name: 'Temperature', bands: tempBands }) })
  if (typeof v.soc_pct === 'number') gauges.push({ name: 'State of charge', opt: gaugeOption({ value: v.soc_pct, max: 100, unit: '%', name: 'SoC', bands: [[0.2, STATUS_COLORS.critical], [0.4, STATUS_COLORS.warning], [1, STATUS_COLORS.normal]] }) })

  if (meta.error && !live) return <ErrorBox error={meta.error} />

  return (
    <Box className="flex flex-col gap-3">
      <Section
        title={`${assetId}${meta.data?.name && meta.data.name !== assetId ? ` — ${meta.data.name}` : ''}`}
        actions={
          <Box className="flex items-center gap-1">
            {type && <Chip size="small" variant="outlined" label={type.replace(/_/g, ' ')} />}
            {live?.quality && live.quality !== 'good' && <Chip size="small" color="warning" label={`quality: ${live.quality}`} />}
            <Typography variant="caption" color="text.secondary">
              updated {fmtTime(live?.ts)}
            </Typography>
          </Box>
        }
      >
        {!live ? (
          <EmptyState>No telemetry received yet for this asset (not publishing, or the simulator is stopped).</EmptyState>
        ) : (
          <Box className="grid gap-3 grid-cols-2 md:grid-cols-4 xl:grid-cols-6">
            <StatCard label="Active power" value={fmtPower(v.p_kw)} />
            <StatCard label="Reactive power" value={fmtPower(v.q_kvar, 'kVAr')} />
            <StatCard label="Apparent power" value={fmtPower(v.s_kva, 'kVA')} />
            <StatCard label="Current (avg)" value={fmtNum(v.i_avg_a ?? (typeof v.i_r === 'number' ? (v.i_r + v.i_y + v.i_b) / 3 : null), 1, 'A')} />
            <StatCard label="Voltage (line–line)" value={fmtNum(v.v_ll_kv ?? (typeof v.v_r === 'number' && typeof v.v_y === 'number' && typeof v.v_b === 'number' ? (((v.v_r + v.v_y + v.v_b) / 3) * Math.sqrt(3)) / 1000 : null), 3, 'kV')} sub={typeof v.v_r === 'number' ? `R ${fmtNum(v.v_r, 0)} · Y ${fmtNum(v.v_y, 0)} · B ${fmtNum(v.v_b, 0)} V (phase)` : undefined} />
            <StatCard label="Energy" value={fmtEnergy(v.energy_kwh)} />
          </Box>
        )}
      </Section>

      {meta.data && (
        <Section title="Asset details">
          <KeyValueGrid
            cols={4}
            data={Object.fromEntries(
              [...Object.entries(meta.data), ...Object.entries((meta.data.attrs as Rec) ?? {})]
                .filter(([k, x]) => !['upstream', 'downstream', 'attrs', 'geojson', 'children', 'synthetic'].includes(k) && x !== null && x !== undefined && typeof x !== 'object')
                .slice(0, 24),
            )}
          />
        </Section>
      )}

      {gauges.length > 0 && (
        <Box className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          {gauges.map((g) => (
            <Section key={g.name} pad={false}>
              <EChart option={g.opt} height={190} />
            </Section>
          ))}
        </Box>
      )}

      <Section title="Live trends (WebSocket)" actions={<Chip size="small" variant="outlined" label={`${series.length} samples`} />}>
        {series.length < 2 ? (
          <EmptyState>Collecting live samples… (the simulator publishes every few seconds)</EmptyState>
        ) : (
          <Box className="grid gap-2 lg:grid-cols-2">
            <EChart
              height={220}
              option={{
                legend: {},
                xAxis: { type: 'time' },
                yAxis: [{ type: 'value', name: 'kW / kVAr', scale: true }],
                series: [line('P (kW)', 'p_kw', '#4aa3ee'), line('Q (kVAr)', 'q_kvar', '#c78bff')],
              }}
            />
            <EChart
              height={220}
              option={{
                legend: {},
                xAxis: { type: 'time' },
                yAxis: [{ type: 'value', name: 'V', scale: true }],
                series: hasPhaseV
                  ? [line('V R', 'v_r', '#d64545'), line('V Y', 'v_y', '#e6c229'), line('V B', 'v_b', '#4aa3ee')]
                  : [line('V (pu)', 'v_pu', '#4aa3ee')],
              }}
            />
            <EChart
              height={220}
              option={{
                legend: {},
                xAxis: { type: 'time' },
                yAxis: [{ type: 'value', name: 'A', scale: true }],
                series: hasPhaseI ? [line('I R', 'i_r', '#d64545'), line('I Y', 'i_y', '#e6c229'), line('I B', 'i_b', '#4aa3ee')] : [line('I avg', 'i_avg_a', '#4aa3ee')],
              }}
            />
            <EChart
              height={220}
              option={{
                legend: {},
                xAxis: { type: 'time' },
                yAxis: [{ type: 'value', name: '% / °C', scale: true }],
                series: [line('Loading %', 'loading_pct', '#f08a24'), line('Temp °C', 'temp_c', '#d64545'), line('SoC %', 'soc_pct', '#2e9e5b')].filter((s) => s.data.some((d) => d[1] !== null)),
              }}
            />
          </Box>
        )}
      </Section>

      <Section
        title="History"
        actions={
          <Box className="flex items-center gap-2">
            <FormControl size="small" sx={{ minWidth: 130 }}>
              <InputLabel>Metric</InputLabel>
              <Select label="Metric" value={fields.includes(field) ? field : fields[0]} onChange={(e) => setField(e.target.value)}>
                {fields.map((f) => (
                  <MenuItem key={f} value={f}>
                    {f}
                  </MenuItem>
                ))}
              </Select>
            </FormControl>
            <FormControl size="small" sx={{ minWidth: 120 }}>
              <InputLabel>Range</InputLabel>
              <Select label="Range" value={range} onChange={(e) => setRange(e.target.value)}>
                {RANGES.map((x) => (
                  <MenuItem key={x.key} value={x.key}>
                    {x.label}
                  </MenuItem>
                ))}
              </Select>
            </FormControl>
          </Box>
        }
      >
        {hist.isLoading ? (
          <Loading />
        ) : hist.error ? (
          <ErrorBox error={hist.error} onRetry={() => hist.refetch()} />
        ) : points.length === 0 ? (
          <EmptyState>No history stored for this asset in the selected window. Generate history on the History page.</EmptyState>
        ) : (
          <EChart
            height={280}
            option={{
              xAxis: { type: 'time' },
              yAxis: { type: 'value', name: field, scale: true },
              dataZoom: [{ type: 'inside' }],
              series: [
                {
                  name: field,
                  type: 'line',
                  showSymbol: false,
                  sampling: 'lttb',
                  areaStyle: { opacity: 0.1 },
                  itemStyle: { color: '#4aa3ee' },
                  data: points.map((p) => [new Date(p.ts).getTime(), pv(p, field)]),
                },
              ],
            }}
          />
        )}
        <Typography variant="caption" color="text.secondary">
          {points.length} points · resolution {hist.data?.resolution ?? r.res} · window ends at simulator time {fmtTime(toIso, false)} · measured values from the simulator (simulator-generated)
        </Typography>
      </Section>
    </Box>
  )
}

/* ------------------------------ page ------------------------------ */

export default function Telemetry() {
  const { assetId } = useParams()
  const nav = useNavigate()
  const [type, setType] = useState('feeder')
  const sel = assetId ? decodeURIComponent(assetId) : undefined

  return (
    <>
      <PageHeader
        title="Telemetry"
        subtitle="Live RMS measurements published by the simulator (also on MQTT/WebSocket/REST). Pick any asset for gauges, live trends and history."
        actions={
          <Box sx={{ width: 320 }}>
            <AssetPicker label="Find asset" value={sel ?? null} onChange={(id) => nav(id ? `/telemetry/${encodeURIComponent(id)}` : '/telemetry')} />
          </Box>
        }
      />
      {sel && (
        <Box sx={{ mb: 3 }}>
          <Detail assetId={sel} />
        </Box>
      )}
      <Tabs value={type} onChange={(_, v) => setType(v)} variant="scrollable" scrollButtons="auto" sx={{ mb: 2, borderBottom: 1, borderColor: 'divider' }}>
        {TYPES.map((t) => (
          <Tab key={t.key} value={t.key} label={t.label} />
        ))}
      </Tabs>
      <LatestTable type={type} selected={sel} onPick={(id) => nav(`/telemetry/${encodeURIComponent(id)}`)} />
      <Box sx={{ mt: 1 }}>
        <LevelChip level="normal" label="normal" /> <LevelChip level="warning" label="warning" /> <LevelChip level="high" label="high" /> <LevelChip level="critical" label="critical" />{' '}
        <Typography variant="caption" color="text.secondary">
          colour classification uses the default thresholds (loading 80/90/100 %, voltage 0.95–1.05 pu).
        </Typography>
      </Box>
    </>
  )
}
