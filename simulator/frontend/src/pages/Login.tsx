import { useState, type FormEvent } from 'react'
import { Navigate, useLocation, useNavigate } from 'react-router-dom'
import { Alert, Box, Button, Card, CardContent, Chip, TextField, Typography } from '@mui/material'
import BoltIcon from '@mui/icons-material/Bolt'
import { errMsg, get, post } from '../api/client'
import { useAuth } from '../store/auth'

const DEMO = [
  { u: 'simadmin', r: 'Admin' },
  { u: 'simoperator', r: 'Operator' },
  { u: 'simviewer', r: 'Viewer' },
]

export default function Login() {
  const token = useAuth((s) => s.token)
  const setSession = useAuth((s) => s.setSession)
  const setUser = useAuth((s) => s.setUser)
  const nav = useNavigate()
  const loc = useLocation() as { state?: { from?: string } }
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  if (token) return <Navigate to={loc.state?.from ?? '/'} replace />

  async function submit(e: FormEvent) {
    e.preventDefault()
    setBusy(true)
    setError(null)
    try {
      const res = await post('/auth/login', { username: username.trim(), password })
      const tok: string = res.access_token
      setSession(tok, res.user ?? { username: username.trim(), role: 'sim_viewer' })
      if (!res.user) {
        try {
          const me = await get('/auth/me')
          setUser({ username: me.username ?? me.name ?? username.trim(), role: me.role })
        } catch {
          /* keep fallback */
        }
      }
      nav(loc.state?.from ?? '/', { replace: true })
    } catch (err) {
      setError(errMsg(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Box sx={{ minHeight: '100%', display: 'grid', placeItems: 'center', p: 2, bgcolor: 'background.default' }}>
      <Card sx={{ width: '100%', maxWidth: 400 }}>
        <CardContent sx={{ p: 3.5 }}>
          <Box className="flex items-center gap-2" sx={{ mb: 0.5 }}>
            <Box sx={{ width: 40, height: 40, borderRadius: 1.5, display: 'grid', placeItems: 'center', bgcolor: '#0f2a43' }}>
              <BoltIcon sx={{ color: '#f5b83d' }} />
            </Box>
            <Box>
              <Typography variant="h6" sx={{ lineHeight: 1.15 }}>
                DISCOM Grid Simulator
              </Typography>
              <Typography variant="caption" color="text.secondary">
                Simulator Portal · independent of the Grid Intelligence Platform
              </Typography>
            </Box>
          </Box>
          <Box component="form" onSubmit={submit} sx={{ mt: 3, display: 'grid', gap: 2 }}>
            {error && <Alert severity="error">{error}</Alert>}
            <TextField label="Username" value={username} onChange={(e) => setUsername(e.target.value)} autoFocus autoComplete="username" required />
            <TextField label="Password" type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="current-password" required />
            <Button type="submit" variant="contained" size="large" disabled={busy || !username || !password}>
              {busy ? 'Signing in…' : 'Sign in'}
            </Button>
          </Box>
          <Typography variant="caption" color="text.secondary" component="div" sx={{ mt: 3 }}>
            Demo accounts (password <b>Sim@12345</b>) — tap to fill:
          </Typography>
          <Box className="flex flex-wrap gap-1" sx={{ mt: 0.75 }}>
            {DEMO.map((d) => (
              <Chip key={d.u} size="small" clickable variant="outlined" label={`${d.u} · ${d.r}`} onClick={() => setUsername(d.u)} />
            ))}
          </Box>
          <Typography variant="caption" color="text.secondary" component="div" sx={{ mt: 2 }}>
            All network data is synthetic and does not represent real utility assets.
          </Typography>
        </CardContent>
      </Card>
    </Box>
  )
}
