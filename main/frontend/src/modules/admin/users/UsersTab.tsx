import {
  Box, Button, Chip, FormControl, IconButton, InputAdornment, InputLabel, ListItemIcon, ListItemText, Menu, MenuItem, Select, TextField, Tooltip, Typography,
} from '@mui/material';
import type { GridColDef } from '@mui/x-data-grid';
import AddIcon from '@mui/icons-material/Add';
import DeleteOutlineIcon from '@mui/icons-material/DeleteOutline';
import EditOutlinedIcon from '@mui/icons-material/EditOutlined';
import LockOpenIcon from '@mui/icons-material/LockOpen';
import LogoutIcon from '@mui/icons-material/Logout';
import MoreVertIcon from '@mui/icons-material/MoreVert';
import PasswordIcon from '@mui/icons-material/Password';
import PersonOffOutlinedIcon from '@mui/icons-material/PersonOffOutlined';
import PersonOutlineIcon from '@mui/icons-material/PersonOutline';
import RefreshIcon from '@mui/icons-material/Refresh';
import SearchIcon from '@mui/icons-material/Search';
import { useEffect, useMemo, useState } from 'react';
import { ConfirmDialog } from '@/components/ConfirmDialog';
import { DataGrid } from '@/components/DataGrid';
import { ErrorState } from '@/components/States';
import { StatusChip } from '@/components/StatusChip';
import { usePagedQuery, useApiQuery } from '@/hooks/useApi';
import { useAuth } from '@/stores/auth';
import { adminApi, cleanParams, useAdminMutation, type AdminRole, type AdminUser, type RolesResponse } from '../api';
import { formatDateTime, relativeTime } from '../components/AdminPage';
import { useDebounced } from '../hooks';
import { useToast } from '../components/toast';
import { roleLabel } from '../lib/permissions';
import { deactivateBlockReason, deleteBlockReason, userStatus } from '../lib/users';
import { ResetPasswordDialog } from './ResetPasswordDialog';
import { UserDialog } from './UserDialog';
import { levelLabel } from '@/lib/orgLevels';

type Action = 'edit' | 'reset' | 'delete' | 'deactivate' | 'reactivate' | 'revoke' | 'unlock';
interface Dialog {
  type: Action | 'create';
  user?: AdminUser;
}

const STATUS_FILTERS = [
  { value: 'all', label: 'All accounts' },
  { value: 'active', label: 'Active' },
  { value: 'inactive', label: 'Inactive' },
] as const;

export function UsersTab() {
  const me = useAuth((s) => s.user);
  const toast = useToast();
  const [search, setSearch] = useState('');
  const q = useDebounced(search.trim(), 350);
  const [role, setRole] = useState('all');
  const [status, setStatus] = useState<'all' | 'active' | 'inactive'>('all');
  const [page, setPage] = useState(0);
  const [pageSize, setPageSize] = useState(25);
  const [sort, setSort] = useState<{ field: string; dir: 'asc' | 'desc' } | null>({ field: 'username', dir: 'asc' });
  const [dialog, setDialog] = useState<Dialog | null>(null);
  const [menu, setMenu] = useState<{ anchor: HTMLElement; user: AdminUser } | null>(null);

  // any filter change returns to the first page
  useEffect(() => setPage(0), [q, role, status]);

  const params = cleanParams({ q, role: role === 'all' ? '' : role, active: status === 'all' ? undefined : status === 'active' });
  const users = usePagedQuery<AdminUser>('/admin/users', { page, pageSize, sort, params });
  const roles = useApiQuery<RolesResponse>('/admin/roles');
  const roleList: AdminRole[] = roles.data?.items ?? [];

  const keys = ['/admin/users', '/admin/roles'];
  const activate = useAdminMutation((u: AdminUser) => adminApi.activateUser(u.id), keys);
  const deactivate = useAdminMutation((u: AdminUser) => adminApi.deactivateUser(u.id), keys);
  const unlock = useAdminMutation((u: AdminUser) => adminApi.unlockUser(u.id), keys);
  const revoke = useAdminMutation((u: AdminUser) => adminApi.revokeSessions(u.id), keys);
  const remove = useAdminMutation((u: AdminUser) => adminApi.deleteUser(u.id), keys);

  const columns = useMemo<GridColDef<AdminUser>[]>(
    () => [
      {
        field: 'username', headerName: 'Username', minWidth: 150, flex: 1,
        renderCell: (p) => (
          <Typography component="div" variant="body2" className="mono" noWrap sx={{ fontWeight: 600, display: 'flex', alignItems: 'center', height: '100%' }}>
            {p.row.username}
            {me && String(me.id) === String(p.row.id) && (
              <Chip label="you" size="small" variant="outlined" sx={{ ml: 1, height: 18, fontSize: '0.65rem' }} />
            )}
          </Typography>
        ),
      },
      { field: 'full_name', headerName: 'Name', minWidth: 160, flex: 1, valueGetter: (_v, r) => r.full_name ?? '—' },
      { field: 'email', headerName: 'E-mail', minWidth: 190, flex: 1, valueGetter: (_v, r) => r.email ?? '—' },
      {
        field: 'roles', headerName: 'Roles', minWidth: 230, flex: 1.3, sortable: false,
        renderCell: (p) => (
          <Box sx={{ display: 'flex', gap: 0.5, alignItems: 'center', overflow: 'hidden', height: '100%' }}>
            {p.row.roles.map((r) => (
              <Chip key={r} label={roleLabel(r)} size="small" variant="outlined" color={r === 'system_admin' ? 'primary' : 'default'} sx={{ height: 22 }} />
            ))}
          </Box>
        ),
      },
      {
        field: 'scope', headerName: 'Data scope', minWidth: 150, flex: 0.8, sortable: false,
        valueGetter: (_v, r) => (r.scope ? `${r.scope.name} (${levelLabel(r.scope.level)} · ${r.scope.unit_id})` : 'Entire DISCOM'),
      },
      {
        field: 'is_active', headerName: 'Status', width: 110,
        renderCell: (p) => {
          const s = userStatus(p.row);
          return <StatusChip level={s === 'active' ? 'normal' : s === 'locked' ? 'warning' : 'nocomms'} label={s === 'active' ? 'Active' : s === 'locked' ? 'Locked' : 'Inactive'} />;
        },
      },
      {
        field: 'last_login_at', headerName: 'Last sign-in', minWidth: 130,
        renderCell: (p) => (
          <Tooltip title={formatDateTime(p.row.last_login_at)} describeChild>
            <span>{relativeTime(p.row.last_login_at)}</span>
          </Tooltip>
        ),
      },
      {
        field: 'actions', headerName: '', width: 56, sortable: false, align: 'right', disableColumnMenu: true,
        renderCell: (p) => (
          <IconButton
            aria-label={`Actions for ${p.row.username}`}
            onClick={(e) => {
              e.stopPropagation();
              setMenu({ anchor: e.currentTarget, user: p.row });
            }}
          >
            <MoreVertIcon fontSize="small" />
          </IconButton>
        ),
      },
    ],
    [me],
  );

  const open = (type: Dialog['type'], user?: AdminUser) => {
    setMenu(null);
    setDialog({ type, user });
  };

  const target = dialog?.user;
  const run = (fn: () => Promise<unknown>, ok: string) => async () => {
    await fn();
    toast.success(ok);
  };

  const menuUser = menu?.user;
  const locked = menuUser ? userStatus(menuUser) === 'locked' : false;
  const delBlock = menuUser && me ? deleteBlockReason(menuUser, me) : null;
  const deaBlock = menuUser && me ? deactivateBlockReason(menuUser, me) : null;
  const isSelf = !!menuUser && !!me && String(menuUser.id) === String(me.id);

  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
      <Box sx={{ display: 'flex', gap: 1.5, flexWrap: 'wrap', alignItems: 'center' }}>
        <TextField
          placeholder="Search username, name or e-mail"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          sx={{ flex: '1 1 260px', maxWidth: 420 }}
          slotProps={{
            htmlInput: { 'aria-label': 'Search users' },
            input: { startAdornment: (<InputAdornment position="start"><SearchIcon fontSize="small" /></InputAdornment>) },
          }}
        />
        <FormControl sx={{ minWidth: 190 }}>
          <InputLabel id="role-filter">Role</InputLabel>
          <Select labelId="role-filter" label="Role" value={role} onChange={(e) => setRole(e.target.value)}>
            <MenuItem value="all">All roles</MenuItem>
            {roleList.map((r) => (
              <MenuItem key={r.name} value={r.name}>
                {roleLabel(r.name)}
              </MenuItem>
            ))}
          </Select>
        </FormControl>
        <FormControl sx={{ minWidth: 150 }}>
          <InputLabel id="status-filter">Status</InputLabel>
          <Select labelId="status-filter" label="Status" value={status} onChange={(e) => setStatus(e.target.value as typeof status)}>
            {STATUS_FILTERS.map((s) => (
              <MenuItem key={s.value} value={s.value}>
                {s.label}
              </MenuItem>
            ))}
          </Select>
        </FormControl>
        <Box sx={{ flex: 1 }} />
        <Tooltip title="Reload the list">
          <span>
            <IconButton aria-label="Refresh users" onClick={() => users.refetch()} disabled={users.isFetching}>
              <RefreshIcon />
            </IconButton>
          </span>
        </Tooltip>
        <Button variant="contained" startIcon={<AddIcon />} onClick={() => open('create')}>
          New user
        </Button>
      </Box>

      {users.isError && !users.data ? (
        <ErrorState error={users.error} onRetry={() => users.refetch()} />
      ) : (
        <DataGrid<AdminUser>
          columns={columns}
          rows={users.data?.items ?? []}
          rowCount={users.data?.total ?? 0}
          loading={users.isFetching}
          page={page}
          pageSize={pageSize}
          onPageChange={setPage}
          onPageSizeChange={(s) => {
            setPageSize(s);
            setPage(0);
          }}
          sort={sort}
          onSortChange={setSort}
          onRowClick={(u) => open('edit', u)}
          height="max(420px, calc(100vh - 330px))"
          emptyMessage={q || role !== 'all' || status !== 'all' ? 'No users match these filters.' : 'No users yet. Create the first one.'}
        />
      )}

      <Menu anchorEl={menu?.anchor} open={Boolean(menu)} onClose={() => setMenu(null)} slotProps={{ paper: { sx: { minWidth: 230 } } }}>
        <MenuItem onClick={() => open('edit', menuUser)}>
          <ListItemIcon><EditOutlinedIcon fontSize="small" /></ListItemIcon>
          <ListItemText>Edit profile, roles & scope</ListItemText>
        </MenuItem>
        <MenuItem onClick={() => open('reset', menuUser)}>
          <ListItemIcon><PasswordIcon fontSize="small" /></ListItemIcon>
          <ListItemText>Reset password…</ListItemText>
        </MenuItem>
        <MenuItem onClick={() => open('revoke', menuUser)} disabled={isSelf}>
          <ListItemIcon><LogoutIcon fontSize="small" /></ListItemIcon>
          <ListItemText secondary={isSelf ? 'Not for your own session' : undefined}>Force sign-out</ListItemText>
        </MenuItem>
        {locked && (
          <MenuItem onClick={() => open('unlock', menuUser)}>
            <ListItemIcon><LockOpenIcon fontSize="small" /></ListItemIcon>
            <ListItemText>Unlock account</ListItemText>
          </MenuItem>
        )}
        {menuUser?.is_active ? (
          <Tooltip title={deaBlock ?? ''} placement="left">
            <span>
              <MenuItem onClick={() => open('deactivate', menuUser)} disabled={!!deaBlock}>
                <ListItemIcon><PersonOffOutlinedIcon fontSize="small" /></ListItemIcon>
                <ListItemText>Deactivate</ListItemText>
              </MenuItem>
            </span>
          </Tooltip>
        ) : (
          <MenuItem onClick={() => open('reactivate', menuUser)}>
            <ListItemIcon><PersonOutlineIcon fontSize="small" /></ListItemIcon>
            <ListItemText>Reactivate</ListItemText>
          </MenuItem>
        )}
        <Tooltip title={delBlock ?? ''} placement="left">
          <span>
            <MenuItem onClick={() => open('delete', menuUser)} disabled={!!delBlock} sx={{ color: delBlock ? undefined : 'error.main' }}>
              <ListItemIcon><DeleteOutlineIcon fontSize="small" color={delBlock ? 'disabled' : 'error'} /></ListItemIcon>
              <ListItemText>Delete…</ListItemText>
            </MenuItem>
          </span>
        </Tooltip>
      </Menu>

      <UserDialog
        open={dialog?.type === 'create' || dialog?.type === 'edit'}
        user={dialog?.type === 'edit' ? dialog.user : undefined}
        roles={roleList}
        onClose={() => setDialog(null)}
        onSaved={(msg) => toast.success(msg)}
      />
      <ResetPasswordDialog open={dialog?.type === 'reset'} user={target} onClose={() => setDialog(null)} onDone={(m) => toast.success(m)} />

      <ConfirmDialog
        open={dialog?.type === 'deactivate'}
        title={`Deactivate ${target?.username ?? ''}?`}
        message="The account is signed out of every session immediately and cannot log in until it is reactivated. Roles, scope and audit history are kept."
        confirmLabel="Deactivate"
        danger
        onConfirm={run(() => deactivate.mutateAsync(target!), `${target?.username} deactivated`)}
        onClose={() => setDialog(null)}
      />
      <ConfirmDialog
        open={dialog?.type === 'reactivate'}
        title={`Reactivate ${target?.username ?? ''}?`}
        message="The user can sign in again with their existing password. Any lockout is cleared."
        confirmLabel="Reactivate"
        onConfirm={run(() => activate.mutateAsync(target!), `${target?.username} reactivated`)}
        onClose={() => setDialog(null)}
      />
      <ConfirmDialog
        open={dialog?.type === 'unlock'}
        title={`Unlock ${target?.username ?? ''}?`}
        message="Clears the failed-login counter and the temporary lockout so the user can try again now."
        confirmLabel="Unlock"
        onConfirm={run(() => unlock.mutateAsync(target!), `${target?.username} unlocked`)}
        onClose={() => setDialog(null)}
      />
      <ConfirmDialog
        open={dialog?.type === 'revoke'}
        title={`Force sign-out ${target?.username ?? ''}?`}
        message="Every active session and refresh token of this user is revoked. They must sign in again (use this after a suspected credential leak or role change)."
        confirmLabel="Sign out everywhere"
        danger
        onConfirm={run(() => revoke.mutateAsync(target!), `${target?.username} signed out everywhere`)}
        onClose={() => setDialog(null)}
      />
      <ConfirmDialog
        open={dialog?.type === 'delete'}
        title={`Delete ${target?.username ?? ''}?`}
        message={
          <>
            This permanently removes the account. Audit history is kept (it is append-only). If the person may return, <strong>deactivate</strong> instead.
            {target && target.roles.includes('system_admin') && (
              <Box component="span" sx={{ display: 'block', mt: 1, color: 'warning.main' }}>
                This is a system administrator; the server refuses to remove the last active one.
              </Box>
            )}
          </>
        }
        confirmLabel="Delete user"
        requireText={target?.username}
        danger
        onConfirm={run(() => remove.mutateAsync(target!), `${target?.username} deleted`)}
        onClose={() => setDialog(null)}
      />
    </Box>
  );
}

