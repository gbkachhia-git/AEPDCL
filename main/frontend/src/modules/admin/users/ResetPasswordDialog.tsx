import {
  Alert, Box, Button, Dialog, DialogActions, DialogContent, DialogTitle, IconButton, InputAdornment, Stack, TextField, Tooltip, Typography,
} from '@mui/material';
import AutoFixHighIcon from '@mui/icons-material/AutoFixHigh';
import ContentCopyIcon from '@mui/icons-material/ContentCopy';
import VisibilityIcon from '@mui/icons-material/Visibility';
import VisibilityOffIcon from '@mui/icons-material/VisibilityOff';
import { useEffect, useState } from 'react';
import { toApiError } from '@/lib/http';
import { adminApi, useAdminMutation, type AdminUser } from '../api';
import { generatePassword, passwordHint } from '../lib/users';

interface Props {
  open: boolean;
  user?: AdminUser;
  onClose: () => void;
  onDone: (message: string) => void;
}

/**
 * Admin password reset. The new password is typed or generated, shown once so it can be handed over, and the server
 * revokes every session of the user. (The backend has no "must change at next login" flag: the hand-over note tells
 * the user to change it via their account menu — see docs/status/ADMIN-UI.md, gaps.)
 */
export function ResetPasswordDialog({ open, user, onClose, onDone }: Props) {
  const [pw, setPw] = useState('');
  const [show, setShow] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState(false);
  const [copied, setCopied] = useState(false);
  const reset = useAdminMutation((v: { id: number; pw: string }) => adminApi.resetPassword(v.id, v.pw), ['/admin/users']);

  useEffect(() => {
    if (open) {
      setPw('');
      setShow(false);
      setError(null);
      setDone(false);
      setCopied(false);
    }
  }, [open]);

  const hint = pw ? passwordHint(pw) : null;

  const submit = async () => {
    if (!user) return;
    const h = passwordHint(pw);
    if (!pw || h) {
      setError(h ?? 'Enter a new password.');
      return;
    }
    setError(null);
    try {
      await reset.mutateAsync({ id: user.id, pw });
      setDone(true);
      setShow(true);
      onDone(`Password reset for ${user.username}; all sessions revoked`);
    } catch (e) {
      setError(toApiError(e).message);
    }
  };

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(pw);
      setCopied(true);
    } catch {
      setError('Clipboard is not available in this browser — copy the password manually.');
    }
  };

  return (
    <Dialog open={open} onClose={reset.isPending ? undefined : onClose} fullWidth maxWidth="xs" aria-labelledby="reset-title">
      <DialogTitle id="reset-title">Reset password — {user?.username}</DialogTitle>
      <DialogContent>
        <Stack spacing={2} sx={{ pt: 0.5 }}>
          {done ? (
            <Alert severity="success">
              Password changed and every session of <strong>{user?.username}</strong> was revoked. Hand the password over through a secure channel and ask them to change it after
              signing in.
            </Alert>
          ) : (
            <Typography variant="body2" color="text.secondary">
              Sets a new password and signs the user out everywhere. The failed-login counter and any lockout are cleared.
            </Typography>
          )}
          <TextField
            label="New password" value={pw} type={show ? 'text' : 'password'} autoFocus disabled={done || reset.isPending}
            onChange={(e) => { setPw(e.target.value); setError(null); setCopied(false); }}
            error={!!error || !!hint} helperText={error ?? hint ?? 'At least 8 characters with a letter and a digit.'}
            slotProps={{
              htmlInput: { autoComplete: 'new-password', className: 'mono' },
              input: {
                endAdornment: (
                  <InputAdornment position="end">
                    {!done && (
                      <Tooltip title="Generate a strong password">
                        <IconButton aria-label="Generate password" onClick={() => { setPw(generatePassword()); setShow(true); }}>
                          <AutoFixHighIcon fontSize="small" />
                        </IconButton>
                      </Tooltip>
                    )}
                    <IconButton aria-label={show ? 'Hide password' : 'Show password'} onClick={() => setShow((s) => !s)}>
                      {show ? <VisibilityOffIcon fontSize="small" /> : <VisibilityIcon fontSize="small" />}
                    </IconButton>
                  </InputAdornment>
                ),
              },
            }}
          />
          {done && (
            <Box>
              <Button startIcon={<ContentCopyIcon />} onClick={copy} variant="outlined">
                {copied ? 'Copied' : 'Copy password'}
              </Button>
            </Box>
          )}
        </Stack>
      </DialogContent>
      <DialogActions sx={{ px: 3, pb: 2 }}>
        {done ? (
          <Button variant="contained" onClick={onClose}>
            Done
          </Button>
        ) : (
          <>
            <Button onClick={onClose} disabled={reset.isPending}>
              Cancel
            </Button>
            <Button variant="contained" color="warning" onClick={submit} disabled={reset.isPending || !pw}>
              {reset.isPending ? 'Resetting…' : 'Reset password'}
            </Button>
          </>
        )}
      </DialogActions>
    </Dialog>
  );
}
