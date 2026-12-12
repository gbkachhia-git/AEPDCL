import { useMemo, useState } from 'react'
import {
  Alert,
  Box,
  Button,
  Chip,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  Table,
  TableBody,
  TableCell,
  TableContainer,
  TableHead,
  TablePagination,
  TableRow,
  TextField,
  Typography,
} from '@mui/material'
import CheckCircleOutlineIcon from '@mui/icons-material/CheckCircleOutline'
import HighlightOffIcon from '@mui/icons-material/HighlightOff'
import WarningAmberIcon from '@mui/icons-material/WarningAmber'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { errBody, errMsg, get, post, type Rec } from '../api/client'
import { useAuth, usePermissions } from '../store/auth'
import { AssetPicker } from '../components/AssetPicker'
import { EmptyState, ErrorBox, LevelChip, Loading, Mono, PageHeader, Section, StateChip } from '../components/common'
import { asItems, fmtTime } from '../lib/format'
import { switchStateColor } from '../lib/colors'

interface CmdResult {
  command_id?: string
  status?: string
  asset_id?: string
  new_state?: string
  reasons?: string[]
  validation?: Array<{ rule: string; passed: boolean; message?: string; level?: string }>
  affected_assets?: string[]
  restored_assets?: string[]
  de_energized_assets?: string[]
  executed_at?: string
}

function IdList({ label, ids, color }: { label: string; ids?: string[]; color?: string }) {
  if (!ids?.length) return null
  return (
    <Box sx={{ mt: 1 }}>
      <Typography variant="caption" color="text.secondary">
        {label} ({ids.length})
      </Typography>
      <Box className="flex flex-wrap gap-1" sx={{ mt: 0.5, maxHeight: 96, overflow: 'auto' }}>
        {ids.map((i) => (
          <Chip key={i} size="small" label={i} sx={{ height: 20, fontSize: 11, borderColor: color }} variant="outlined" />
        ))}
      </Box>
    </Box>
  )
}

function ResultPanel({ r }: { r: CmdResult }) {
  const ok = r.status === 'executed'
  const sim = r.status === 'simulated'
  return (
    <Box sx={{ mt: 2, border: 1, borderColor: 'divider', borderRadius: 1, p: 1.5 }}>
      <Box className="flex flex-wrap items-center gap-2">
        <StateChip state={r.status} />
        {r.new_state && (
          <Typography variant="body2">
            new state: <b style={{ color: switchStateColor(r.new_state) }}>{r.new_state}</b>
          </Typography>
        )}
        {r.command_id && (
          <Typography variant="caption" color="text.secondary">
            <Mono>{r.command_id}</Mono>
          </Typography>
        )}
      </Box>
      {sim && (
        <Typography variant="caption" color="text.secondary" component="div" sx={{ mt: 0.5 }}>
          Dry run — nothing was changed.
        </Typography>
      )}
      {!!r.reasons?.length && (
        <Alert severity={ok ? 'info' : 'error'} sx={{ mt: 1 }}>
          {r.reasons.map((x, i) => (
            <div key={i}>{x}</div>
          ))}
        </Alert>
      )}
      {!!r.validation?.length && (
        <Table size="small" sx={{ mt: 1 }}>
          <TableBody>
            {r.validation.map((v, i) => (
              <TableRow key={i}>
                <TableCell sx={{ width: 32, px: 1 }}>
                  {v.passed ? (
                    v.level === 'warning' ? <WarningAmberIcon fontSize="small" color="warning" /> : <CheckCircleOutlineIcon fontSize="small" color="success" />
                  ) : (
                    <HighlightOffIcon fontSize="small" color="error" />
                  )}
                </TableCell>
                <TableCell>
                  <Mono>{v.rule}</Mono>
                </TableCell>
                <TableCell>{v.message}</TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      )}
      <IdList label="Affected assets" ids={r.affected_assets} />
      <IdList label="Restored assets" ids={r.restored_assets} color="#2e9e5b" />
      <IdList label="De-energised assets" ids={r.de_energized_assets} color="#d64545" />
    </Box>
  )
}

function CommandDialog({ asset, action, onClose }: { asset: Rec; action: 'open' | 'close'; onClose: () => void }) {
  const user = useAuth((s) => s.user)
  const qc = useQueryClient()
  const [requestedBy, setRequestedBy] = useState(user?.username ?? '')
  const [reason, setReason] = useState('')
  const [result, setResult] = useState<CmdResult | null>(null)
  const [err, setErr] = useState<string | null>(null)

  const run = useMutation({
    mutationFn: (dry: boolean) =>
      post('/switching/command', { asset_id: asset.asset_id, action, requested_by: requestedBy || user?.username, reason: reason || undefined, dry_run: dry }),
    onSuccess: (r: CmdResult, dry) => {
      setErr(null)
      setResult(r)
      if (!dry) {
        qc.invalidateQueries({ queryKey: ['switches'] })
        qc.invalidateQueries({ queryKey: ['switch-log'] })
        qc.invalidateQueries({ queryKey: ['switches-map'] })
      }
    },
    onError: (e) => {
      // a rejection normally comes back as a structured body; show its validation too
      const b = errBody(e)
      if (b && (b.validation || b.status || b.reasons)) {
        setResult(b as CmdResult)
        setErr(null)
      } else if (b?.detail && typeof b.detail === 'object' && (b.detail.validation || b.detail.status)) {
        setResult(b.detail as CmdResult)
        setErr(null)
      } else {
        setResult(null)
        setErr(errMsg(e))
      }
      qc.invalidateQueries({ queryKey: ['switch-log'] })
    },
  })

  const done = result?.status === 'executed'
  return (
    <Dialog open onClose={run.isPending ? undefined : onClose} maxWidth="sm" fullWidth>
      <DialogTitle>
        {action === 'open' ? 'Open' : 'Close'} {asset.asset_id}
        <Typography variant="body2" color="text.secondary">
          {asset.name} · {String(asset.asset_type ?? '').replace(/_/g, ' ')} · currently <b>{asset.state}</b>
        </Typography>
      </DialogTitle>
      <DialogContent dividers>
        <Box sx={{ display: 'grid', gap: 2, pt: 0.5 }}>
          <TextField size="small" label="Requested by" value={requestedBy} onChange={(e) => setRequestedBy(e.target.value)} disabled={done} />
          <TextField size="small" label="Reason" value={reason} onChange={(e) => setReason(e.target.value)} disabled={done} multiline minRows={2} />
        </Box>
        {err && (
          <Alert severity="error" sx={{ mt: 2 }}>
            {err}
          </Alert>
        )}
        {result && <ResultPanel r={result} />}
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose}>{done ? 'Close' : 'Cancel'}</Button>
        {!done && (
          <>
            <Button variant="outlined" disabled={run.isPending} onClick={() => run.mutate(true)}>
              Validate (dry run)
            </Button>
            <Button variant="contained" color={action === 'open' ? 'error' : 'success'} disabled={run.isPending} onClick={() => run.mutate(false)}>
              {run.isPending ? 'Sending…' : `Execute ${action}`}
            </Button>
          </>
        )}
      </DialogActions>
    </Dialog>
  )
}

export default function Switching() {
  const { canControl } = usePermissions()
  const [substation, setSubstation] = useState<string | null>(null)
  const [feeder, setFeeder] = useState<string | null>(null)
  const [cmd, setCmd] = useState<{ asset: Rec; action: 'open' | 'close' } | null>(null)
  const [page, setPage] = useState(0)
  const [rows, setRows] = useState(25)

  const sw = useQuery({
    queryKey: ['switches', substation, feeder],
    queryFn: async () => asItems<Rec>(await get('/switching/switches', { substation_id: substation || undefined, feeder_id: feeder || undefined, limit: 1000 })),
    refetchInterval: 4000,
  })
  const alt = useQuery({
    queryKey: ['alt-paths', feeder],
    queryFn: async () => ((await get('/switching/alternate-paths', { feeder_id: feeder }))?.paths ?? []) as Rec[],
    enabled: !!feeder,
  })
  const log = useQuery({ queryKey: ['switch-log'], queryFn: async () => asItems<Rec>(await get('/switching/log', { limit: 50 })), refetchInterval: 5000 })

  const list = sw.data ?? []
  const view = useMemo(() => list.slice(page * rows, page * rows + rows), [list, page, rows])
  const openCount = list.filter((s) => s.state === 'open').length

  return (
    <>
      <PageHeader
        title="Switching"
        subtitle="Operate breakers, isolators and switches. Every operation is validated against connectivity and safety rules before it is applied, and published to the main application as an event."
      />
      {!canControl && (
        <Alert severity="info" sx={{ mb: 2 }}>
          Read-only access: switching commands are disabled for sim_viewer.
        </Alert>
      )}

      <Box className="grid gap-3 md:grid-cols-2" sx={{ mb: 2 }}>
        <AssetPicker
          label="Filter by substation"
          types={['substation']}
          value={substation}
          onChange={(id) => {
            setSubstation(id)
            setFeeder(null)
            setPage(0)
          }}
        />
        <AssetPicker
          label="Filter by feeder"
          types={['feeder']}
          value={feeder}
          extraParams={substation ? { substation_id: substation } : undefined}
          onChange={(id) => {
            setFeeder(id)
            setPage(0)
          }}
        />
      </Box>

      <Section title={`Switchable assets (${list.length}) · ${openCount} open`} pad={false} sx={{ mb: 3 }}>
        {sw.error ? (
          <Box sx={{ p: 2 }}>
            <ErrorBox error={sw.error} onRetry={() => sw.refetch()} />
          </Box>
        ) : sw.isLoading ? (
          <Loading />
        ) : list.length === 0 ? (
          <EmptyState>No switchable assets match the filter.</EmptyState>
        ) : (
          <>
            <TableContainer>
              <Table size="small">
                <TableHead>
                  <TableRow>
                    <TableCell>Asset</TableCell>
                    <TableCell>Name</TableCell>
                    <TableCell>Type</TableCell>
                    <TableCell>Feeder</TableCell>
                    <TableCell>State</TableCell>
                    <TableCell>Role</TableCell>
                    <TableCell align="right">Operate</TableCell>
                  </TableRow>
                </TableHead>
                <TableBody>
                  {view.map((s) => {
                    const next = s.state === 'closed' ? 'open' : 'close'
                    const tie = s.normally_open || /TIE/i.test(String(s.asset_id))
                    return (
                      <TableRow key={s.asset_id} hover>
                        <TableCell sx={{ fontWeight: 600 }}>{s.asset_id}</TableCell>
                        <TableCell>{s.name}</TableCell>
                        <TableCell>{String(s.asset_type ?? s.type ?? '').replace(/_/g, ' ')}</TableCell>
                        <TableCell>{s.feeder_id ?? '—'}</TableCell>
                        <TableCell>
                          <LevelChip level={s.state === 'closed' ? 'normal' : s.state === 'open' ? 'critical' : 'nocomm'} label={s.state ?? 'unknown'} />
                          {s.trip && <Chip size="small" color="error" label="tripped" sx={{ ml: 0.5 }} />}
                        </TableCell>
                        <TableCell>{tie ? <Chip size="small" variant="outlined" label="tie (NO)" /> : '—'}</TableCell>
                        <TableCell align="right">
                          <Button
                            size="small"
                            variant="outlined"
                            color={next === 'open' ? 'error' : 'success'}
                            disabled={!canControl || !s.state}
                            onClick={() => setCmd({ asset: s, action: next })}
                          >
                            {next === 'open' ? 'Open…' : 'Close…'}
                          </Button>
                        </TableCell>
                      </TableRow>
                    )
                  })}
                </TableBody>
              </Table>
            </TableContainer>
            <TablePagination
              component="div"
              count={list.length}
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

      <Box className="grid gap-3 xl:grid-cols-2">
        <Section title="Alternate supply paths" pad={!feeder || alt.isLoading || !!alt.error || !(alt.data?.length)}>
          {!feeder ? (
            <EmptyState>Select a feeder above to see tie switches that could restore or transfer its load.</EmptyState>
          ) : alt.isLoading ? (
            <Loading />
          ) : alt.error ? (
            <ErrorBox error={alt.error} />
          ) : !alt.data?.length ? (
            <EmptyState>No alternate path found for {feeder}.</EmptyState>
          ) : (
            <TableContainer>
              <Table size="small">
                <TableHead>
                  <TableRow>
                    <TableCell>Tie switch</TableCell>
                    <TableCell>Alternate source</TableCell>
                    <TableCell align="right">Neighbour loading</TableCell>
                    <TableCell align="right">Spare capacity</TableCell>
                    <TableCell align="right">Restorable load</TableCell>
                    <TableCell>Assessment</TableCell>
                    <TableCell align="right" />
                  </TableRow>
                </TableHead>
                <TableBody>
                  {alt.data.map((a, i) => {
                    const tieId = a.tie_switch_id
                    const canClose = a.tie_state === 'open'
                    return (
                      <TableRow key={`${tieId}-${i}`} hover>
                        <TableCell sx={{ fontWeight: 600 }}>
                          {tieId}
                          <Typography variant="caption" color="text.secondary" component="div">
                            {a.tie_state}
                          </Typography>
                        </TableCell>
                        <TableCell>
                          {a.neighbour_feeder_id}
                          <Typography variant="caption" color="text.secondary" component="div">
                            {a.neighbour_substation_id} · {a.neighbour_energised ? 'energised' : 'de-energised'}
                          </Typography>
                        </TableCell>
                        <TableCell align="right" sx={{ fontVariantNumeric: 'tabular-nums' }}>
                          {typeof a.neighbour_loading_pct === 'number' ? `${a.neighbour_loading_pct.toFixed(1)} %` : '—'}
                        </TableCell>
                        <TableCell align="right" sx={{ fontVariantNumeric: 'tabular-nums' }}>
                          {typeof a.spare_capacity_kva === 'number' ? `${a.spare_capacity_kva.toFixed(0)} kVA` : '—'}
                        </TableCell>
                        <TableCell align="right" sx={{ fontVariantNumeric: 'tabular-nums' }}>
                          {typeof a.restorable_load_kva === 'number' ? `${a.restorable_load_kva.toFixed(0)} kVA` : '—'}
                          <Typography variant="caption" color="text.secondary" component="div">
                            {(a.restorable_dts ?? []).length} DT(s)
                          </Typography>
                        </TableCell>
                        <TableCell>
                          <LevelChip level={a.would_overload ? 'critical' : a.feasible ? 'normal' : 'high'} label={a.would_overload ? 'would overload' : a.feasible ? 'feasible' : 'not feasible'} />
                          {a.notes && (
                            <Typography variant="caption" color="text.secondary" component="div">
                              {a.notes}
                            </Typography>
                          )}
                        </TableCell>
                        <TableCell align="right">
                          <Button size="small" variant="outlined" disabled={!canControl || !tieId || !canClose} onClick={() => setCmd({ asset: { asset_id: tieId, name: 'Tie switch to ' + a.neighbour_feeder_id, asset_type: 'switch', state: a.tie_state }, action: 'close' })}>
                            Close tie…
                          </Button>
                        </TableCell>
                      </TableRow>
                    )
                  })}
                </TableBody>
              </Table>
            </TableContainer>
          )}
        </Section>

        <Section title="Switching log" pad={false}>
          {log.isLoading ? (
            <Loading />
          ) : log.error ? (
            <Box sx={{ p: 2 }}>
              <ErrorBox error={log.error} />
            </Box>
          ) : !log.data?.length ? (
            <EmptyState>No switching operations recorded yet.</EmptyState>
          ) : (
            <TableContainer sx={{ maxHeight: 380 }}>
              <Table size="small" stickyHeader>
                <TableHead>
                  <TableRow>
                    <TableCell>Time</TableCell>
                    <TableCell>Asset</TableCell>
                    <TableCell>Action</TableCell>
                    <TableCell>Status</TableCell>
                    <TableCell>By</TableCell>
                    <TableCell>Reason</TableCell>
                  </TableRow>
                </TableHead>
                <TableBody>
                  {log.data.map((l, i) => (
                    <TableRow key={l.command_id ?? i} hover>
                      <TableCell sx={{ whiteSpace: 'nowrap' }}>{fmtTime(l.executed_at ?? l.ts, false)}</TableCell>
                      <TableCell sx={{ fontWeight: 600 }}>{l.asset_id}</TableCell>
                      <TableCell>{l.action}</TableCell>
                      <TableCell>
                        <StateChip state={l.status} />
                      </TableCell>
                      <TableCell>{l.requested_by ?? '—'}</TableCell>
                      <TableCell sx={{ maxWidth: 220 }}>
                        <Typography variant="caption" noWrap component="div" title={[...(l.result?.reasons ?? []), l.reason].filter(Boolean).join('; ')}>
                          {[...(l.result?.reasons ?? []), l.reason].filter(Boolean).join('; ') || '—'}
                        </Typography>
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </TableContainer>
          )}
        </Section>
      </Box>

      {cmd && <CommandDialog asset={cmd.asset} action={cmd.action} onClose={() => setCmd(null)} />}
    </>
  )
}
