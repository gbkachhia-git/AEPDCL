import { useEffect, useMemo, useState } from 'react'
import {
  Alert,
  Box,
  Button,
  Card,
  CardActions,
  CardContent,
  Checkbox,
  Chip,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  FormControl,
  FormControlLabel,
  IconButton,
  InputLabel,
  MenuItem,
  Select,
  Snackbar,
  Switch,
  Table,
  TableBody,
  TableCell,
  TableContainer,
  TableHead,
  TableRow,
  TextField,
  Tooltip,
  Typography,
} from '@mui/material'
import PauseIcon from '@mui/icons-material/Pause'
import PlayArrowIcon from '@mui/icons-material/PlayArrow'
import StopIcon from '@mui/icons-material/Stop'
import InfoOutlinedIcon from '@mui/icons-material/InfoOutlined'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { errMsg, get, post, type Rec } from '../api/client'
import { usePermissions } from '../store/auth'
import { useNow } from '../hooks/useNow'
import { AssetPicker } from '../components/AssetPicker'
import { EmptyState, ErrorBox, JsonBlock, Loading, Mono, PageHeader, Section, SeverityChip, StateChip } from '../components/common'
import {
  applySeverity,
  buildScenarioForm,
  buildStartRequest,
  remainingSeconds,
  resolvedParams,
  targetTypesFor,
  validateScenario,
  type CatalogEntry,
  type ScenarioFormValues,
} from '../lib/scenarioForm'
import { asItems, fmtDuration, fmtTime } from '../lib/format'

function StartDialog({ entry, onClose, onStarted }: { entry: CatalogEntry; onClose: () => void; onStarted: (msg: string) => void }) {
  const model = useMemo(() => buildScenarioForm(entry), [entry])
  const [values, setValues] = useState<ScenarioFormValues>({
    severity: model.defaultSeverity,
    durationS: model.defaultDurationS,
    targetAssetId: null,
    params: resolvedParams(entry, model.defaultSeverity),
  })
  // params the user edited; everything else is left to the backend's severity presets
  const [edited, setEdited] = useState<Record<string, boolean>>({})
  const [untilStopped, setUntilStopped] = useState(model.defaultDurationS === null)
  const [touched, setTouched] = useState(false)
  const [serverErr, setServerErr] = useState<string | null>(null)
  const qc = useQueryClient()

  const v: ScenarioFormValues = { ...values, durationS: untilStopped ? null : values.durationS, touched: edited }
  const errors = validateScenario(entry, v)
  const show = (k: string) => (touched ? errors[k] : undefined)

  const start = useMutation({
    mutationFn: () => post('/scenarios/start', buildStartRequest(entry, v)),
    onSuccess: (r) => {
      qc.invalidateQueries({ queryKey: ['scenarios'] })
      qc.invalidateQueries({ queryKey: ['sim-status'] })
      onStarted(`${entry.name} started${r?.scenario_id ? ` (${r.scenario_id})` : ''}`)
      onClose()
    },
    onError: (e) => setServerErr(errMsg(e)),
  })

  return (
    <Dialog open onClose={start.isPending ? undefined : onClose} maxWidth="sm" fullWidth>
      <DialogTitle>
        {entry.name}
        <Typography variant="body2" color="text.secondary">
          {entry.description}
        </Typography>
      </DialogTitle>
      <DialogContent dividers>
        <Box sx={{ display: 'grid', gap: 2, pt: 0.5 }}>
          {serverErr && <Alert severity="error">{serverErr}</Alert>}
          {(model.needsTarget || targetTypesFor(entry).length > 0) && (
            <AssetPicker
              label={model.needsTarget ? 'Target asset *' : 'Target asset (optional)'}
              types={targetTypesFor(entry)}
              value={values.targetAssetId}
              onChange={(id) => setValues((s) => ({ ...s, targetAssetId: id }))}
              error={!!show('target')}
              helperText={show('target') ?? (targetTypesFor(entry).length ? `Allowed: ${targetTypesFor(entry).map((t) => t.replace(/_/g, ' ')).join(', ')}` : undefined)}
            />
          )}
          <Box className="grid gap-3 sm:grid-cols-2">
            <FormControl size="small">
              <InputLabel>Severity</InputLabel>
              <Select
                label="Severity"
                value={values.severity}
                onChange={(e) => {
                  const sev = e.target.value
                  setValues((s) => ({ ...s, severity: sev, params: applySeverity(entry, sev, s.params, edited) }))
                }}
              >
                {model.severities.map((s) => (
                  <MenuItem key={s} value={s} sx={{ textTransform: 'capitalize' }}>
                    {s}
                  </MenuItem>
                ))}
              </Select>
            </FormControl>
            <Box>
              <TextField
                size="small"
                fullWidth
                label="Duration (wall-clock seconds)"
                type="number"
                disabled={untilStopped}
                value={untilStopped ? '' : values.durationS ?? ''}
                error={!!show('duration')}
                helperText={show('duration')}
                onChange={(e) => setValues((s) => ({ ...s, durationS: e.target.value === '' ? null : Number(e.target.value) }))}
              />
              <FormControlLabel control={<Switch size="small" checked={untilStopped} onChange={(e) => setUntilStopped(e.target.checked)} />} label={<Typography variant="caption">Run until stopped</Typography>} />
            </Box>
          </Box>
          {model.fields.length > 0 && (
            <>
              <Typography variant="subtitle2">Scenario parameters</Typography>
              <Box className="grid gap-3 sm:grid-cols-2">
                {model.fields.map((f) => {
                  const err = show(f.key)
                  const val = values.params[f.key]
                  const set = (x: string | number | boolean) => {
                    setEdited((t) => ({ ...t, [f.key]: true }))
                    setValues((s) => ({ ...s, params: { ...s.params, [f.key]: x } }))
                  }
                  const hint = [
                    f.help,
                    f.fromSeverity ? (edited[f.key] ? 'overridden' : 'set by severity — edit to override') : undefined,
                    f.min !== undefined || f.max !== undefined ? `${f.min ?? '−∞'} – ${f.max ?? '∞'}` : undefined,
                  ]
                    .filter(Boolean)
                    .join(' · ')
                  if (f.type === 'boolean') {
                    return <FormControlLabel key={f.key} control={<Checkbox checked={!!val} onChange={(e) => set(e.target.checked)} />} label={f.label} />
                  }
                  if (f.type === 'select') {
                    return (
                      <FormControl key={f.key} size="small" error={!!err}>
                        <InputLabel>{f.label}</InputLabel>
                        <Select label={f.label} value={String(val ?? '')} onChange={(e) => set(e.target.value)}>
                          {f.options.map((o) => (
                            <MenuItem key={o.value} value={o.value}>
                              {o.label}
                            </MenuItem>
                          ))}
                        </Select>
                      </FormControl>
                    )
                  }
                  return (
                    <TextField
                      key={f.key}
                      size="small"
                      label={f.unit ? `${f.label} (${f.unit})` : f.label}
                      type={f.type === 'number' ? 'number' : 'text'}
                      value={val ?? ''}
                      error={!!err}
                      helperText={err ?? (hint || undefined)}
                      inputProps={f.type === 'number' ? { step: 'any', min: f.min, max: f.max } : undefined}
                      onChange={(e) => set(f.type === 'number' ? (e.target.value === '' ? '' : Number(e.target.value)) : e.target.value)}
                    />
                  )
                })}
              </Box>
            </>
          )}
        </Box>
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose} disabled={start.isPending}>
          Cancel
        </Button>
        <Button
          variant="contained"
          color="warning"
          disabled={start.isPending}
          onClick={() => {
            setTouched(true)
            setServerErr(null)
            if (Object.keys(errors).length === 0) start.mutate()
          }}
        >
          {start.isPending ? 'Starting…' : 'Start scenario'}
        </Button>
      </DialogActions>
    </Dialog>
  )
}

function ScenarioDetail({ id, onClose }: { id: string; onClose: () => void }) {
  const q = useQuery({ queryKey: ['scenario', id], queryFn: () => get(`/scenarios/${encodeURIComponent(id)}`), refetchInterval: 2000 })
  return (
    <Dialog open onClose={onClose} maxWidth="md" fullWidth>
      <DialogTitle>Scenario {id}</DialogTitle>
      <DialogContent dividers>
        {q.isLoading ? <Loading /> : q.error ? <ErrorBox error={q.error} /> : <JsonBlock value={q.data} maxHeight={520} />}
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose}>Close</Button>
      </DialogActions>
    </Dialog>
  )
}

export default function Scenarios() {
  const { canControl } = usePermissions()
  const qc = useQueryClient()
  const now = useNow(1000)
  const [entry, setEntry] = useState<CatalogEntry | null>(null)
  const [detail, setDetail] = useState<string | null>(null)
  const [showAll, setShowAll] = useState(false)
  const [toast, setToast] = useState<{ sev: 'success' | 'error'; msg: string } | null>(null)

  const catalog = useQuery({ queryKey: ['scenario-catalog'], queryFn: async () => asItems<CatalogEntry>(await get('/scenarios/catalog')), staleTime: 300000 })
  const list = useQuery({
    queryKey: ['scenarios', showAll ? 'all' : 'active'],
    queryFn: async () => asItems<Rec>(await get('/scenarios', { state: showAll ? 'all' : 'active' })),
    refetchInterval: 2000,
  })

  const refresh = () => {
    qc.invalidateQueries({ queryKey: ['scenarios'] })
    qc.invalidateQueries({ queryKey: ['sim-status'] })
  }
  const act = useMutation({
    mutationFn: ({ id, op }: { id: string; op: 'pause' | 'resume' | 'stop' }) => post(`/scenarios/${encodeURIComponent(id)}/${op}`),
    onSuccess: refresh,
    onError: (e) => setToast({ sev: 'error', msg: errMsg(e) }),
  })
  const stopAll = useMutation({
    mutationFn: () => post('/scenarios/stop', { all: true }),
    onSuccess: () => {
      refresh()
      setToast({ sev: 'success', msg: 'All scenarios stopped — baseline restored' })
    },
    onError: (e) => setToast({ sev: 'error', msg: errMsg(e) }),
  })
  const quick = useMutation({
    mutationFn: (c: CatalogEntry) => {
      const m = buildScenarioForm(c)
      return post('/scenarios/start', buildStartRequest(c, { severity: m.defaultSeverity, durationS: m.defaultDurationS, targetAssetId: null, params: m.initial, touched: {} }))
    },
    onSuccess: (_, c) => {
      refresh()
      setToast({ sev: 'success', msg: `${c.name} started` })
    },
    onError: (e) => setToast({ sev: 'error', msg: errMsg(e) }),
  })

  const items = list.data ?? []
  const activeCount = items.filter((s) => ['running', 'paused', 'active'].includes(String(s.state))).length

  useEffect(() => {
    // keep dialog target valid if the catalog refreshes
    if (entry && catalog.data && !catalog.data.some((c) => c.code === entry.code)) setEntry(null)
  }, [catalog.data, entry])

  return (
    <>
      <PageHeader
        title="Scenarios"
        subtitle="Inject abnormal grid conditions. Effects are applied inside the physics model, so telemetry stays electrically consistent — the main application detects them through its normal ingestion path."
        actions={
          <Button variant="outlined" color="error" startIcon={<StopIcon />} disabled={!canControl || stopAll.isPending || activeCount === 0} onClick={() => stopAll.mutate()}>
            Stop all
          </Button>
        }
      />
      {!canControl && (
        <Alert severity="info" sx={{ mb: 2 }}>
          You have read-only access (sim_viewer). Scenario controls are disabled.
        </Alert>
      )}

      <Section
        title={`Active scenarios (${activeCount})`}
        pad={false}
        sx={{ mb: 3 }}
        actions={<FormControlLabel control={<Switch size="small" checked={showAll} onChange={(e) => setShowAll(e.target.checked)} />} label={<Typography variant="caption">Include finished</Typography>} />}
      >
        {list.error ? (
          <Box sx={{ p: 2 }}>
            <ErrorBox error={list.error} onRetry={() => list.refetch()} />
          </Box>
        ) : list.isLoading ? (
          <Loading />
        ) : items.length === 0 ? (
          <EmptyState>No {showAll ? '' : 'active '}scenarios. Choose one below to start.</EmptyState>
        ) : (
          <TableContainer>
            <Table size="small">
              <TableHead>
                <TableRow>
                  <TableCell>ID</TableCell>
                  <TableCell>Scenario</TableCell>
                  <TableCell>Target</TableCell>
                  <TableCell>Severity</TableCell>
                  <TableCell>State</TableCell>
                  <TableCell>Started</TableCell>
                  <TableCell>Remaining</TableCell>
                  <TableCell>Effect</TableCell>
                  <TableCell align="right">Control</TableCell>
                </TableRow>
              </TableHead>
              <TableBody>
                {items.map((s) => {
                  const id = String(s.scenario_id ?? s.id)
                  const live = ['running', 'paused', 'active'].includes(String(s.state))
                  const rem = live ? remainingSeconds(s, now, list.dataUpdatedAt) : null
                  const nm = s.name ?? catalog.data?.find((c) => c.code === s.code)?.name ?? s.code
                  return (
                    <TableRow key={id} hover>
                      <TableCell>
                        <Mono>{id}</Mono>
                      </TableCell>
                      <TableCell sx={{ fontWeight: 600 }}>{nm}</TableCell>
                      <TableCell>{s.target_asset_id ?? '—'}</TableCell>
                      <TableCell>
                        <SeverityChip severity={s.severity} />
                      </TableCell>
                      <TableCell>
                        <StateChip state={s.state} />
                      </TableCell>
                      <TableCell>{fmtTime(s.started_at ?? s.started_at_wall, false)}</TableCell>
                      <TableCell sx={{ fontVariantNumeric: 'tabular-nums' }}>{live ? (rem === null ? 'until stopped' : fmtDuration(rem)) : '—'}</TableCell>
                      <TableCell sx={{ maxWidth: 280 }}>
                        <Typography variant="caption" color="text.secondary" noWrap component="div" title={typeof s.effect_summary === 'string' ? s.effect_summary : JSON.stringify(s.effect_summary ?? '')}>
                          {typeof s.effect_summary === 'string' ? s.effect_summary : s.effect_summary ? JSON.stringify(s.effect_summary) : '—'}
                        </Typography>
                      </TableCell>
                      <TableCell align="right" sx={{ whiteSpace: 'nowrap' }}>
                        <Tooltip title="Live effect details">
                          <IconButton size="small" onClick={() => setDetail(id)}>
                            <InfoOutlinedIcon fontSize="small" />
                          </IconButton>
                        </Tooltip>
                        {s.state === 'paused' ? (
                          <Tooltip title="Resume">
                            <span>
                              <IconButton size="small" color="success" disabled={!canControl || act.isPending} onClick={() => act.mutate({ id, op: 'resume' })}>
                                <PlayArrowIcon fontSize="small" />
                              </IconButton>
                            </span>
                          </Tooltip>
                        ) : (
                          <Tooltip title="Pause">
                            <span>
                              <IconButton size="small" disabled={!canControl || !live || act.isPending} onClick={() => act.mutate({ id, op: 'pause' })}>
                                <PauseIcon fontSize="small" />
                              </IconButton>
                            </span>
                          </Tooltip>
                        )}
                        <Tooltip title="Stop and restore baseline">
                          <span>
                            <IconButton size="small" color="error" disabled={!canControl || !live || act.isPending} onClick={() => act.mutate({ id, op: 'stop' })}>
                              <StopIcon fontSize="small" />
                            </IconButton>
                          </span>
                        </Tooltip>
                      </TableCell>
                    </TableRow>
                  )
                })}
              </TableBody>
            </Table>
          </TableContainer>
        )}
      </Section>

      <Typography variant="subtitle2" color="text.secondary" sx={{ mb: 1, textTransform: 'uppercase', letterSpacing: '0.05em', fontSize: 12 }}>
        Scenario catalogue
      </Typography>
      {catalog.isLoading ? (
        <Loading />
      ) : catalog.error ? (
        <ErrorBox error={catalog.error} onRetry={() => catalog.refetch()} />
      ) : (
        <Box className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3 2xl:grid-cols-4">
          {(catalog.data ?? []).map((c) => (
            <Card key={c.code} sx={{ display: 'flex', flexDirection: 'column' }}>
              <CardContent sx={{ flex: 1 }}>
                <Typography variant="subtitle1" sx={{ fontWeight: 650 }}>
                  {c.name}
                </Typography>
                <Typography variant="body2" color="text.secondary" sx={{ mt: 0.5, mb: 1 }}>
                  {c.description}
                </Typography>
                <Box className="flex flex-wrap gap-1">
                  {(c.target_types ?? []).map((t) => (
                    <Chip key={t} size="small" variant="outlined" label={t.replace(/_/g, ' ')} sx={{ height: 20, fontSize: 11 }} />
                  ))}
                  {!c.requires_target && <Chip size="small" label="network-wide" sx={{ height: 20, fontSize: 11 }} />}
                </Box>
              </CardContent>
              <CardActions sx={{ px: 2, pb: 1.5 }}>
                {c.code !== 'normal' && (
                  <Button size="small" variant="contained" disabled={!canControl} onClick={() => setEntry(c)}>
                    Configure & start
                  </Button>
                )}
                {!c.requires_target && c.code !== 'normal' && (
                  <Button size="small" disabled={!canControl || quick.isPending} onClick={() => quick.mutate(c)}>
                    Quick start
                  </Button>
                )}
                {c.code === 'normal' && (
                  <Button size="small" disabled={!canControl || stopAll.isPending} onClick={() => stopAll.mutate()}>
                    Restore normal
                  </Button>
                )}
              </CardActions>
            </Card>
          ))}
        </Box>
      )}

      {entry && <StartDialog entry={entry} onClose={() => setEntry(null)} onStarted={(m) => setToast({ sev: 'success', msg: m })} />}
      {detail && <ScenarioDetail id={detail} onClose={() => setDetail(null)} />}
      <Snackbar open={!!toast} autoHideDuration={5000} onClose={() => setToast(null)} anchorOrigin={{ vertical: 'bottom', horizontal: 'center' }}>
        {toast ? (
          <Alert severity={toast.sev} variant="filled" onClose={() => setToast(null)}>
            {toast.msg}
          </Alert>
        ) : undefined}
      </Snackbar>
    </>
  )
}
