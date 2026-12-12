import { useEffect, useMemo, useState } from 'react'
import {
  Alert,
  Box,
  Button,
  Chip,
  FormControl,
  InputLabel,
  MenuItem,
  Select,
  Snackbar,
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
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { errMsg, get, post, type Rec } from '../api/client'
import { usePermissions } from '../store/auth'
import { EmptyState, ErrorBox, Loading, PageHeader, Section, SeverityChip, StateChip } from '../components/common'
import { asItems, fmtTime } from '../lib/format'
import { getLiveAlarms, getLiveEvents, useLive } from '../live/liveStore'

const SEVERITIES = ['critical', 'major', 'warning', 'info']

/** Newest-first merge by numeric id (REST rows + live WebSocket frames). */
function mergeById(rest: Rec[], live: Rec[], idKey: string): Rec[] {
  const m = new Map<string, Rec>()
  for (const r of rest) m.set(String(r[idKey]), r)
  for (const l of live) {
    const k = String(l[idKey])
    m.set(k, { ...(m.get(k) ?? {}), ...l })
  }
  return [...m.values()].sort((a, b) => Number(b[idKey]) - Number(a[idKey]))
}

// `/events` answers newest-first (docs/04 section 12); live frames from the WebSocket are merged on top
async function fetchEvents(): Promise<Rec[]> {
  return asItems<Rec>(await get('/events', { limit: 500 }))
}

function EventsTab({ sev, q, type }: { sev: string; q: string; type: string }) {
  useLive((s) => s.feedTick)
  const ev = useQuery({ queryKey: ['events-all'], queryFn: fetchEvents, refetchInterval: 6000 })
  const [page, setPage] = useState(0)
  const rows = useMemo(() => mergeById(ev.data ?? [], getLiveEvents(), 'event_id'), [ev.data, useLive.getState().feedTick])
  const filtered = rows.filter((e) => (!sev || e.severity === sev) && (!type || e.type === type) && (!q || `${e.asset_id} ${e.title}`.toLowerCase().includes(q.toLowerCase())))
  useEffect(() => setPage(0), [sev, q, type])

  if (ev.isLoading) return <Loading />
  if (ev.error && !rows.length) return <ErrorBox error={ev.error} onRetry={() => ev.refetch()} />
  if (!filtered.length) return <EmptyState>No events match.</EmptyState>
  return (
    <>
      <TableContainer>
        <Table size="small">
          <TableHead>
            <TableRow>
              <TableCell>#</TableCell>
              <TableCell>Time</TableCell>
              <TableCell>Severity</TableCell>
              <TableCell>Type</TableCell>
              <TableCell>Asset</TableCell>
              <TableCell>Title</TableCell>
            </TableRow>
          </TableHead>
          <TableBody>
            {filtered.slice(page * 25, page * 25 + 25).map((e) => (
              <TableRow key={e.event_id} hover>
                <TableCell>{e.event_id}</TableCell>
                <TableCell sx={{ whiteSpace: 'nowrap' }}>{fmtTime(e.ts)}</TableCell>
                <TableCell>
                  <SeverityChip severity={e.severity} />
                </TableCell>
                <TableCell>{String(e.type ?? '').replace(/_/g, ' ')}</TableCell>
                <TableCell sx={{ fontWeight: 600 }}>{e.asset_id ?? '—'}</TableCell>
                <TableCell>{e.title}</TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </TableContainer>
      <TablePagination component="div" count={filtered.length} page={page} onPageChange={(_, p) => setPage(p)} rowsPerPage={25} rowsPerPageOptions={[25]} />
    </>
  )
}

function AlarmsTab({ sev, q, type, state }: { sev: string; q: string; type: string; state: string }) {
  useLive((s) => s.feedTick)
  const { canControl } = usePermissions()
  const qc = useQueryClient()
  const [page, setPage] = useState(0)
  const [toast, setToast] = useState<string | null>(null)
  const al = useQuery({
    queryKey: ['alarms-all', state],
    queryFn: async () => asItems<Rec>(await get('/alarms', { state, limit: 1000 })),
    refetchInterval: 5000,
  })
  const ack = useMutation({
    mutationFn: (id: number | string) => post(`/alarms/${id}/ack`),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['alarms-all'] }),
    onError: (e) => setToast(errMsg(e)),
  })
  const rows = useMemo(() => {
    const base = mergeById(al.data ?? [], getLiveAlarms().filter((a) => state === 'all' || a.state === state || (state === 'active' && !a.cleared_at)), 'alarm_id')
    return base
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [al.data, useLive.getState().feedTick, state])
  const filtered = rows.filter((a) => (!sev || a.severity === sev) && (!type || a.type === type) && (!q || `${a.asset_id} ${a.message}`.toLowerCase().includes(q.toLowerCase())))
  useEffect(() => setPage(0), [sev, q, type, state])

  return (
    <>
      {al.isLoading ? (
        <Loading />
      ) : al.error && !rows.length ? (
        <ErrorBox error={al.error} onRetry={() => al.refetch()} />
      ) : !filtered.length ? (
        <EmptyState>No alarms match.</EmptyState>
      ) : (
        <>
          <TableContainer>
            <Table size="small">
              <TableHead>
                <TableRow>
                  <TableCell>#</TableCell>
                  <TableCell>Raised</TableCell>
                  <TableCell>Severity</TableCell>
                  <TableCell>Type</TableCell>
                  <TableCell>Asset</TableCell>
                  <TableCell>Value / limit</TableCell>
                  <TableCell>Message</TableCell>
                  <TableCell>State</TableCell>
                  <TableCell align="right" />
                </TableRow>
              </TableHead>
              <TableBody>
                {filtered.slice(page * 25, page * 25 + 25).map((a) => (
                  <TableRow key={a.alarm_id} hover>
                    <TableCell>{a.alarm_id}</TableCell>
                    <TableCell sx={{ whiteSpace: 'nowrap' }}>{fmtTime(a.raised_at)}</TableCell>
                    <TableCell>
                      <SeverityChip severity={a.severity} />
                    </TableCell>
                    <TableCell>{String(a.type ?? '').replace(/_/g, ' ')}</TableCell>
                    <TableCell sx={{ fontWeight: 600 }}>{a.asset_id}</TableCell>
                    <TableCell sx={{ fontVariantNumeric: 'tabular-nums' }}>
                      {typeof a.value === 'number' ? a.value.toFixed(2) : '—'} / {a.threshold ?? '—'} {a.unit ?? ''}
                    </TableCell>
                    <TableCell sx={{ maxWidth: 320 }}>
                      <Typography variant="body2" noWrap title={a.message}>
                        {a.message}
                      </Typography>
                    </TableCell>
                    <TableCell>
                      <StateChip state={a.state} />
                      {a.acked && <Chip size="small" label="acked" sx={{ ml: 0.5 }} variant="outlined" />}
                    </TableCell>
                    <TableCell align="right">
                      <Button size="small" disabled={!canControl || a.acked || a.state === 'cleared' || ack.isPending} onClick={() => ack.mutate(a.alarm_id)}>
                        Acknowledge
                      </Button>
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </TableContainer>
          <TablePagination component="div" count={filtered.length} page={page} onPageChange={(_, p) => setPage(p)} rowsPerPage={25} rowsPerPageOptions={[25]} />
        </>
      )}
      <Snackbar open={!!toast} autoHideDuration={5000} onClose={() => setToast(null)} anchorOrigin={{ vertical: 'bottom', horizontal: 'center' }}>
        <Alert severity="error" variant="filled" onClose={() => setToast(null)}>
          {toast}
        </Alert>
      </Snackbar>
    </>
  )
}

export default function Events() {
  const [tab, setTab] = useState(0)
  const [sev, setSev] = useState('')
  const [type, setType] = useState('')
  const [q, setQ] = useState('')
  const [state, setState] = useState('active')
  const connected = useLive((s) => s.connected)

  const types = tab === 0
    ? ['scenario_started', 'scenario_stopped', 'switching', 'outage_started', 'outage_restored', 'equipment_fault', 'comm_failure', 'comm_restored', 'overload_started', 'overload_cleared', 'sim_state', 'history_job']
    : ['overload', 'overvoltage', 'undervoltage', 'frequency_deviation', 'power_factor', 'comm_failure', 'feeder_outage', 'transformer_failure', 'abnormal_losses', 'high_temperature']

  return (
    <>
      <PageHeader
        title="Events & alarms"
        subtitle="Everything the simulator emits to the main application on discom/events and discom/alarms. The list refreshes every few seconds; frames pushed on the WebSocket are merged immediately when the backend sends them."
        actions={<Chip size="small" variant="outlined" label={connected ? 'Auto-refresh every 5–6 s · WebSocket connected' : 'Auto-refresh every 5–6 s · WebSocket offline'} />}
      />
      <Tabs value={tab} onChange={(_, v) => { setTab(v); setType('') }} sx={{ mb: 2, borderBottom: 1, borderColor: 'divider' }}>
        <Tab label="Events" />
        <Tab label="Alarms" />
      </Tabs>
      <Box className="flex flex-wrap items-center gap-2" sx={{ mb: 2 }}>
        <FormControl size="small" sx={{ minWidth: 130 }}>
          <InputLabel>Severity</InputLabel>
          <Select label="Severity" value={sev} onChange={(e) => setSev(e.target.value)}>
            <MenuItem value="">All</MenuItem>
            {SEVERITIES.map((s) => (
              <MenuItem key={s} value={s} sx={{ textTransform: 'capitalize' }}>
                {s}
              </MenuItem>
            ))}
          </Select>
        </FormControl>
        <FormControl size="small" sx={{ minWidth: 190 }}>
          <InputLabel>Type</InputLabel>
          <Select label="Type" value={type} onChange={(e) => setType(e.target.value)}>
            <MenuItem value="">All</MenuItem>
            {types.map((t) => (
              <MenuItem key={t} value={t}>
                {t.replace(/_/g, ' ')}
              </MenuItem>
            ))}
          </Select>
        </FormControl>
        {tab === 1 && (
          <FormControl size="small" sx={{ minWidth: 130 }}>
            <InputLabel>State</InputLabel>
            <Select label="State" value={state} onChange={(e) => setState(e.target.value)}>
              <MenuItem value="active">Active</MenuItem>
              <MenuItem value="cleared">Cleared</MenuItem>
              <MenuItem value="all">All</MenuItem>
            </Select>
          </FormControl>
        )}
        <TextField size="small" label="Search asset / text" value={q} onChange={(e) => setQ(e.target.value)} sx={{ minWidth: 220 }} />
      </Box>
      <Section pad={false}>{tab === 0 ? <EventsTab sev={sev} q={q} type={type} /> : <AlarmsTab sev={sev} q={q} type={type} state={state} />}</Section>
    </>
  )
}
