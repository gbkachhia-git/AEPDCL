import {
  Alert, Autocomplete, Box, Button, Chip, Dialog, DialogActions, DialogContent, DialogTitle, FormControlLabel, IconButton, InputAdornment, Stack, Switch, TextField, Tooltip, Typography, useMediaQuery,
} from '@mui/material';
import { useTheme } from '@mui/material/styles';
import AutoFixHighIcon from '@mui/icons-material/AutoFixHigh';
import VisibilityIcon from '@mui/icons-material/Visibility';
import VisibilityOffIcon from '@mui/icons-material/VisibilityOff';
import { useEffect, useMemo, useState } from 'react';
import { useApiQuery } from '@/hooks/useApi';
import { toApiError } from '@/lib/http';
import { useAuth } from '@/stores/auth';
import { adminApi, useAdminMutation, type AdminRole, type AdminUser, type OrgUnit } from '../api';
import { DEFAULT_LEVEL_LABELS, levelLabel, levelRank } from '@/lib/orgLevels';
import { roleLabel } from '../lib/permissions';
import { generatePassword, passwordHint, validateEmail, validateUsername } from '../lib/users';

interface Props {
  open: boolean;
  /** Present = edit mode. */
  user?: AdminUser;
  roles: AdminRole[];
  onClose: () => void;
  onSaved: (message: string) => void;
}

interface Form {
  username: string;
  fullName: string;
  email: string;
  password: string;
  roles: string[];
  scope: string | null;
  active: boolean;
}

const blank: Form = { username: '', fullName: '', email: '', password: '', roles: [], scope: null, active: true };

type Errors = Partial<Record<keyof Form | 'form', string>>;

/** Hierarchy order (DISCOM > region > zone > circle > division > ...), then by id — keeps `groupBy` headers contiguous. */
const sortOrgUnits = (units: OrgUnit[]): OrgUnit[] =>
  [...units].sort((a, b) => levelRank(a.level) - levelRank(b.level) || a.level.localeCompare(b.level) || a.unit_id.localeCompare(b.unit_id, undefined, { numeric: true }));

const sameSet = (a: string[], b: string[]) => a.length === b.length && a.every((x) => b.includes(x));

/** Create / edit a user: identity, password (create), roles, org-unit data scope, active flag. */
export function UserDialog({ open, user, roles, onClose, onSaved }: Props) {
  const theme = useTheme();
  const fullScreen = useMediaQuery(theme.breakpoints.down('sm'));
  const me = useAuth((s) => s.user);
  const editing = !!user;
  const isSelf = !!user && !!me && String(user.id) === String(me.id);

  const [form, setForm] = useState<Form>(blank);
  const [errors, setErrors] = useState<Errors>({});
  const [showPw, setShowPw] = useState(false);
  const [busy, setBusy] = useState(false);

  const units = useApiQuery<{ items: OrgUnit[]; level_labels?: Record<string, string> }>('/org-units', undefined, { enabled: open, retry: false, staleTime: 60_000 });
  const labels = useMemo(() => ({ ...DEFAULT_LEVEL_LABELS, ...(units.data?.level_labels ?? {}) }), [units.data]);
  const unitOptions = useMemo(() => sortOrgUnits(units.data?.items ?? []), [units.data]);

  useEffect(() => {
    if (!open) return;
    setErrors({});
    setShowPw(false);
    setBusy(false);
    setForm(
      user
        ? { username: user.username, fullName: user.full_name ?? '', email: user.email ?? '', password: '', roles: [...user.roles], scope: user.scope?.unit_id ?? null, active: user.is_active }
        : blank,
    );
  }, [open, user]);

  const set = <K extends keyof Form>(k: K, v: Form[K]) => {
    setForm((f) => ({ ...f, [k]: v }));
    setErrors((e) => ({ ...e, [k]: undefined, form: undefined }));
  };

  const keys = ['/admin/users', '/admin/roles'];
  const create = useAdminMutation(adminApi.createUser, keys);
  const update = useAdminMutation((v: { id: number; body: Record<string, unknown> }) => adminApi.updateUser(v.id, v.body), keys);
  const setRoles = useAdminMutation((v: { id: number; roles: string[] }) => adminApi.setUserRoles(v.id, v.roles), keys);

  const roleByName = useMemo(() => new Map(roles.map((r) => [r.name, r])), [roles]);
  const unitByid = useMemo(() => new Map(unitOptions.map((u) => [u.unit_id, u])), [unitOptions]);

  const validate = (): Errors => {
    const e: Errors = {};
    if (!editing) {
      const u = validateUsername(form.username);
      if (u) e.username = u;
      if (!form.password) e.password = 'A password is required.';
      else {
        const h = passwordHint(form.password);
        if (h) e.password = h;
      }
    }
    const m = validateEmail(form.email);
    if (m) e.email = m;
    if (form.roles.length === 0) e.roles = 'Assign at least one role.';
    return e;
  };

  const mapServerError = (err: unknown) => {
    const e = toApiError(err);
    const next: Errors = {};
    if (e.code === 'username_taken') next.username = e.message;
    else if (e.code === 'weak_password') next.password = e.message;
    else if (e.code === 'privilege_escalation' || e.code === 'unknown_role') next.roles = e.message;
    else if (e.code === 'unknown_org_unit') next.scope = e.message;
    else next.form = e.message;
    setErrors(next);
  };

  const submit = async () => {
    const v = validate();
    setErrors(v);
    if (Object.keys(v).length) return;
    setBusy(true);
    try {
      if (!user) {
        await create.mutateAsync({
          username: form.username.trim().toLowerCase(),
          password: form.password,
          full_name: form.fullName.trim() || null,
          email: form.email.trim() || null,
          roles: form.roles,
          scope_unit_id: form.scope || null,
          is_active: form.active,
        });
        onSaved(`User ${form.username.trim().toLowerCase()} created`);
      } else {
        const body: Record<string, unknown> = {};
        if ((form.fullName.trim() || null) !== (user.full_name || null)) body.full_name = form.fullName.trim() || null;
        if ((form.email.trim() || null) !== (user.email || null)) body.email = form.email.trim() || null;
        if ((form.scope || null) !== (user.scope?.unit_id ?? null)) body.scope_unit_id = form.scope || null;
        if (!isSelf && form.active !== user.is_active) body.is_active = form.active;
        const rolesChanged = !sameSet(form.roles, user.roles);
        if (Object.keys(body).length === 0 && !rolesChanged) {
          setErrors({ form: 'Nothing to save — no fields were changed.' });
          setBusy(false);
          return;
        }
        if (Object.keys(body).length) await update.mutateAsync({ id: user.id, body });
        if (rolesChanged && !isSelf) await setRoles.mutateAsync({ id: user.id, roles: form.roles });
        onSaved(`User ${user.username} updated${rolesChanged ? ' — role change signs them out' : ''}`);
      }
      onClose();
    } catch (err) {
      mapServerError(err);
    } finally {
      setBusy(false);
    }
  };

  const unitLabel = (u: OrgUnit) => `${u.name} · ${u.unit_id}`;
  const scopeValue = form.scope ? unitByid.get(form.scope) ?? { unit_id: form.scope, name: form.scope, level: '?', parent_unit_id: null } : null;
  const unitsUnavailable = units.isError;

  return (
    <Dialog open={open} onClose={busy ? undefined : onClose} fullWidth maxWidth="sm" fullScreen={fullScreen} aria-labelledby="user-dialog-title">
      <DialogTitle id="user-dialog-title">{editing ? `Edit ${user!.username}` : 'New user'}</DialogTitle>
      <DialogContent dividers>
        <Stack spacing={2.25} sx={{ pt: 0.5 }}>
          {errors.form && <Alert severity="error">{errors.form}</Alert>}

          <TextField
            label="Username" required={!editing} value={form.username} disabled={editing} autoFocus={!editing}
            onChange={(e) => set('username', e.target.value)} error={!!errors.username}
            helperText={errors.username ?? (editing ? 'Usernames cannot be changed.' : 'Lowercase letters, digits, dot, underscore or hyphen.')}
            slotProps={{ htmlInput: { autoComplete: 'off', className: 'mono' } }}
          />
          <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', sm: '1fr 1fr' }, gap: 2 }}>
            <TextField label="Full name" value={form.fullName} onChange={(e) => set('fullName', e.target.value)} autoFocus={editing} />
            <TextField label="E-mail" type="email" value={form.email} onChange={(e) => set('email', e.target.value)} error={!!errors.email} helperText={errors.email} />
          </Box>

          {!editing && (
            <TextField
              label="Initial password" required value={form.password} onChange={(e) => set('password', e.target.value)}
              type={showPw ? 'text' : 'password'} error={!!errors.password}
              helperText={errors.password ?? 'At least 8 characters with a letter and a digit. Share it through a secure channel.'}
              slotProps={{
                htmlInput: { autoComplete: 'new-password' },
                input: {
                  endAdornment: (
                    <InputAdornment position="end">
                      <Tooltip title="Generate a strong password">
                        <IconButton aria-label="Generate password" onClick={() => { set('password', generatePassword()); setShowPw(true); }}>
                          <AutoFixHighIcon fontSize="small" />
                        </IconButton>
                      </Tooltip>
                      <IconButton aria-label={showPw ? 'Hide password' : 'Show password'} onClick={() => setShowPw((s) => !s)}>
                        {showPw ? <VisibilityOffIcon fontSize="small" /> : <VisibilityIcon fontSize="small" />}
                      </IconButton>
                    </InputAdornment>
                  ),
                },
              }}
            />
          )}

          <Autocomplete
            multiple
            options={roles.map((r) => r.name)}
            value={form.roles}
            disabled={isSelf}
            onChange={(_, v) => set('roles', v)}
            getOptionLabel={(n) => roleLabel(n)}
            renderOption={(props, n) => {
              const { key, ...rest } = props as typeof props & { key: string };
              return (
                <li key={key} {...rest}>
                  <Box>
                    <Typography variant="body2">{roleLabel(n)}</Typography>
                    <Typography variant="caption" color="text.secondary">
                      {roleByName.get(n)?.description ?? ''} · {roleByName.get(n)?.permissions.length ?? 0} permissions
                    </Typography>
                  </Box>
                </li>
              );
            }}
            renderTags={(value, getTagProps) =>
              value.map((n, i) => {
                const { key, ...rest } = getTagProps({ index: i });
                return <Chip key={key} label={roleLabel(n)} size="small" {...rest} />;
              })
            }
            renderInput={(p) => (
              <TextField {...p} label="Roles" required error={!!errors.roles}
                helperText={errors.roles ?? (isSelf ? 'You cannot change your own roles.' : editing ? 'Changing roles signs the user out of all sessions.' : 'Permissions are the union of all assigned roles.')} />
            )}
          />

          {unitsUnavailable ? (
            <TextField
              label="Data scope (org-unit id)" value={form.scope ?? ''} onChange={(e) => set('scope', e.target.value.trim() || null)} error={!!errors.scope}
              helperText={errors.scope ?? 'The org-unit list needs the assets:read permission, so type the unit id (blank = entire DISCOM).'}
            />
          ) : (
            <Autocomplete
              options={unitOptions}
              loading={units.isLoading}
              value={scopeValue}
              onChange={(_, v) => set('scope', v ? v.unit_id : null)}
              getOptionLabel={unitLabel}
              groupBy={(u) => levelLabel(u.level, labels)}
              isOptionEqualToValue={(a, b) => a.unit_id === b.unit_id}
              noOptionsText="No org units defined yet"
              renderInput={(p) => (
                <TextField {...p} label="Data scope" error={!!errors.scope} placeholder="Entire DISCOM (no restriction)"
                  helperText={errors.scope ?? 'Limits what this user can see to one org unit and everything below it. Leave empty for the whole DISCOM.'} />
              )}
            />
          )}

          <FormControlLabel
            control={<Switch checked={form.active} disabled={isSelf} onChange={(e) => set('active', e.target.checked)} />}
            label={
              <Box>
                <Typography variant="body2">Account active</Typography>
                <Typography variant="caption" color="text.secondary">
                  {isSelf ? 'You cannot deactivate your own account.' : form.active ? 'The user can sign in.' : 'The user cannot sign in until reactivated.'}
                </Typography>
              </Box>
            }
          />
          {editing && user!.scope && !unitsUnavailable && !unitByid.has(user!.scope.unit_id) && units.isSuccess && (
            <Alert severity="info">The current scope ({user!.scope.unit_id}) is outside the units you may see.</Alert>
          )}
        </Stack>
      </DialogContent>
      <DialogActions sx={{ px: 3, py: 2 }}>
        <Button onClick={onClose} disabled={busy}>
          Cancel
        </Button>
        <Button variant="contained" onClick={submit} disabled={busy}>
          {busy ? 'Saving…' : editing ? 'Save changes' : 'Create user'}
        </Button>
      </DialogActions>
    </Dialog>
  );
}

