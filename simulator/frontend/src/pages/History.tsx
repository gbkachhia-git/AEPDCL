import { useEffect, useState } from 'react'
import { Alert, Box, Button, FormControl, InputLabel, LinearProgress, MenuItem, Select, Slider, Snackbar, TextField, Typography } from '@mui/material'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { errMsg, get, post } from '../api/client'
import { usePermissions } from '../store/auth'
import { ConfirmDialog, ErrorBox, KeyValueGrid, Loading, PageHeader, Section, StateChip } from '../components/common'
import { useSimStatus } from '../api/hooks'
import { fmtInt, fmtTime, fromLocalInput, toLocalInput } from '../lib/format'

const JOB_KEY = 'sim-portal-history-job'
const loadJob = () => {
  try {
    return sessionStorage.getItem(JOB_KEY)
  } catch {
    return null
  }
}
const saveJob = (id: string | null) => {
  try {
    if (id) sessionStorage.setItem(JOB_KEY, id)
    else sessionStorage.removeItem(JOB_KEY)
  } catch {
    /* ignore */
  }
}

const isFinished = (s?: string) => ['done', 'completed', 'finished', 'failed', 'error', 'cancelled'].includes(String(s))

function Generate() {
  const { canControl } = usePermissions()
  const qc = useQueryClient()
  const [days, setDays] = useState(7)
  const [res, setRes] = useState(15)
  const [meters, setMeters] = useState('hourly')
  const [seed, setSeed] = useState('')
  const [jobId, setJobId] = useState<string | null>(loadJob())
  const [err, setErr] = useState<string | null>(null)
  const [confirmGen, setConfirmGen] = useState(false)

  const job = useQuery({
    queryKey: ['history-job', jobId],
    queryFn: () => get(`/history/jobs/${encodeURIComponent(jobId!)}`),
    enabled: !!jobId,
    refetchInterval: (q) => (isFinished(q.state.data?.state) ? false : 1000),
  })

  useEffect(() => {
    if (job.data && isFinished(job.data.state)) qc.invalidateQueries({ queryKey: ['history-coverage'] })
  }, [job.data, qc])

  const gen = useMutation({
    mutationFn: () => post('/history/generate', { days, resolution_min: res, include_meters: meters, ...(seed !== '' ? { seed: Number(seed) } : {}) }),
    onSuccess: (r) => {
      setErr(null)
      setConfirmGen(false)
      setJobId(r.job_id)
      saveJob(r.job_id)
      qc.invalidateQueries({ queryKey: ['sim-status'] })
    },
    onError: (e) => {
      setConfirmGen(false)
      setErr(errMsg(e))
    },
  })

  const j = job.data
  const running = !!jobId && j && !isFinished(j.state)
  const pct = typeof j?.progress_pct === 'number' ? j.progress_pct : null

  return (
    <Section title="Generate historical data">
      <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>
        Creates telemetry history that follows realistic daily, weekly and seasonal load profiles (including a few past incidents), ending at the current simulator time. Stored in the simulator database and served through{' '}
        <code>/telemetry/history</code> and the bulk export endpoint used for backfilling the main application.
      </Typography>
      {err && (
        <Alert severity="error" sx={{ mb: 2 }}>
          {err}
        </Alert>
      )}
      <Box className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4" sx={{ mb: 2 }}>
        <FormControl size="small">
          <InputLabel>Period</InputLabel>
          <Select label="Period" value={days} onChange={(e) => setDays(Number(e.target.value))}>
            {[1, 7, 30, 90].map((d) => (
              <MenuItem key={d} value={d}>
                Last {d} day{d > 1 ? 's' : ''}
              </MenuItem>
            ))}
          </Select>
        </FormControl>
        <FormControl size="small">
          <InputLabel>Resolution</InputLabel>
          <Select label="Resolution" value={res} onChange={(e) => setRes(Number(e.target.value))}>
            {[5, 15, 30, 60].map((d) => (
              <MenuItem key={d} value={d}>
                {d} minutes
              </MenuItem>
            ))}
          </Select>
        </FormControl>
        <FormControl size="small">
          <InputLabel>Smart-meter data</InputLabel>
          <Select label="Smart-meter data" value={meters} onChange={(e) => setMeters(e.target.value)}>
            <MenuItem value="hourly">Hourly intervals</MenuItem>
            <MenuItem value="daily">Daily totals</MenuItem>
            <MenuItem value="none">Not included</MenuItem>
          </Select>
        </FormControl>
        <TextField size="small" label="Seed (optional)" type="number" value={seed} onChange={(e) => setSeed(e.target.value)} />
      </Box>
      <Button variant="contained" disabled={!canControl || gen.isPending || !!running} onClick={() => setConfirmGen(true)}>
        {gen.isPending ? 'Submitting…' : running ? 'Generating…' : 'Generate history'}
      </Button>
      {!canControl && (
        <Typography variant="caption" color="text.secondary" sx={{ ml: 2 }}>
          Read-only access
        </Typography>
      )}

      <ConfirmDialog
        open={confirmGen}
        danger
        busy={gen.isPending}
        title="Replace stored history?"
        confirmLabel="Generate"
        onCancel={() => setConfirmGen(false)}
        onConfirm={() => gen.mutate()}
        body={
          <>
            Generating <b>{days} day{days > 1 ? 's' : ''}</b> of history <b>replaces all existing history, events, alarms and outage records</b> and stops the simulator while the job runs (it returns to its previous state afterwards). Other applications backfilling from this simulator will see the new data.
          </>
        }
      />
      {jobId && (
        <Box sx={{ mt: 3 }}>
          {job.isLoading ? (
            <Loading />
          ) : job.error ? (
            <ErrorBox error={job.error} />
          ) : (
            <>
              <Box className="flex items-center gap-2" sx={{ mb: 1 }}>
                <Typography variant="subtitle2">Job {jobId}</Typography>
                <StateChip state={j?.state} />
                {pct !== null && <Typography variant="body2">{pct.toFixed(0)} %</Typography>}
                <Typography variant="caption" color="text.secondary">
                  {fmtInt(j?.rows_written)} rows written
                </Typography>
              </Box>
              <LinearProgress variant={pct === null ? 'indeterminate' : 'determinate'} value={pct ?? 0} color={String(j?.state) === 'failed' ? 'error' : 'primary'} sx={{ height: 8, borderRadius: 4 }} />
              {j?.error && (
                <Alert severity="error" sx={{ mt: 1 }}>
                  {String(j.error)}
                </Alert>
              )}
              {isFinished(j?.state) && (
                <Button size="small" sx={{ mt: 1 }} onClick={() => { setJobId(null); saveJob(null) }}>
                  Dismiss
                </Button>
              )}
            </>
          )}
        </Box>
      )}
    </Section>
  )
}

function Coverage() {
  const q = useQuery({ queryKey: ['history-coverage'], queryFn: () => get('/history/coverage'), refetchInterval: 10000 })
  return (
    <Section title="Stored history coverage">
      {q.isLoading ? (
        <Loading />
      ) : q.error ? (
        <ErrorBox error={q.error} onRetry={() => q.refetch()} />
      ) : !q.data?.from ? (
        <Typography variant="body2" color="text.secondary">
          No history stored yet.
        </Typography>
      ) : (
        <KeyValueGrid cols={3} data={{ from: fmtTime(q.data.from), to: fmtTime(q.data.to), rows: fmtInt(q.data.rows) }} />
      )}
    </Section>
  )
}

function Playback() {
  const { canControl } = usePermissions()
  const cov = useQuery({ queryKey: ['history-coverage'], queryFn: () => get('/history/coverage') })
  const [from, setFrom] = useState('')
  const [to, setTo] = useState('')
  const [speed, setSpeed] = useState(15)
  const qc = useQueryClient()
  const { data: st } = useSimStatus(2000)
  const playing = st?.state === 'playback'
  const pb = st?.playback
  const [toast, setToast] = useState<{ sev: 'success' | 'error'; msg: string } | null>(null)

  useEffect(() => {
    // default window: the last 6 h of stored history (also the backend's default)
    if (cov.data?.to && !to) setTo(toLocalInput(cov.data.to))
    if (cov.data?.from && cov.data?.to && !from) {
      const start = Math.max(new Date(cov.data.from).getTime(), new Date(cov.data.to).getTime() - 6 * 3600e3)
      setFrom(toLocalInput(new Date(start).toISOString()))
    }
  }, [cov.data, from, to])

  const start = useMutation({
    mutationFn: () => post('/history/playback', { from: fromLocalInput(from), to: fromLocalInput(to), speed_minutes_per_minute: speed }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['sim-status'] })
      setToast({ sev: 'success', msg: `Playback started at ${speed} historical min per real min` })
    },
    onError: (e) => setToast({ sev: 'error', msg: errMsg(e) }),
  })
  const stop = useMutation({
    mutationFn: () => post('/history/playback/stop'),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['sim-status'] })
      setToast({ sev: 'success', msg: 'Playback stopped' })
    },
    onError: (e) => setToast({ sev: 'error', msg: errMsg(e) }),
  })

  const invalid = !from || !to || new Date(from) >= new Date(to)
  return (
    <Section title="Accelerated playback">
      <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>
        Replays stored history as live MQTT/WebSocket messages (message timestamps stay historical), so the main application can be demonstrated against past days. One real minute can represent many historical minutes.
      </Typography>
      <Box className="grid gap-3 sm:grid-cols-2" sx={{ mb: 2 }}>
        <TextField size="small" label="From" type="datetime-local" InputLabelProps={{ shrink: true }} value={from} onChange={(e) => setFrom(e.target.value)} />
        <TextField size="small" label="To" type="datetime-local" InputLabelProps={{ shrink: true }} value={to} onChange={(e) => setTo(e.target.value)} error={!!from && !!to && invalid} helperText={!!from && !!to && invalid ? '"To" must be after "From"' : undefined} />
      </Box>
      <Typography variant="caption" color="text.secondary">
        Speed: {speed} historical minutes per real minute
      </Typography>
      <Slider
        value={speed}
        min={1}
        max={240}
        step={1}
        marks={[1, 15, 60, 120, 240].map((v) => ({ value: v, label: `${v}` }))}
        valueLabelDisplay="auto"
        onChange={(_, v) => setSpeed(v as number)}
        sx={{ maxWidth: 480, ml: 1 }}
      />
      <Box className="flex items-center gap-2" sx={{ mt: 1 }}>
        <Button variant="contained" disabled={!canControl || invalid || start.isPending || !cov.data?.from} onClick={() => start.mutate()}>
          {start.isPending ? 'Starting…' : 'Start playback'}
        </Button>
        <Button variant="outlined" color="error" disabled={!canControl || stop.isPending} onClick={() => stop.mutate()}>
          Stop playback
        </Button>
        {playing && <StateChip state="playback" />}
      </Box>
      {playing && pb && (
        <Box sx={{ mt: 2 }}>
          <Typography variant="caption" color="text.secondary">
            Replaying {fmtTime(pb.from, false)} → {fmtTime(pb.to, false)} · now at {fmtTime(pb.current_ts, false)}
          </Typography>
          <LinearProgress variant="determinate" value={pb.steps_total ? ((pb.steps_done ?? 0) / pb.steps_total) * 100 : 0} sx={{ height: 6, borderRadius: 3, mt: 0.5 }} />
        </Box>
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

export default function History() {
  return (
    <>
      <PageHeader title="Historical data" subtitle="Generate and replay historical telemetry for analytics, backfill and forecasting demonstrations." />
      <Box className="grid gap-3 xl:grid-cols-3">
        <Box className="xl:col-span-2 flex flex-col gap-3">
          <Generate />
          <Playback />
        </Box>
        <Box>
          <Coverage />
        </Box>
      </Box>
    </>
  )
}
