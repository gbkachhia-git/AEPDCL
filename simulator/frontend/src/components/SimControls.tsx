import { useState } from 'react'
import { Alert, Box, Button, ButtonGroup, MenuItem, Select, Snackbar, Typography } from '@mui/material'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import PlayArrowIcon from '@mui/icons-material/PlayArrow'
import PauseIcon from '@mui/icons-material/Pause'
import StopIcon from '@mui/icons-material/Stop'
import { errMsg, post } from '../api/client'
import { useSimStatus } from '../api/hooks'
import { usePermissions } from '../store/auth'

const SPEEDS = [0.5, 1, 5, 15, 60, 300, 900, 3600]

/** Start / pause / resume / stop + speed factor. Controls are disabled for read-only users. */
export function SimControls({ compact }: { compact?: boolean }) {
  const { data } = useSimStatus()
  const { canControl } = usePermissions()
  const qc = useQueryClient()
  const [err, setErr] = useState<string | null>(null)
  const state = data?.state ?? 'stopped'

  const act = useMutation({
    mutationFn: (path: string) => post(path),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['sim-status'] }),
    onError: (e) => setErr(errMsg(e)),
  })
  const speed = useMutation({
    mutationFn: (factor: number) => post('/sim/speed', { factor }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['sim-status'] }),
    onError: (e) => setErr(errMsg(e)),
  })
  const stopPlayback = useMutation({
    mutationFn: () => post('/history/playback/stop'),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['sim-status'] }),
    onError: (e) => setErr(errMsg(e)),
  })
  const busy = act.isPending || speed.isPending || stopPlayback.isPending
  const currentSpeed = data?.speed ?? 1
  const speedOptions = SPEEDS.includes(currentSpeed) ? SPEEDS : [...SPEEDS, currentSpeed].sort((a, b) => a - b)

  if (state === 'playback') {
    const pb = data?.playback
    const pct = pb?.steps_total ? Math.round(((pb.steps_done ?? 0) / pb.steps_total) * 100) : null
    return (
      <Box className="flex flex-wrap items-center gap-2">
        <Typography variant="body2" color="text.secondary">
          History playback running{pct !== null ? ` · ${pct} %` : ''} — live simulation is suspended
        </Typography>
        <Button size={compact ? 'small' : 'medium'} variant="outlined" color="error" startIcon={<StopIcon />} disabled={!canControl || busy} onClick={() => stopPlayback.mutate()}>
          Stop playback
        </Button>
        <Snackbar open={!!err} autoHideDuration={6000} onClose={() => setErr(null)} anchorOrigin={{ vertical: 'bottom', horizontal: 'center' }}>
          <Alert severity="error" onClose={() => setErr(null)} variant="filled">
            {err}
          </Alert>
        </Snackbar>
      </Box>
    )
  }

  return (
    <Box className="flex flex-wrap items-center gap-2">
      <ButtonGroup size={compact ? 'small' : 'medium'} disabled={!canControl || busy}>
        {state === 'running' ? (
          <Button startIcon={<PauseIcon />} onClick={() => act.mutate('/sim/pause')}>
            Pause
          </Button>
        ) : state === 'paused' ? (
          <Button startIcon={<PlayArrowIcon />} color="success" variant="contained" onClick={() => act.mutate('/sim/resume')}>
            Resume
          </Button>
        ) : (
          <Button startIcon={<PlayArrowIcon />} color="success" variant="contained" onClick={() => act.mutate('/sim/start')}>
            Start
          </Button>
        )}
        <Button startIcon={<StopIcon />} color="error" disabled={state === 'stopped' || !canControl || busy} onClick={() => act.mutate('/sim/stop')}>
          Stop
        </Button>
      </ButtonGroup>
      <Box className="flex items-center gap-1">
        <Typography variant="caption" color="text.secondary">
          Speed
        </Typography>
        <Select
          size="small"
          value={currentSpeed}
          disabled={!canControl || busy}
          onChange={(e) => speed.mutate(Number(e.target.value))}
          sx={{ minWidth: 92, fontSize: 13 }}
        >
          {speedOptions.map((s) => (
            <MenuItem key={s} value={s}>
              {s}×
            </MenuItem>
          ))}
        </Select>
      </Box>
      <Snackbar open={!!err} autoHideDuration={6000} onClose={() => setErr(null)} anchorOrigin={{ vertical: 'bottom', horizontal: 'center' }}>
        <Alert severity="error" onClose={() => setErr(null)} variant="filled">
          {err}
        </Alert>
      </Snackbar>
    </Box>
  )
}
