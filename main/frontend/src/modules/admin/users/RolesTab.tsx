import {
  Alert, Box, Button, Checkbox, Chip, IconButton, ListItemIcon, ListItemText, Menu, MenuItem, Paper, Table, TableBody, TableCell, TableHead, TableRow, Tooltip, Typography,
} from '@mui/material';
import { alpha } from '@mui/material/styles';
import AddIcon from '@mui/icons-material/Add';
import CheckIcon from '@mui/icons-material/Check';
import ContentCopyIcon from '@mui/icons-material/ContentCopy';
import DeleteOutlineIcon from '@mui/icons-material/DeleteOutline';
import DescriptionOutlinedIcon from '@mui/icons-material/DescriptionOutlined';
import EditOutlinedIcon from '@mui/icons-material/EditOutlined';
import LockIcon from '@mui/icons-material/Lock';
import MoreVertIcon from '@mui/icons-material/MoreVert';
import SecurityIcon from '@mui/icons-material/Security';
import { useMemo, useState } from 'react';
import { ConfirmDialog } from '@/components/ConfirmDialog';
import { ErrorState, LoadingState } from '@/components/States';
import { useApiQuery } from '@/hooks/useApi';
import { adminApi, useAdminMutation, type AdminRole, type PermissionsResponse, type RolesResponse } from '../api';
import { useToast } from '../components/toast';
import {
  diffPermissionSets, domainState, groupPermissions, hasChanges, isSensitive, permissionAction, roleLabel, setDomain,
} from '../lib/permissions';
import { CreateRoleDialog, EditDescriptionDialog, RoleReviewDialog } from './RoleDialogs';

const LOCKED_ROLE = 'system_admin';
const NAME_COL = 280;
const ROLE_COL = 124;

/** Roles → permissions matrix grouped by domain. Viewing needs admin:users or admin:roles; editing needs admin:roles. */
export function RolesTab({ canEdit }: { canEdit: boolean }) {
  const toast = useToast();
  const roles = useApiQuery<RolesResponse>('/admin/roles');
  const perms = useApiQuery<PermissionsResponse>('/admin/permissions');

  const [editing, setEditing] = useState<string | null>(null);
  const [draft, setDraft] = useState<Set<string>>(new Set());
  const [review, setReview] = useState(false);
  const [creating, setCreating] = useState<{ template: AdminRole | null } | null>(null);
  const [describing, setDescribing] = useState<AdminRole | null>(null);
  const [deleting, setDeleting] = useState<AdminRole | null>(null);
  const [menu, setMenu] = useState<{ anchor: HTMLElement; role: AdminRole } | null>(null);

  const removeRole = useAdminMutation((name: string) => adminApi.deleteRole(name), ['/admin/roles']);

  const roleList = roles.data?.items ?? [];
  const groups = useMemo(() => groupPermissions(perms.data?.items ?? []), [perms.data]);
  const editingRole = roleList.find((r) => r.name === editing);
  const change = useMemo(() => diffPermissionSets(editingRole?.permissions ?? [], draft), [editingRole, draft]);

  const roleSets = useMemo(() => new Map(roleList.map((r) => [r.name, new Set(r.permissions)])), [roleList]);

  const startEdit = (r: AdminRole) => {
    setMenu(null);
    setEditing(r.name);
    setDraft(new Set(r.permissions));
  };
  const stopEdit = () => {
    setEditing(null);
    setDraft(new Set());
    setReview(false);
  };

  if (roles.isLoading || perms.isLoading) return <LoadingState message="Loading roles and permissions…" />;
  if (roles.isError) return <ErrorState error={roles.error} onRetry={() => roles.refetch()} />;
  if (perms.isError) return <ErrorState error={perms.error} onRetry={() => perms.refetch()} />;

  const menuRole = menu?.role;
  const deleteBlock = menuRole ? (menuRole.is_system ? 'Built-in roles cannot be deleted.' : menuRole.user_count > 0 ? `Assigned to ${menuRole.user_count} user(s) — reassign them first.` : null) : null;
  const colCount = roleList.length;

  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
      <Box sx={{ display: 'flex', gap: 1.5, alignItems: 'center', flexWrap: 'wrap' }}>
        <Typography variant="body2" color="text.secondary" sx={{ flex: '1 1 320px' }}>
          Each column is a role; a tick means the role holds the permission. Permissions are the union of a user&apos;s roles. {canEdit ? 'Use a column’s ⋮ menu to edit its permissions.' : ''}
        </Typography>
        {canEdit && (
          <Button variant="contained" startIcon={<AddIcon />} onClick={() => setCreating({ template: null })}>
            New role
          </Button>
        )}
      </Box>

      {!canEdit && <Alert severity="info">Read-only: changing roles and permissions requires the <span className="mono">admin:roles</span> permission.</Alert>}

      {editingRole && (
        <Alert
          severity="info"
          sx={{ alignItems: 'center' }}
          action={
            <Box sx={{ display: 'flex', gap: 1 }}>
              <Button color="inherit" onClick={stopEdit}>
                Discard
              </Button>
              <Button variant="contained" disabled={!hasChanges(change)} onClick={() => setReview(true)}>
                Review & save
              </Button>
            </Box>
          }
        >
          Editing <strong>{roleLabel(editingRole.name)}</strong> — {hasChanges(change) ? <>+{change.added.length} granted, −{change.removed.length} revoked (not saved yet)</> : 'no changes yet'}.
        </Alert>
      )}

      <Paper variant="outlined" sx={{ overflow: 'auto', maxHeight: 'max(420px, calc(100vh - 360px))' }}>
        <Table size="small" stickyHeader sx={{ minWidth: NAME_COL + ROLE_COL * colCount, tableLayout: 'fixed' }} aria-label="Roles and permissions matrix">
          <TableHead>
            <TableRow>
              <TableCell sx={{ position: 'sticky', left: 0, zIndex: 4, width: NAME_COL, minWidth: NAME_COL, bgcolor: 'background.paper', verticalAlign: 'bottom' }}>
                <Typography variant="overline" color="text.secondary">
                  Permission
                </Typography>
              </TableCell>
              {roleList.map((r) => {
                const isEditing = r.name === editing;
                return (
                  <TableCell
                    key={r.name}
                    align="center"
                    sx={{ width: ROLE_COL, minWidth: ROLE_COL, px: 0.5, bgcolor: isEditing ? (t) => alpha(t.palette.primary.main, 0.14) : 'background.paper', borderBottom: isEditing ? 2 : undefined, borderColor: isEditing ? 'primary.main' : undefined }}
                  >
                    <Box sx={{ display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 0.25 }}>
                      <Box sx={{ display: 'flex', alignItems: 'center', gap: 0.25 }}>
                        {r.name === LOCKED_ROLE && (
                          <Tooltip title="System administrator always holds every permission and cannot be edited.">
                            <LockIcon sx={{ fontSize: 14, color: 'text.secondary' }} aria-label="Locked role" />
                          </Tooltip>
                        )}
                        <Typography variant="subtitle2" sx={{ lineHeight: 1.2, whiteSpace: 'normal', textAlign: 'center' }}>
                          {roleLabel(r.name)}
                        </Typography>
                        {canEdit && (
                          <IconButton size="small" aria-label={`Actions for role ${r.name}`} onClick={(e) => setMenu({ anchor: e.currentTarget, role: r })} sx={{ p: 0.25 }}>
                            <MoreVertIcon sx={{ fontSize: 16 }} />
                          </IconButton>
                        )}
                      </Box>
                      <Typography variant="caption" color="text.secondary" className="mono" sx={{ fontSize: '0.62rem', wordBreak: 'break-all' }}>
                        {r.name}
                      </Typography>
                      <Box sx={{ display: 'flex', gap: 0.5, alignItems: 'center', flexWrap: 'wrap', justifyContent: 'center' }}>
                        <Chip size="small" label={r.is_system ? 'built-in' : 'custom'} variant="outlined" color={r.is_system ? 'default' : 'secondary'} sx={{ height: 18, fontSize: '0.62rem' }} />
                        <Typography variant="caption" color="text.secondary">
                          {r.user_count} user{r.user_count === 1 ? '' : 's'}
                        </Typography>
                      </Box>
                      {isEditing && <Chip size="small" label="editing" color="primary" sx={{ height: 18, fontSize: '0.62rem' }} />}
                    </Box>
                  </TableCell>
                );
              })}
            </TableRow>
          </TableHead>
          <TableBody>
            {groups.map((g) => (
              <GroupRows
                key={g.domain}
                group={g}
                roles={roleList}
                roleSets={roleSets}
                editing={editing}
                draft={draft}
                onDraft={setDraft}
              />
            ))}
          </TableBody>
        </Table>
      </Paper>

      <Menu anchorEl={menu?.anchor} open={Boolean(menu)} onClose={() => setMenu(null)} slotProps={{ paper: { sx: { minWidth: 240 } } }}>
        <Tooltip title={menuRole?.name === LOCKED_ROLE ? 'The system_admin role always holds every permission.' : ''} placement="left">
          <span>
            <MenuItem onClick={() => menuRole && startEdit(menuRole)} disabled={menuRole?.name === LOCKED_ROLE || !!editing}>
              <ListItemIcon><EditOutlinedIcon fontSize="small" /></ListItemIcon>
              <ListItemText secondary={editing ? 'Finish the current edit first' : undefined}>Edit permissions</ListItemText>
            </MenuItem>
          </span>
        </Tooltip>
        <MenuItem onClick={() => { setDescribing(menuRole ?? null); setMenu(null); }}>
          <ListItemIcon><DescriptionOutlinedIcon fontSize="small" /></ListItemIcon>
          <ListItemText>Edit description</ListItemText>
        </MenuItem>
        <MenuItem onClick={() => { setCreating({ template: menuRole ?? null }); setMenu(null); }}>
          <ListItemIcon><ContentCopyIcon fontSize="small" /></ListItemIcon>
          <ListItemText>Duplicate as new role…</ListItemText>
        </MenuItem>
        <Tooltip title={deleteBlock ?? ''} placement="left">
          <span>
            <MenuItem onClick={() => { setDeleting(menuRole ?? null); setMenu(null); }} disabled={!!deleteBlock} sx={{ color: deleteBlock ? undefined : 'error.main' }}>
              <ListItemIcon><DeleteOutlineIcon fontSize="small" color={deleteBlock ? 'disabled' : 'error'} /></ListItemIcon>
              <ListItemText>Delete role…</ListItemText>
            </MenuItem>
          </span>
        </Tooltip>
      </Menu>

      <RoleReviewDialog
        open={review}
        role={editingRole}
        change={change}
        draft={draft}
        onClose={() => setReview(false)}
        onSaved={() => {
          toast.success(`Permissions for ${roleLabel(editingRole?.name ?? '')} saved`);
          stopEdit();
        }}
      />
      <CreateRoleDialog
        open={!!creating}
        roles={roleList}
        permissions={perms.data?.items ?? []}
        template={creating?.template}
        onClose={() => setCreating(null)}
        onCreated={(n) => toast.success(`Role ${n} created`)}
      />
      <EditDescriptionDialog open={!!describing} role={describing ?? undefined} onClose={() => setDescribing(null)} onSaved={() => toast.success('Description updated')} />
      <ConfirmDialog
        open={!!deleting}
        title={`Delete role ${deleting?.name ?? ''}?`}
        message="The role is removed permanently. This is recorded in the audit log."
        confirmLabel="Delete role"
        requireText={deleting?.name}
        danger
        onConfirm={async () => {
          await removeRole.mutateAsync(deleting!.name);
          toast.success(`Role ${deleting?.name} deleted`);
        }}
        onClose={() => setDeleting(null)}
      />
    </Box>
  );
}

interface GroupRowsProps {
  group: ReturnType<typeof groupPermissions>[number];
  roles: AdminRole[];
  roleSets: Map<string, Set<string>>;
  editing: string | null;
  draft: Set<string>;
  onDraft: (s: Set<string>) => void;
}

function GroupRows({ group, roles, roleSets, editing, draft, onDraft }: GroupRowsProps) {
  const stickyCell = { position: 'sticky', left: 0, zIndex: 1, bgcolor: 'background.paper' } as const;
  const tint = (isEditing: boolean) => (isEditing ? { bgcolor: (t: import('@mui/material').Theme) => alpha(t.palette.primary.main, 0.07) } : {});
  return (
    <>
      <TableRow sx={{ '& > td': { bgcolor: 'action.hover', borderTop: 1, borderColor: 'divider' } }}>
        <TableCell sx={{ ...stickyCell, bgcolor: 'background.default', fontWeight: 700 }}>
          <Typography variant="subtitle2">{group.label}</Typography>
        </TableCell>
        {roles.map((r) => {
          const isEditing = r.name === editing;
          const have = group.permissions.filter((p) => (isEditing ? draft : roleSets.get(r.name))?.has(p.name)).length;
          return (
            <TableCell key={r.name} align="center" sx={tint(isEditing)}>
              {isEditing ? (
                <Checkbox
                  size="small"
                  checked={domainState(draft, group) === 'all'}
                  indeterminate={domainState(draft, group) === 'some'}
                  onChange={() => onDraft(setDomain(draft, group, domainState(draft, group) !== 'all'))}
                  inputProps={{ 'aria-label': `Toggle all ${group.label} permissions for ${roleLabel(r.name)}` }}
                />
              ) : (
                <Typography variant="caption" color="text.secondary">
                  {have}/{group.permissions.length}
                </Typography>
              )}
            </TableCell>
          );
        })}
      </TableRow>
      {group.permissions.map((p) => (
        <TableRow key={p.name} hover>
          <TableCell sx={stickyCell}>
            <Tooltip title={p.description ?? ''} placement="right" enterDelay={500}>
              <Box>
                <Box sx={{ display: 'flex', alignItems: 'center', gap: 0.5 }}>
                  <Typography variant="body2" className="mono" sx={{ fontSize: '0.78rem' }}>
                    {group.domain}:{permissionAction(p.name)}
                  </Typography>
                  {isSensitive(p.name) && <SecurityIcon sx={{ fontSize: 14, color: 'warning.main' }} titleAccess="Sensitive permission" />}
                </Box>
                <Typography variant="caption" color="text.secondary" sx={{ display: 'block', lineHeight: 1.2 }}>
                  {p.description}
                </Typography>
              </Box>
            </Tooltip>
          </TableCell>
          {roles.map((r) => {
            const isEditing = r.name === editing;
            const granted = (isEditing ? draft : roleSets.get(r.name))?.has(p.name) ?? false;
            const saved = roleSets.get(r.name)?.has(p.name) ?? false;
            return (
              <TableCell key={r.name} align="center" sx={{ py: 0, ...tint(isEditing) }}>
                {isEditing ? (
                  <Checkbox
                    size="small"
                    checked={granted}
                    onChange={(e) => {
                      const next = new Set(draft);
                      if (e.target.checked) next.add(p.name);
                      else next.delete(p.name);
                      onDraft(next);
                    }}
                    sx={granted !== saved ? { outline: '2px solid', outlineColor: granted ? 'success.main' : 'error.main', borderRadius: 1 } : undefined}
                    inputProps={{ 'aria-label': `${roleLabel(r.name)}: ${p.name}` }}
                  />
                ) : granted ? (
                  <CheckIcon fontSize="small" sx={{ color: 'success.main', verticalAlign: 'middle' }} titleAccess={`${roleLabel(r.name)} holds ${p.name}`} />
                ) : (
                  <Box component="span" aria-label={`${roleLabel(r.name)} does not hold ${p.name}`} sx={{ color: 'text.disabled' }}>
                    –
                  </Box>
                )}
              </TableCell>
            );
          })}
        </TableRow>
      ))}
    </>
  );
}
