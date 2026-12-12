import { useState } from 'react'
import {
  Alert,
  Box,
  Button,
  Checkbox,
  Chip,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  FormControl,
  FormControlLabel,
  FormGroup,
  IconButton,
  InputLabel,
  MenuItem,
  Select,
  Snackbar,
  Switch,
  Tab,
  Table,
  TableBody,
  TableCell,
  TableContainer,
  TableHead,
  TableRow,
  Tabs,
  TextField,
  Tooltip,
  Typography,
} from '@mui/material'
import DeleteOutlineIcon from '@mui/icons-material/DeleteOutline'
import ContentCopyIcon from '@mui/icons-material/ContentCopy'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { del, errMsg, get, patch, post, put, type Rec } from '../api/client'
import { useSimStatus } from '../api/hooks'
import { usePermissions } from '../store/auth'
import { ConfirmDialog, EmptyState, ErrorBox, JsonBlock, KeyValueGrid, LevelChip, Loading, Mono, PageHeader, Section, SeverityChip } from '../components/common'
import { asItems, fmtAgo, fmtInt, fmtTime, shortId } from '../lib/format'

const SYSTEMS = ['SCADA', 'OMS', 'GIS', 'MDMS', 'ERP', 'ASSET', 'BILLING']

const TOPICS: Array<[string, string, string]> = [
  ['discom/substation/{id}/telemetry', 'Substation RMS', 'every tick'],
  ['discom/feeder/{id}/telemetry', 'Feeder RMS', 'every tick'],
  ['discom/transformer/{id}/telemetry', 'Power & distribution transformers', 'every tick'],
  ['discom/meter/{id}/telemetry', 'Smart meters (AMI)', 'every meter interval'],
  ['discom/solar/{id}/telemetry · discom/bess/{id}/telemetry', 'DER telemetry', 'every tick'],
  ['discom/switch/{id}/status', 'Switch/breaker state (retained)', 'on change'],
  ['discom/events · discom/alarms', 'Events and SCADA alarms', 'on occurrence'],
  ['discom/ai-insights  (inbound)', 'AI insights from the main app → stored here, ack on discom/ai-insights/ack', 'on receipt'],
  ['discom/sim/status', 'Simulator heartbeat (retained)', 'every 10 s'],
]

/* ------------------------------ Publishing ------------------------------ */

function Publishing() {
  const { data: st } = useSimStatus(2000)
  return (
    <Box className="grid gap-3 xl:grid-cols-3">
      <Box className="xl:col-span-1 flex flex-col gap-3">
        <Section title="MQTT broker">
          <Box className="flex items-center gap-2" sx={{ mb: 1 }}>
            <LevelChip level={st?.mqtt?.connected ? 'normal' : 'critical'} label={st?.mqtt?.connected ? 'Connected' : 'Disconnected'} />
            <Typography variant="body2">
              {st?.mqtt?.host ?? '—'}
              {st?.mqtt?.port ? `:${st.mqtt.port}` : ''}
            </Typography>
          </Box>
          <KeyValueGrid
            cols={1}
            data={{
              'messages published': fmtInt(st?.mqtt?.published_total),
              'dropped (queue full / offline)': fmtInt(st?.mqtt?.dropped_total ?? 0),
              'last publish': fmtAgo(st?.mqtt?.last_publish_at),
              ...(st?.mqtt?.last_error ? { 'last error': st.mqtt.last_error } : {}),
              'tick (wall seconds)': st?.tick_s ?? '—',
              'meter interval (s)': st?.meter_interval_s ?? '—',
              'WebSocket clients': st?.ws_clients ?? 0,
            }}
          />
        </Section>
        <Section title="Main application link">
          <Box className="flex items-center gap-2" sx={{ mb: 1 }}>
            <LevelChip level={st?.main_app?.connected ? 'normal' : 'nocomm'} label={st?.main_app?.connected ? 'Connected' : 'Not seen recently'} />
          </Box>
          <KeyValueGrid cols={1} data={{ 'last API call': fmtAgo(st?.main_app?.last_api_call_at), 'last ingest seen': fmtAgo(st?.main_app?.last_ingest_seen_at) }} />
        </Section>
      </Box>
      <Box className="xl:col-span-2">
        <Section title="Published MQTT topics (QoS 1)" pad={false}>
          <TableContainer>
            <Table size="small">
              <TableHead>
                <TableRow>
                  <TableCell>Topic</TableCell>
                  <TableCell>Content</TableCell>
                  <TableCell>Cadence</TableCell>
                </TableRow>
              </TableHead>
              <TableBody>
                {TOPICS.map(([t, d, c]) => (
                  <TableRow key={t}>
                    <TableCell>
                      <Mono>{t}</Mono>
                    </TableCell>
                    <TableCell>{d}</TableCell>
                    <TableCell>{c}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </TableContainer>
        </Section>
        <Typography variant="caption" color="text.secondary" component="div" sx={{ mt: 1 }}>
          The same measurements are also served over REST (<Mono>/api/v1/telemetry/latest · /stream · /history</Mono>) and the WebSocket <Mono>/ws/telemetry</Mono>. Authenticate external systems with an <Mono>X-API-Key</Mono> header (see the API keys tab).
        </Typography>
      </Box>
    </Box>
  )
}

/* ------------------------------ Received insights ------------------------------ */

function ReceiptDialog({ id, onClose }: { id: string; onClose: () => void }) {
  const q = useQuery({ queryKey: ['receipt', id], queryFn: () => get(`/integration/received/${encodeURIComponent(id)}`) })
  const d = q.data
  return (
    <Dialog open onClose={onClose} maxWidth="md" fullWidth>
      <DialogTitle>
        Received message <Mono>{id}</Mono>
      </DialogTitle>
      <DialogContent dividers>
        {q.isLoading ? (
          <Loading />
        ) : q.error ? (
          <ErrorBox error={q.error} />
        ) : (
          <>
            <KeyValueGrid
              cols={3}
              data={Object.fromEntries(
                Object.entries(d ?? {})
                  .filter(([, v]) => v === null || typeof v !== 'object')
                  .map(([k, v]) => [k, k.endsWith('_at') ? fmtTime(String(v)) : v]),
              )}
            />
            <Typography variant="subtitle2" sx={{ mt: 2, mb: 1 }}>
              Full message as stored by the receiving system
            </Typography>
            <JsonBlock value={d?.body ?? d?.payload ?? d?.message ?? d} maxHeight={420} />
          </>
        )}
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose}>Close</Button>
      </DialogActions>
    </Dialog>
  )
}

function Received() {
  const [sys, setSys] = useState<string>('ALL')
  const [open, setOpen] = useState<string | null>(null)
  const stats = useQuery({ queryKey: ['int-stats'], queryFn: () => get('/integration/stats'), refetchInterval: 4000 })
  const list = useQuery({
    queryKey: ['received', sys],
    queryFn: async () => asItems<Rec>(await get('/integration/received', { target_system: sys === 'ALL' ? undefined : sys, limit: 100 })),
    refetchInterval: 4000,
  })
  const per: Rec = stats.data?.by_system ?? stats.data?.per_system ?? stats.data?.systems ?? {}
  const countFor = (s: string): number | null => {
    const v = per[s] ?? per[s.toLowerCase()]
    if (v === undefined) return null
    return typeof v === 'number' ? v : (v.count ?? v.received ?? v.total ?? null)
  }
  const flat = Object.fromEntries(Object.entries(stats.data ?? {}).filter(([, v]) => v === null || typeof v !== 'object').map(([k, v]) => [k, k.includes('_at') ? fmtAgo(String(v)) : v]))

  return (
    <Box className="flex flex-col gap-3">
      <Alert severity="info" variant="outlined">
        These are real messages sent by the Grid Intelligence Platform to this simulator acting as the external SCADA / OMS / GIS / MDMS / ERP systems. Each row was persisted here and acknowledged with the receipt id shown.
      </Alert>
      {Object.keys(flat).length > 0 && (
        <Section title="Receiver statistics">
          <KeyValueGrid cols={4} data={flat} />
        </Section>
      )}
      <Tabs value={sys} onChange={(_, v) => setSys(v)} variant="scrollable" scrollButtons="auto" sx={{ borderBottom: 1, borderColor: 'divider' }}>
        <Tab value="ALL" label="All systems" />
        {SYSTEMS.map((s) => {
          const c = countFor(s)
          return <Tab key={s} value={s} label={c === null ? s : `${s} (${c})`} />
        })}
      </Tabs>
      <Section title={`Received insights${sys === 'ALL' ? '' : ` · ${sys}`}`} pad={false}>
        {list.isLoading ? (
          <Loading />
        ) : list.error ? (
          <Box sx={{ p: 2 }}>
            <ErrorBox error={list.error} onRetry={() => list.refetch()} />
          </Box>
        ) : !list.data?.length ? (
          <EmptyState>Nothing received yet. Publish an insight from the Grid Intelligence Platform (or POST to /api/v1/integration/receive-insight).</EmptyState>
        ) : (
          <TableContainer>
            <Table size="small">
              <TableHead>
                <TableRow>
                  <TableCell>Receipt</TableCell>
                  <TableCell>Received</TableCell>
                  <TableCell>System</TableCell>
                  <TableCell>Kind</TableCell>
                  <TableCell>Severity</TableCell>
                  <TableCell>Asset</TableCell>
                  <TableCell>Title</TableCell>
                  <TableCell>Latency</TableCell>
                  <TableCell>Checksum</TableCell>
                </TableRow>
              </TableHead>
              <TableBody>
                {list.data.map((r) => {
                  const rid = String(r.receipt_id ?? r.id)
                  return (
                    <TableRow key={rid} hover sx={{ cursor: 'pointer' }} onClick={() => setOpen(rid)}>
                      <TableCell>
                        <Mono>{rid}</Mono>
                      </TableCell>
                      <TableCell sx={{ whiteSpace: 'nowrap' }}>{fmtTime(r.received_at)}</TableCell>
                      <TableCell>
                        <Chip size="small" variant="outlined" label={r.target_system} />
                      </TableCell>
                      <TableCell>{String(r.kind ?? '').replace(/_/g, ' ')}</TableCell>
                      <TableCell>
                        <SeverityChip severity={r.severity} />
                      </TableCell>
                      <TableCell>{r.asset_id ?? '—'}</TableCell>
                      <TableCell sx={{ maxWidth: 260 }}>
                        <Typography variant="body2" noWrap title={r.title}>
                          {r.title ?? '—'}
                        </Typography>
                      </TableCell>
                      <TableCell>{typeof r.latency_ms === 'number' ? `${r.latency_ms} ms` : '—'}</TableCell>
                      <TableCell>
                        <Tooltip title={r.checksum ?? ''}>
                          <span>
                            <Mono>{shortId(String(r.checksum ?? '').replace('sha256:', ''), 10)}</Mono>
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
      {open && <ReceiptDialog id={open} onClose={() => setOpen(null)} />}
    </Box>
  )
}

/* ------------------------------ API keys ------------------------------ */

function ApiKeys() {
  const { canAdmin } = usePermissions()
  const qc = useQueryClient()
  const q = useQuery({ queryKey: ['api-keys'], queryFn: async () => asItems<Rec>(await get('/admin/api-keys')), enabled: canAdmin })
  const [name, setName] = useState('')
  const [scopes, setScopes] = useState<Record<string, boolean>>({ read: true, publish: false, control: false })
  const [created, setCreated] = useState<Rec | null>(null)
  const [revoke, setRevoke] = useState<Rec | null>(null)
  const [toast, setToast] = useState<{ sev: 'success' | 'error'; msg: string } | null>(null)

  const create = useMutation({
    mutationFn: () => post('/admin/api-keys', { name: name.trim(), scopes: Object.keys(scopes).filter((s) => scopes[s]) }),
    onSuccess: (r) => {
      setCreated(r)
      setName('')
      qc.invalidateQueries({ queryKey: ['api-keys'] })
    },
    onError: (e) => setToast({ sev: 'error', msg: errMsg(e) }),
  })
  const toggle = useMutation({
    // PATCH {active} enables/disables a key without deleting it (docs/04 section 12)
    mutationFn: ({ id, active }: { id: string | number; active: boolean }) => patch(`/admin/api-keys/${encodeURIComponent(String(id))}`, { active }),
    onSuccess: (_, v) => {
      qc.invalidateQueries({ queryKey: ['api-keys'] })
      setToast({ sev: 'success', msg: v.active ? 'API key enabled' : 'API key disabled' })
    },
    onError: (e) => setToast({ sev: 'error', msg: errMsg(e) }),
  })
  const remove = useMutation({
    mutationFn: (id: string | number) => del(`/admin/api-keys/${encodeURIComponent(String(id))}`),
    onSuccess: () => {
      setRevoke(null)
      qc.invalidateQueries({ queryKey: ['api-keys'] })
      setToast({ sev: 'success', msg: 'API key revoked' })
    },
    onError: (e) => {
      setRevoke(null)
      setToast({ sev: 'error', msg: errMsg(e) })
    },
  })

  if (!canAdmin) return <Alert severity="info">API keys are managed by the <b>sim_admin</b> role.</Alert>
  const secret = created?.key ?? created?.api_key ?? created?.secret

  return (
    <Box className="flex flex-col gap-3">
      <Section title="Create API key">
        <Box className="flex flex-wrap items-center gap-3">
          <TextField size="small" label="Key name (e.g. main-app)" value={name} onChange={(e) => setName(e.target.value)} sx={{ minWidth: 240 }} />
          <FormGroup row>
            {Object.keys(scopes).map((s) => (
              <FormControlLabel key={s} control={<Checkbox size="small" checked={scopes[s]} onChange={(e) => setScopes((x) => ({ ...x, [s]: e.target.checked }))} />} label={s} />
            ))}
          </FormGroup>
          <Button variant="contained" disabled={!name.trim() || !Object.values(scopes).some(Boolean) || create.isPending} onClick={() => create.mutate()}>
            {create.isPending ? 'Creating…' : 'Create key'}
          </Button>
        </Box>
        <Typography variant="caption" color="text.secondary" component="div" sx={{ mt: 1 }}>
          Scopes: <b>read</b> master data/telemetry/events · <b>publish</b> receive insights from the main app · <b>control</b> switching and scenarios. The secret is shown only once.
        </Typography>
      </Section>
      <Section title="Existing keys" pad={false}>
        {q.isLoading ? (
          <Loading />
        ) : q.error ? (
          <Box sx={{ p: 2 }}>
            <ErrorBox error={q.error} />
          </Box>
        ) : !q.data?.length ? (
          <EmptyState>No API keys.</EmptyState>
        ) : (
          <TableContainer>
            <Table size="small">
              <TableHead>
                <TableRow>
                  <TableCell>Name</TableCell>
                  <TableCell>Key</TableCell>
                  <TableCell>Scopes</TableCell>
                  <TableCell>Created</TableCell>
                  <TableCell>Last used</TableCell>
                  <TableCell>Enabled</TableCell>
                  <TableCell align="right" />
                </TableRow>
              </TableHead>
              <TableBody>
                {q.data.map((k) => (
                  <TableRow key={k.id ?? k.name} hover>
                    <TableCell sx={{ fontWeight: 600 }}>
                      {k.name}
                      {k.active === false && <Chip size="small" color="warning" variant="outlined" label="disabled" sx={{ ml: 1, height: 20 }} />}
                    </TableCell>
                    <TableCell>
                      <Mono>{k.prefix ?? k.key_prefix ?? k.masked ?? '••••••••'}</Mono>
                    </TableCell>
                    <TableCell>
                      {(k.scopes ?? []).map((s: string) => (
                        <Chip key={s} size="small" label={s} sx={{ mr: 0.5, height: 20, fontSize: 11 }} />
                      ))}
                    </TableCell>
                    <TableCell>{fmtTime(k.created_at, false)}</TableCell>
                    <TableCell>{k.last_used_at ? fmtAgo(k.last_used_at) : 'never'}</TableCell>
                    <TableCell>
                      <Switch size="small" checked={k.active !== false} disabled={toggle.isPending} onChange={(e) => toggle.mutate({ id: k.id ?? k.name, active: e.target.checked })} inputProps={{ 'aria-label': `${k.name} enabled` }} />
                    </TableCell>
                    <TableCell align="right">
                      <Tooltip title="Revoke key">
                        <IconButton size="small" color="error" onClick={() => setRevoke(k)}>
                          <DeleteOutlineIcon fontSize="small" />
                        </IconButton>
                      </Tooltip>
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </TableContainer>
        )}
      </Section>

      <Dialog open={!!created} onClose={() => setCreated(null)} maxWidth="sm" fullWidth>
        <DialogTitle>API key created</DialogTitle>
        <DialogContent>
          <Alert severity="warning" sx={{ mb: 2 }}>
            Copy this key now. It will not be shown again.
          </Alert>
          <Box className="flex items-center gap-1">
            <TextField fullWidth size="small" value={secret ?? '(the server did not return the secret)'} InputProps={{ readOnly: true, sx: { fontFamily: 'monospace' } }} />
            <Tooltip title="Copy">
              <IconButton onClick={() => secret && navigator.clipboard?.writeText(secret)}>
                <ContentCopyIcon />
              </IconButton>
            </Tooltip>
          </Box>
        </DialogContent>
        <DialogActions>
          <Button variant="contained" onClick={() => setCreated(null)}>
            I have copied it
          </Button>
        </DialogActions>
      </Dialog>
      <ConfirmDialog
        open={!!revoke}
        danger
        busy={remove.isPending}
        title="Revoke API key?"
        confirmLabel="Revoke"
        body={<>Systems using <b>{revoke?.name}</b> will immediately lose access.</>}
        onCancel={() => setRevoke(null)}
        onConfirm={() => remove.mutate(revoke!.id ?? revoke!.name)}
      />
      <Snackbar open={!!toast} autoHideDuration={5000} onClose={() => setToast(null)} anchorOrigin={{ vertical: 'bottom', horizontal: 'center' }}>
        {toast ? (
          <Alert severity={toast.sev} variant="filled" onClose={() => setToast(null)}>
            {toast.msg}
          </Alert>
        ) : undefined}
      </Snackbar>
    </Box>
  )
}

/* ------------------------------ Receiver fault injection ------------------------------ */

const MODES = [
  { v: 'normal', label: 'Normal — accept and acknowledge', help: 'Receivers behave as a healthy external system.' },
  { v: 'reject_next_n', label: 'Reject next N messages', help: 'Returns an error for the next N messages, then recovers — demonstrates retry/back-off.' },
  { v: 'offline', label: 'Offline — receiver unavailable (503)', help: 'All inbound messages fail until set back to normal.' },
  { v: 'slow', label: 'Slow — add response delay', help: 'Acknowledgements are delayed, demonstrating timeouts and latency.' },
]

function ReceiverControl() {
  const { canControl } = usePermissions()
  const [mode, setMode] = useState('normal')
  const [n, setN] = useState(3)
  const [delay, setDelay] = useState(1500)
  const [applied, setApplied] = useState<Rec | null>(null)
  const [toast, setToast] = useState<{ sev: 'success' | 'error'; msg: string } | null>(null)

  const apply = useMutation({
    mutationFn: () => {
      const body: Rec = { mode }
      if (mode === 'reject_next_n') body.n = n
      if (mode === 'slow') body.delay_ms = delay
      return put('/integration/receiver-config', body).then((r) => ({ body, r }))
    },
    onSuccess: ({ body }) => {
      setApplied({ ...body, at: new Date().toISOString() })
      setToast({ sev: 'success', msg: `Receiver mode set to ${mode}` })
    },
    onError: (e) => setToast({ sev: 'error', msg: errMsg(e) }),
  })

  return (
    <Section title="Receiver fault injection">
      <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>
        Controls how this simulator behaves as the <b>external system receiving AI insights</b> from the main application. Use it to demonstrate the platform's retry, back-off and failure logging.
      </Typography>
      <Box className="grid gap-3 sm:grid-cols-3" sx={{ maxWidth: 760 }}>
        <FormControl size="small" className="sm:col-span-3">
          <InputLabel>Receiver mode</InputLabel>
          <Select label="Receiver mode" value={mode} onChange={(e) => setMode(e.target.value)}>
            {MODES.map((m) => (
              <MenuItem key={m.v} value={m.v}>
                {m.label}
              </MenuItem>
            ))}
          </Select>
        </FormControl>
        {mode === 'reject_next_n' && <TextField size="small" label="N messages" type="number" value={n} onChange={(e) => setN(Math.max(1, Number(e.target.value)))} />}
        {mode === 'slow' && <TextField size="small" label="Delay (ms)" type="number" value={delay} onChange={(e) => setDelay(Math.max(0, Number(e.target.value)))} />}
      </Box>
      <Typography variant="caption" color="text.secondary" component="div" sx={{ my: 1 }}>
        {MODES.find((m) => m.v === mode)?.help}
      </Typography>
      <Button variant="contained" disabled={!canControl || apply.isPending} onClick={() => apply.mutate()}>
        {apply.isPending ? 'Applying…' : 'Apply'}
      </Button>
      {applied && (
        <Typography variant="caption" color="text.secondary" component="div" sx={{ mt: 1.5 }}>
          Last applied from this browser: <Mono>{JSON.stringify({ ...applied, at: undefined })}</Mono> at {fmtTime(applied.at)}
        </Typography>
      )}
      <Snackbar open={!!toast} autoHideDuration={5000} onClose={() => setToast(null)} anchorOrigin={{ vertical: 'bottom', horizontal: 'center' }}>
        {toast ? (
          <Alert severity={toast.sev} variant="filled" onClose={() => setToast(null)}>
            {toast.msg}
          </Alert>
        ) : undefined}
      </Snackbar>
    </Section>
  )
}

/* ------------------------------ page ------------------------------ */

export default function Integration() {
  const [tab, setTab] = useState(0)
  return (
    <>
      <PageHeader title="Integration" subtitle="How the simulator exchanges data with the Grid Intelligence Platform: published streams, received AI insights, credentials and receiver behaviour." />
      <Tabs value={tab} onChange={(_, v) => setTab(v)} sx={{ mb: 2, borderBottom: 1, borderColor: 'divider' }}>
        <Tab label="Publishing" />
        <Tab label="Received insights" />
        <Tab label="API keys" />
        <Tab label="Receiver control" />
      </Tabs>
      {tab === 0 && <Publishing />}
      {tab === 1 && <Received />}
      {tab === 2 && <ApiKeys />}
      {tab === 3 && <ReceiverControl />}
    </>
  )
}
