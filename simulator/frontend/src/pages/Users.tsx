import { useState } from 'react'
import {
  Alert,
  Box,
  Button,
  FormControl,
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
} from '@mui/material'
import DeleteOutlineIcon from '@mui/icons-material/DeleteOutline'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { del, errMsg, get, patch, post, type Rec } from '../api/client'
import { useAuth } from '../store/auth'
import { ConfirmDialog, EmptyState, ErrorBox, LevelChip, Loading, PageHeader, Section } from '../components/common'
import { asItems } from '../lib/format'

const ROLES = [
  { v: 'sim_admin', l: 'Admin — everything' },
  { v: 'sim_operator', l: 'Operator — run, scenarios, switching, history' },
  { v: 'sim_viewer', l: 'Viewer — read only' },
]

export default function Users() {
  const qc = useQueryClient()
  const me = useAuth((s) => s.user)
  const q = useQuery({ queryKey: ['sim-users'], queryFn: async () => asItems<Rec>(await get('/admin/users')) })
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [role, setRole] = useState('sim_operator')
  const [remove, setRemove] = useState<Rec | null>(null)
  const [toast, setToast] = useState<{ sev: 'success' | 'error'; msg: string } | null>(null)

  const refresh = () => qc.invalidateQueries({ queryKey: ['sim-users'] })
  const create = useMutation({
    mutationFn: () => post('/admin/users', { username: username.trim(), password, role }),
    onSuccess: () => {
      setUsername('')
      setPassword('')
      refresh()
      setToast({ sev: 'success', msg: 'User created' })
    },
    onError: (e) => setToast({ sev: 'error', msg: errMsg(e) }),
  })
  const changeRole = useMutation({
    // the backend updates users with PATCH (docs/04 section 12)
    mutationFn: ({ id, r }: { id: string | number; r: string }) => patch(`/admin/users/${id}`, { role: r }),
    onSuccess: () => {
      refresh()
      setToast({ sev: 'success', msg: 'Role updated' })
    },
    onError: (e) => setToast({ sev: 'error', msg: errMsg(e) }),
  })
  const toggleActive = useMutation({
    mutationFn: ({ id, active }: { id: string | number; active: boolean }) => patch(`/admin/users/${id}`, { active }),
    onSuccess: (_, v) => {
      refresh()
      setToast({ sev: 'success', msg: v.active ? 'User enabled' : 'User disabled' })
    },
    onError: (e) => setToast({ sev: 'error', msg: errMsg(e) }),
  })
  const delUser = useMutation({
    mutationFn: (id: string | number) => del(`/admin/users/${id}`),
    onSuccess: () => {
      setRemove(null)
      refresh()
      setToast({ sev: 'success', msg: 'User deleted' })
    },
    onError: (e) => {
      setRemove(null)
      setToast({ sev: 'error', msg: errMsg(e) })
    },
  })

  const pwOk = password.length >= 8

  return (
    <>
      <PageHeader title="Portal users" subtitle="Accounts for the Simulator Portal. Roles control who can start the simulator, inject scenarios, operate switches and change configuration." />
      <Section title="Add user" sx={{ mb: 3 }}>
        <Box className="flex flex-wrap items-start gap-3">
          <TextField size="small" label="Username" value={username} onChange={(e) => setUsername(e.target.value)} />
          <TextField size="small" label="Password" type="password" value={password} onChange={(e) => setPassword(e.target.value)} error={!!password && !pwOk} helperText={password && !pwOk ? 'At least 8 characters' : ' '} />
          <FormControl size="small" sx={{ minWidth: 280 }}>
            <InputLabel>Role</InputLabel>
            <Select label="Role" value={role} onChange={(e) => setRole(e.target.value)}>
              {ROLES.map((r) => (
                <MenuItem key={r.v} value={r.v}>
                  {r.l}
                </MenuItem>
              ))}
            </Select>
          </FormControl>
          <Button variant="contained" sx={{ mt: 0.25 }} disabled={!username.trim() || !pwOk || create.isPending} onClick={() => create.mutate()}>
            {create.isPending ? 'Creating…' : 'Create user'}
          </Button>
        </Box>
      </Section>
      <Section title="Users" pad={false}>
        {q.isLoading ? (
          <Loading />
        ) : q.error ? (
          <Box sx={{ p: 2 }}>
            <ErrorBox error={q.error} onRetry={() => q.refetch()} />
          </Box>
        ) : !q.data?.length ? (
          <EmptyState>No users.</EmptyState>
        ) : (
          <TableContainer>
            <Table size="small">
              <TableHead>
                <TableRow>
                  <TableCell>Username</TableCell>
                  <TableCell>Role</TableCell>
                  <TableCell>Status</TableCell>
                  <TableCell align="right" />
                </TableRow>
              </TableHead>
              <TableBody>
                {q.data.map((u) => {
                  const self = u.username === me?.username
                  return (
                    <TableRow key={u.id ?? u.username} hover>
                      <TableCell sx={{ fontWeight: 600 }}>
                        {u.username}
                        {self ? ' (you)' : ''}
                      </TableCell>
                      <TableCell>
                        <Select size="small" variant="standard" value={u.role} disabled={self || changeRole.isPending} onChange={(e) => changeRole.mutate({ id: u.id ?? u.username, r: e.target.value })}>
                          {ROLES.map((r) => (
                            <MenuItem key={r.v} value={r.v}>
                              {r.v}
                            </MenuItem>
                          ))}
                        </Select>
                      </TableCell>
                      <TableCell>
                        <Box className="flex items-center gap-1">
                          <Switch
                            size="small"
                            checked={!(u.active === false || u.is_active === false)}
                            disabled={self || toggleActive.isPending}
                            onChange={(e) => toggleActive.mutate({ id: u.id ?? u.username, active: e.target.checked })}
                            inputProps={{ 'aria-label': `${u.username} enabled` }}
                          />
                          <LevelChip level={u.active === false || u.is_active === false ? 'nocomm' : 'normal'} label={u.active === false || u.is_active === false ? 'disabled' : 'active'} />
                        </Box>
                      </TableCell>
                      <TableCell align="right">
                        <Tooltip title={self ? 'You cannot delete your own account' : 'Delete user'}>
                          <span>
                            <IconButton size="small" color="error" disabled={self} onClick={() => setRemove(u)}>
                              <DeleteOutlineIcon fontSize="small" />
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
      <ConfirmDialog
        open={!!remove}
        danger
        busy={delUser.isPending}
        title="Delete user?"
        confirmLabel="Delete"
        body={<>The account <b>{remove?.username}</b> will no longer be able to sign in.</>}
        onCancel={() => setRemove(null)}
        onConfirm={() => delUser.mutate(remove!.id ?? remove!.username)}
      />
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
