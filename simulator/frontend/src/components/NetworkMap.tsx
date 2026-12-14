import { useEffect, useMemo, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { CircleMarker, MapContainer, Polyline, Popup, TileLayer, Tooltip, useMap } from 'react-leaflet'
import type { LatLngBoundsExpression, LatLngTuple } from 'leaflet'
import { Alert, Box, Checkbox, FormControlLabel, Typography } from '@mui/material'
import { useTheme } from '@mui/material/styles'
import { useQuery } from '@tanstack/react-query'
import { get, type Rec } from '../api/client'
import { asItems } from '../lib/format'
import { STATUS_COLORS, colorForLevel, loadingLevel, switchStateColor } from '../lib/colors'
import { EmptyState, ErrorBox, Loading } from './common'

const TILE_URL = (import.meta.env.VITE_TILE_URL as string | undefined) || 'https://tile.openstreetmap.org/{z}/{x}/{y}.png'

type LayerKey = 'substation' | 'feeder' | 'distribution_transformer' | 'der' | 'switch' | 'smart_meter' | 'power_transformer'

const LAYERS: Array<{ key: LayerKey; label: string; color: string; default: boolean }> = [
  { key: 'substation', label: 'Substations', color: '#4aa3ee', default: true },
  { key: 'feeder', label: 'Feeder routes', color: STATUS_COLORS.normal, default: true },
  { key: 'distribution_transformer', label: 'Distribution transformers', color: STATUS_COLORS.normal, default: true },
  { key: 'der', label: 'Solar / BESS', color: '#f5b83d', default: true },
  { key: 'switch', label: 'Switches & breakers', color: STATUS_COLORS.normal, default: true },
  { key: 'power_transformer', label: 'Power transformers', color: '#7fb0d8', default: false },
  { key: 'smart_meter', label: 'Smart meters', color: STATUS_COLORS.nocomm, default: false },
]

const SWITCH_TYPES = new Set(['switch', 'circuit_breaker', 'isolator'])
const DER_TYPES = new Set(['solar_pv', 'bess', 'wind', 'other_der'])

function layerOf(type: string): LayerKey | null {
  if (type === 'substation' || type === 'feeder' || type === 'distribution_transformer' || type === 'smart_meter' || type === 'power_transformer') return type
  if (SWITCH_TYPES.has(type)) return 'switch'
  if (DER_TYPES.has(type)) return 'der'
  return null
}

interface Feat {
  id: string
  name?: string
  type: string
  layer: LayerKey
  props: Rec
  point?: LatLngTuple
  line?: LatLngTuple[]
}

function parseFeatures(fc: any): Feat[] {
  const out: Feat[] = []
  for (const f of fc?.features ?? []) {
    const p: Rec = f.properties ?? {}
    const type: string = p.asset_type ?? p.type ?? ''
    const layer = layerOf(type)
    const g = f.geometry
    if (!layer || !g) continue
    const id: string = p.asset_id ?? p.id ?? f.id
    if (g.type === 'Point' && Array.isArray(g.coordinates)) {
      out.push({ id, name: p.name, type, layer, props: p, point: [g.coordinates[1], g.coordinates[0]] })
    } else if (g.type === 'LineString' && Array.isArray(g.coordinates)) {
      out.push({ id, name: p.name, type, layer, props: p, line: g.coordinates.map((c: number[]) => [c[1], c[0]] as LatLngTuple) })
    } else if (g.type === 'MultiLineString') {
      for (const seg of g.coordinates) out.push({ id, name: p.name, type, layer, props: p, line: seg.map((c: number[]) => [c[1], c[0]] as LatLngTuple) })
    }
  }
  return out
}

function FitOnce({ bounds }: { bounds: LatLngBoundsExpression | null }) {
  const map = useMap()
  const [done, setDone] = useState(false)
  useEffect(() => {
    if (bounds && !done) {
      map.fitBounds(bounds, { padding: [30, 30] })
      setDone(true)
    }
  }, [bounds, done, map])
  return null
}

/** Switch state overlay (live) + layer toggles over the simulator's GIS façade. */
export function NetworkMap({ height = 560 }: { height?: number }) {
  const theme = useTheme()
  const nav = useNavigate()
  const [on, setOn] = useState<Record<LayerKey, boolean>>(() => Object.fromEntries(LAYERS.map((l) => [l.key, l.default])) as Record<LayerKey, boolean>)
  const [tileErrors, setTileErrors] = useState(0)

  const gis = useQuery({ queryKey: ['gis-features'], queryFn: () => get('/gis/features'), staleTime: 60000 })
  const switches = useQuery({
    queryKey: ['switches-map'],
    queryFn: async () => asItems<Rec>(await get('/switching/switches', { limit: 1000 })),
    refetchInterval: 5000,
  })
  // live conditions: feeder/DT loading drives line/marker colour, ~0 pu on a feeder = de-energised
  const feederT = useQuery({
    queryKey: ['map-feeders'],
    queryFn: async () => asItems<Rec>(await get('/telemetry/latest', { asset_type: 'feeder', limit: 200 })),
    refetchInterval: 5000,
  })
  const dtT = useQuery({
    queryKey: ['map-dts'],
    queryFn: async () => asItems<Rec>(await get('/telemetry/latest', { asset_type: 'distribution_transformer', limit: 1000 })),
    refetchInterval: 10000,
  })
  const feederVals = useMemo(() => new Map((feederT.data ?? []).map((e) => [e.asset_id as string, (e.values ?? {}) as Rec])), [feederT.data])
  const dtVals = useMemo(() => new Map((dtT.data ?? []).map((e) => [e.asset_id as string, (e.values ?? {}) as Rec])), [dtT.data])
  const feats = useMemo(() => parseFeatures(gis.data), [gis.data])
  const stateById = useMemo(() => new Map((switches.data ?? []).map((s) => [s.asset_id, s.state as string])), [switches.data])

  const bounds = useMemo<LatLngBoundsExpression | null>(() => {
    const pts = feats.filter((f) => f.point && (f.layer === 'substation' || f.layer === 'distribution_transformer')).map((f) => f.point!)
    const use = pts.length ? pts : feats.flatMap((f) => (f.point ? [f.point] : f.line ?? []))
    if (!use.length) return null
    const lats = use.map((p) => p[0])
    const lons = use.map((p) => p[1])
    return [
      [Math.min(...lats), Math.min(...lons)],
      [Math.max(...lats), Math.max(...lons)],
    ]
  }, [feats])

  const counts = useMemo(() => {
    const c: Partial<Record<LayerKey, number>> = {}
    for (const f of feats) c[f.layer] = (c[f.layer] ?? 0) + 1
    return c
  }, [feats])

  if (gis.isLoading) return <Loading label="Loading network geometry…" />
  if (gis.error) return <ErrorBox error={gis.error} onRetry={() => gis.refetch()} />
  if (!feats.length) return <EmptyState>The simulator returned no geographic features. Generate a network first.</EmptyState>

  const dark = theme.palette.mode === 'dark'

  return (
    <Box>
      <Box className="flex flex-wrap items-center gap-x-4 gap-y-0" sx={{ mb: 1 }}>
        {LAYERS.map((l) => (
          <FormControlLabel
            key={l.key}
            control={<Checkbox size="small" checked={on[l.key]} onChange={(e) => setOn((s) => ({ ...s, [l.key]: e.target.checked }))} sx={{ color: l.color, '&.Mui-checked': { color: l.color } }} />}
            label={<Typography variant="body2">{`${l.label} (${counts[l.key] ?? 0})`}</Typography>}
          />
        ))}
      </Box>
      <Alert severity="info" variant="outlined" sx={{ mb: 1, py: 0 }}>
        Synthetic network generated around Pune (default centre) for demonstration — not real utility assets.
        {tileErrors > 3 && ' Basemap tiles are unreachable (offline?) — showing the network on a blank grid.'}
      </Alert>
      <Box sx={{ height, borderRadius: 1, overflow: 'hidden', border: 1, borderColor: 'divider' }}>
        <MapContainer
          center={[18.5204, 73.8567]}
          zoom={10}
          preferCanvas
          style={{ height: '100%', width: '100%' }}
          className={dark ? 'map-blank' : 'map-blank-light'}
        >
          <TileLayer url={TILE_URL} attribution="&copy; OpenStreetMap contributors" eventHandlers={{ tileerror: () => setTileErrors((n) => n + 1), tileload: () => setTileErrors(0) }} />
          <FitOnce bounds={bounds} />
          {feats.map((f, i) => {
            if (!on[f.layer]) return null
            const state = SWITCH_TYPES.has(f.type) ? stateById.get(f.id) ?? f.props.state ?? f.props.attrs?.state : undefined
            const fv = f.layer === 'feeder' ? feederVals.get(f.id) : undefined
            const energised = f.props.energised !== false && f.props.status !== 'de_energised' && !(fv && typeof fv.v_pu === 'number' && fv.v_pu < 0.05)
            const popup = (
              <Popup>
                <Typography variant="subtitle2" sx={{ color: '#14283b' }}>
                  {f.id}
                </Typography>
                <Typography variant="caption" component="div" sx={{ color: '#53667a' }}>
                  {f.name ?? ''} · {f.type.replace(/_/g, ' ')}
                  {state ? ` · ${state}` : ''}
                </Typography>
                <a style={{ fontSize: 12, cursor: 'pointer' }} onClick={() => nav(`/telemetry/${encodeURIComponent(f.id)}`)}>
                  Open telemetry →
                </a>
              </Popup>
            )
            if (f.line) {
              return (
                <Polyline key={`${f.id}-${i}`} positions={f.line} pathOptions={{ color: energised ? (fv ? colorForLevel(loadingLevel(fv.loading_pct)) : STATUS_COLORS.normal) : STATUS_COLORS.deenergised, weight: 3, opacity: 0.85, dashArray: energised ? undefined : '6 6' }}>
                  <Tooltip sticky>{f.id}</Tooltip>
                  {popup}
                </Polyline>
              )
            }
            if (!f.point) return null
            let color = LAYERS.find((l) => l.key === f.layer)?.color ?? '#999'
            let radius = 5
            if (f.layer === 'substation') radius = 10
            else if (f.layer === 'power_transformer') radius = 5
            else if (f.layer === 'distribution_transformer') {
              radius = 5
              const dv = dtVals.get(f.id)
              if (dv) color = dv.supply_ok === false || (typeof dv.v_pu === 'number' && dv.v_pu < 0.05) ? STATUS_COLORS.deenergised : colorForLevel(loadingLevel(dv.loading_pct))
            }
            else if (f.layer === 'smart_meter') radius = 2
            else if (f.layer === 'der') {
              radius = 7
              color = f.type === 'bess' ? '#9b7bff' : '#f5b83d'
            } else if (f.layer === 'switch') {
              radius = f.type === 'circuit_breaker' ? 5 : 4
              color = switchStateColor(state)
            }
            const tie = f.layer === 'switch' && (f.props.normally_open || /TIE/i.test(f.id))
            return (
              <CircleMarker
                key={`${f.id}-${i}`}
                center={f.point}
                radius={radius}
                pathOptions={{ color: tie ? '#ffffff' : color, fillColor: color, fillOpacity: 0.9, weight: tie ? 2 : 1 }}
              >
                <Tooltip>{f.id}</Tooltip>
                {popup}
              </CircleMarker>
            )
          })}
        </MapContainer>
      </Box>
      <Box className="flex flex-wrap gap-4" sx={{ mt: 1 }}>
        {[
          ['Loading < 80 %', STATUS_COLORS.normal],
          ['80–90 %', STATUS_COLORS.warning],
          ['90–100 %', STATUS_COLORS.high],
          ['> 100 %', STATUS_COLORS.critical],
          ['Switch closed / open', STATUS_COLORS.normal],
          ['Switch open', STATUS_COLORS.critical],
          ['De-energised', STATUS_COLORS.deenergised],
          ['Solar', '#f5b83d'],
          ['BESS', '#9b7bff'],
        ].map(([l, c]) => (
          <Box key={l} className="flex items-center gap-1">
            <Box sx={{ width: 10, height: 10, borderRadius: '50%', bgcolor: c }} />
            <Typography variant="caption" color="text.secondary">
              {l}
            </Typography>
          </Box>
        ))}
        <Typography variant="caption" color="text.secondary">
          White ring = normally-open tie switch
        </Typography>
      </Box>
    </Box>
  )
}
