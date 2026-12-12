import {
  Alert, Box, Button, Chip, Dialog, DialogActions, DialogContent, DialogTitle, MenuItem, Stack, TextField, Typography, useMediaQuery,
} from '@mui/material';
import { useTheme } from '@mui/material/styles';
import SecurityIcon from '@mui/icons-material/Security';
import { useEffect, useState } from 'react';
import { toApiError } from '@/lib/http';
import { adminApi, useAdminMutation, type AdminRole } from '../api';
import { isSensitive, roleLabel, slugifyRoleName, validateRoleName, type PermissionChange, type PermissionDef } from '../lib/permissions';
import { PermissionPicker } from './PermissionPicker';

const NOTE_MIN = 5;
export const noteProblem = (note: string): string | null => (note.trim().length < NOTE_MIN ? `Explain the change in at least ${NOTE_MIN} characters — it is stored in the audit log.` : null);

function PermChips({ names, color }: { names: string[]; color: 'success' | 'error' }) {
  return (
    <Box sx={{ display: 'flex', flexWrap: 'wrap', gap: 0.5 }}>
      {names.map((n) => (
        <Chip
          key={n} label={n} size="small" color={color} variant="outlined" sx={{ fontFamily: 'JetBrains Mono, monospace', fontSize: '0.7rem' }}
          icon={isSensitive(n) ? <SecurityIcon sx={{ fontSize: 14 }} /> : undefined}
        />
      ))}
    </Box>
  );
}

// ------------------------------------------------------------------------------------------------ review & save
interface ReviewProps {
  open: boolean;
  role?: AdminRole;
  change: PermissionChange;
  draft: Set<string>;
  onClose: () => void;
  onSaved: () => void;
}

/** Confirmation step for a permission edit: shows exactly what is added/removed and requires an audit note. */
export function RoleReviewDialog({ open, role, change, draft, onClose, onSaved }: ReviewProps) {
  const [note, setNote] = useState('');
  const [touched, setTouched] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const save = useAdminMutation((v: { name: string; permissions: string[]; note: string }) => adminApi.updateRole(v.name, { permissions: v.permissions, note: v.note }), ['/admin/roles', '/admin/users']);

  useEffect(() => {
    if (open) {
      setNote('');
      setTouched(false);
      setError(null);
    }
  }, [open]);

  if (!role) return null;
  const sensitiveAdded = change.added.filter(isSensitive);
  const problem = noteProblem(note);

  const submit = async () => {
    setTouched(true);
    if (problem) return;
    setError(null);
    try {
      await save.mutateAsync({ name: role.name, permissions: [...draft].sort(), note: note.trim() });
      onSaved();
      onClose();
    } catch (e) {
      setError(toApiError(e).message);
    }
  };

  return (
    <Dialog open={open} onClose={save.isPending ? undefined : onClose} fullWidth maxWidth="sm" aria-labelledby="role-review-title">
      <DialogTitle id="role-review-title">Save permissions for {roleLabel(role.name)}?</DialogTitle>
      <DialogContent dividers>
        <Stack spacing={2}>
          <Typography variant="body2" color="text.secondary">
            {role.user_count === 0
              ? 'No user currently holds this role.'
              : `Applies to ${role.user_count} user${role.user_count === 1 ? '' : 's'} holding this role — their access changes within seconds, without signing out.`}
          </Typography>
          {change.added.length > 0 && (
            <Box>
              <Typography variant="subtitle2" gutterBottom>
                Granting {change.added.length}
              </Typography>
              <PermChips names={change.added} color="success" />
            </Box>
          )}
          {change.removed.length > 0 && (
            <Box>
              <Typography variant="subtitle2" gutterBottom>
                Revoking {change.removed.length}
              </Typography>
              <PermChips names={change.removed} color="error" />
            </Box>
          )}
          {sensitiveAdded.length > 0 && (
            <Alert severity="warning">
              You are granting sensitive permission{sensitiveAdded.length === 1 ? '' : 's'}: <strong>{sensitiveAdded.join(', ')}</strong>. Make sure this is intended.
            </Alert>
          )}
          <TextField
            label="Audit note" required multiline minRows={2} value={note} onChange={(e) => setNote(e.target.value)} autoFocus
            error={touched && !!problem} helperText={touched && problem ? problem : 'Why is this change being made? Stored with the audit record (e.g. ticket number, reason).'}
            slotProps={{ htmlInput: { maxLength: 500 } }}
          />
          {error && <Alert severity="error">{error}</Alert>}
        </Stack>
      </DialogContent>
      <DialogActions sx={{ px: 3, py: 2 }}>
        <Button onClick={onClose} disabled={save.isPending}>
          Back to editing
        </Button>
        <Button variant="contained" onClick={submit} disabled={save.isPending}>
          {save.isPending ? 'Saving…' : 'Confirm & save'}
        </Button>
      </DialogActions>
    </Dialog>
  );
}

// ------------------------------------------------------------------------------------------------ create role
interface CreateProps {
  open: boolean;
  roles: AdminRole[];
  permissions: PermissionDef[];
  /** pre-select permissions (e.g. "duplicate role") */
  template?: AdminRole | null;
  onClose: () => void;
  onCreated: (name: string) => void;
}

export function CreateRoleDialog({ open, roles, permissions, template, onClose, onCreated }: CreateProps) {
  const theme = useTheme();
  const fullScreen = useMediaQuery(theme.breakpoints.down('sm'));
  const [title, setTitle] = useState('');
  const [name, setName] = useState('');
  const [nameTouched, setNameTouched] = useState(false);
  const [description, setDescription] = useState('');
  const [perms, setPerms] = useState<Set<string>>(new Set());
  const [from, setFrom] = useState('');
  const [note, setNote] = useState('');
  const [submitted, setSubmitted] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const create = useAdminMutation(adminApi.createRole, ['/admin/roles']);

  useEffect(() => {
    if (!open) return;
    setTitle(template ? `${roleLabel(template.name)} copy` : '');
    setName(template ? `${template.name}_copy`.slice(0, 48) : '');
    setNameTouched(!!template);
    setDescription(template?.description ?? '');
    setPerms(new Set(template?.permissions ?? []));
    setFrom(template?.name ?? '');
    setNote(template ? `Duplicated from ${template.name}` : '');
    setSubmitted(false);
    setError(null);
  }, [open, template]);

  const nameError = validateRoleName(name, roles.map((r) => r.name));
  const noteErr = noteProblem(note);

  const submit = async () => {
    setSubmitted(true);
    if (nameError || noteErr) return;
    setError(null);
    try {
      const r = await create.mutateAsync({ name, description: description.trim() || undefined, permissions: [...perms].sort(), note: note.trim() });
      onCreated(r.name);
      onClose();
    } catch (e) {
      setError(toApiError(e).message);
    }
  };

  return (
    <Dialog open={open} onClose={create.isPending ? undefined : onClose} fullWidth maxWidth="md" fullScreen={fullScreen} aria-labelledby="create-role-title">
      <DialogTitle id="create-role-title">New custom role</DialogTitle>
      <DialogContent dividers>
        <Stack spacing={2} sx={{ pt: 0.5 }}>
          <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', sm: '1fr 1fr' }, gap: 2 }}>
            <TextField
              label="Role title" value={title} autoFocus
              onChange={(e) => { setTitle(e.target.value); if (!nameTouched) setName(slugifyRoleName(e.target.value)); }}
              helperText="Human-readable, e.g. Shift Supervisor"
            />
            <TextField
              label="Role name (id)" required value={name} onChange={(e) => { setName(e.target.value); setNameTouched(true); }}
              error={(submitted || nameTouched) && !!nameError} helperText={(submitted || nameTouched) && nameError ? nameError : 'Immutable identifier used in the API.'}
              slotProps={{ htmlInput: { className: 'mono' } }}
            />
          </Box>
          <TextField label="Description" value={description} onChange={(e) => setDescription(e.target.value)} slotProps={{ htmlInput: { maxLength: 255 } }} />
          <TextField
            select label="Start from an existing role" value={from}
            onChange={(e) => {
              setFrom(e.target.value);
              const r = roles.find((x) => x.name === e.target.value);
              setPerms(new Set(r?.permissions ?? []));
            }}
            helperText="Copies that role's permissions as a starting point (you can still change them)."
          >
            <MenuItem value="">Empty — no permissions</MenuItem>
            {roles.map((r) => (
              <MenuItem key={r.name} value={r.name}>
                {roleLabel(r.name)} ({r.permissions.length})
              </MenuItem>
            ))}
          </TextField>
          <Box>
            <Typography variant="subtitle2" sx={{ mb: 1 }}>
              Permissions ({perms.size} selected)
            </Typography>
            <PermissionPicker permissions={permissions} value={perms} onChange={setPerms} />
          </Box>
          <TextField
            label="Audit note" required multiline minRows={2} value={note} onChange={(e) => setNote(e.target.value)}
            error={submitted && !!noteErr} helperText={submitted && noteErr ? noteErr : 'Why is this role needed? Stored with the audit record.'}
            slotProps={{ htmlInput: { maxLength: 500 } }}
          />
          {error && <Alert severity="error">{error}</Alert>}
        </Stack>
      </DialogContent>
      <DialogActions sx={{ px: 3, py: 2 }}>
        <Button onClick={onClose} disabled={create.isPending}>
          Cancel
        </Button>
        <Button variant="contained" onClick={submit} disabled={create.isPending}>
          {create.isPending ? 'Creating…' : 'Create role'}
        </Button>
      </DialogActions>
    </Dialog>
  );
}

// ------------------------------------------------------------------------------------------------ description
export function EditDescriptionDialog({ open, role, onClose, onSaved }: { open: boolean; role?: AdminRole; onClose: () => void; onSaved: () => void }) {
  const [text, setText] = useState('');
  const [error, setError] = useState<string | null>(null);
  const save = useAdminMutation((v: { name: string; description: string }) => adminApi.updateRole(v.name, { description: v.description }), ['/admin/roles']);
  useEffect(() => {
    if (open) {
      setText(role?.description ?? '');
      setError(null);
    }
  }, [open, role]);
  if (!role) return null;
  return (
    <Dialog open={open} onClose={save.isPending ? undefined : onClose} fullWidth maxWidth="xs">
      <DialogTitle>Description — {roleLabel(role.name)}</DialogTitle>
      <DialogContent>
        <TextField
          fullWidth autoFocus multiline minRows={2} margin="dense" label="Description" value={text} onChange={(e) => setText(e.target.value)} slotProps={{ htmlInput: { maxLength: 255 } }}
        />
        {error && <Alert severity="error" sx={{ mt: 1 }}>{error}</Alert>}
      </DialogContent>
      <DialogActions sx={{ px: 3, pb: 2 }}>
        <Button onClick={onClose} disabled={save.isPending}>
          Cancel
        </Button>
        <Button
          variant="contained" disabled={save.isPending || text === (role.description ?? '')}
          onClick={async () => {
            try {
              await save.mutateAsync({ name: role.name, description: text });
              onSaved();
              onClose();
            } catch (e) {
              setError(toApiError(e).message);
            }
          }}
        >
          Save
        </Button>
      </DialogActions>
    </Dialog>
  );
}
