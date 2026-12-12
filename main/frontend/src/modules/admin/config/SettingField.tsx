import {
  Box, Button, Chip, FormControlLabel, IconButton, InputAdornment, MenuItem, Switch, TextField, Tooltip, Typography,
} from '@mui/material';
import RestartAltIcon from '@mui/icons-material/RestartAlt';
import { useState } from 'react';
import { relativeTime } from '../components/AdminPage';
import { formatSettingValue, labelFor, unitFor, type ConfigSetting, type Raw } from '../lib/settings';

interface Props {
  setting: ConfigSetting;
  /** current draft text (undefined = untouched, showing the saved value) */
  raw?: Raw;
  /** secret draft: undefined = untouched, string = replacement typed, null = marked for clearing */
  secret?: string | null;
  error?: string | null;
  dirty: boolean;
  /** is the effective value equal to the seeded default? (disables the reset button) */
  atDefault: boolean;
  disabled?: boolean;
  onChange: (raw: Raw) => void;
  onSecret: (value: string | null | undefined) => void;
  onReset: () => void;
}

const constraintText = (s: ConfigSetting): string | null => {
  const c = s.constraints;
  if (!c || (c.min === undefined && c.max === undefined)) return null;
  return `Allowed: ${c.min ?? '−∞'} to ${c.max ?? '∞'}${unitFor(s) ? ' ' + unitFor(s) : ''}`;
};

/** One typed setting: number / integer / select / string / bool inputs and a write-only secret editor. */
export function SettingField({ setting: s, raw, secret, error, dirty, atDefault, disabled, onChange, onSecret, onReset }: Props) {
  const unit = unitFor(s);
  const label = labelFor(s.key);
  const rangeText = constraintText(s);
  const id = `setting-${s.key}`;
  const helper = error ?? [s.description, rangeText].filter(Boolean).join(' · ');
  const hasDefault = s.has_default !== false;
  const canReset = hasDefault && !disabled && !atDefault && !(s.is_secret && s.default !== '');

  return (
    <Box
      data-setting={s.key}
      sx={{
        display: 'grid', gridTemplateColumns: { xs: '1fr', sm: 'minmax(180px, 0.8fr) minmax(0, 1.6fr)' }, columnGap: 3, rowGap: 0.75, py: 1.5,
        borderBottom: 1, borderColor: 'divider', '&:last-of-type': { borderBottom: 0 }, position: 'relative',
        ...(dirty ? { '&::before': { content: '""', position: 'absolute', left: -12, top: 10, bottom: 10, width: 3, borderRadius: 2, bgcolor: 'warning.main' } } : {}),
      }}
    >
      <Box sx={{ minWidth: 0 }}>
        <Box sx={{ display: 'flex', alignItems: 'center', gap: 0.75, flexWrap: 'wrap' }}>
          <Typography component="label" htmlFor={id} variant="subtitle2">
            {label}
          </Typography>
          {dirty && <Chip label="modified" size="small" color="warning" variant="outlined" sx={{ height: 18, fontSize: '0.62rem' }} />}
          {!dirty && hasDefault && !s.is_default && <Chip label="customised" size="small" variant="outlined" sx={{ height: 18, fontSize: '0.62rem' }} />}
        </Box>
        <Typography variant="caption" className="mono" color="text.secondary" sx={{ display: 'block', wordBreak: 'break-all' }}>
          {s.key}
        </Typography>
        <Typography variant="caption" color="text.secondary" sx={{ display: 'block' }}>
          Default: <span className="mono">{!hasDefault ? 'not recorded' : s.is_secret ? (s.default ? '(from environment)' : 'empty') : formatSettingValue(s.default)}{unit && !s.is_secret ? ` ${unit}` : ''}</span>
          {s.updated_by ? ` · changed by ${s.updated_by}${s.updated_at ? `, ${relativeTime(s.updated_at)}` : ''}` : ''}
        </Typography>
      </Box>

      <Box sx={{ display: 'flex', alignItems: 'flex-start', gap: 0.5, minWidth: 0 }}>
        <Box sx={{ flex: 1, minWidth: 0 }}>
          {s.is_secret ? (
            <SecretEditor setting={s} value={secret} disabled={disabled} helper={helper} error={error} onChange={onSecret} id={id} />
          ) : s.value_type === 'bool' ? (
            <FormControlLabel
              control={<Switch id={id} checked={raw === undefined ? Boolean(s.value) : Boolean(raw)} disabled={disabled} onChange={(e) => onChange(e.target.checked)} />}
              label={<Typography variant="body2" color={error ? 'error' : 'text.secondary'}>{helper}</Typography>}
            />
          ) : s.value_type === 'select' ? (
            <TextField
              id={id} select fullWidth value={raw === undefined ? String(s.value ?? '') : String(raw)} disabled={disabled}
              onChange={(e) => onChange(e.target.value)} error={!!error} helperText={helper}
            >
              {(s.constraints?.options ?? []).map((o) => (
                <MenuItem key={o} value={o}>
                  {o}
                </MenuItem>
              ))}
            </TextField>
          ) : (
            <TextField
              id={id} fullWidth value={raw === undefined ? formatForInput(s) : String(raw)} disabled={disabled}
              onChange={(e) => onChange(e.target.value)} error={!!error} helperText={helper}
              placeholder={s.value_type === 'string' ? '(empty)' : undefined}
              slotProps={{
                htmlInput: {
                  inputMode: s.value_type === 'number' || s.value_type === 'integer' ? 'decimal' : 'text',
                  className: s.value_type === 'string' ? undefined : 'mono',
                  'aria-label': label,
                  autoComplete: 'off',
                },
                input: unit ? { endAdornment: <InputAdornment position="end">{unit}</InputAdornment> } : undefined,
              }}
            />
          )}
        </Box>
        <Tooltip title={!hasDefault ? 'No default is recorded for this setting' : atDefault ? 'Already at the default' : canReset ? 'Reset to default' : 'This secret cannot be reset to its environment default here'}>
          <span>
            <IconButton aria-label={`Reset ${label} to default`} onClick={onReset} disabled={!canReset} sx={{ mt: 0.5 }}>
              <RestartAltIcon fontSize="small" />
            </IconButton>
          </span>
        </Tooltip>
      </Box>
    </Box>
  );
}

const formatForInput = (s: ConfigSetting): string => (s.value === null || s.value === undefined ? '' : typeof s.value === 'number' ? String(Number(s.value.toPrecision(12))) : String(s.value));

function SecretEditor({
  setting, value, disabled, helper, error, onChange, id,
}: { setting: ConfigSetting; value?: string | null; disabled?: boolean; helper: string; error?: string | null; onChange: (v: string | null | undefined) => void; id: string }) {
  const [replacing, setReplacing] = useState(false);
  const cleared = value === null;
  const typed = typeof value === 'string';

  if (replacing || typed) {
    return (
      <Box sx={{ display: 'flex', gap: 1, alignItems: 'flex-start', flexWrap: 'wrap' }}>
        <TextField
          id={id} type="password" fullWidth autoFocus value={value ?? ''} disabled={disabled} placeholder="Enter the new value"
          onChange={(e) => onChange(e.target.value === '' ? undefined : e.target.value)} error={!!error} helperText={error ?? 'Write-only: the stored value is never sent back to the browser. Leave empty to keep the current one.'}
          slotProps={{ htmlInput: { autoComplete: 'new-password', 'aria-label': `${labelFor(setting.key)} (new value)` } }}
          sx={{ flex: '1 1 240px' }}
        />
        <Button onClick={() => { setReplacing(false); onChange(undefined); }} sx={{ mt: 0.5 }}>
          Keep current
        </Button>
      </Box>
    );
  }
  return (
    <Box>
      <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, flexWrap: 'wrap', minHeight: 40 }}>
        <Chip
          label={cleared ? 'Will be cleared on save' : setting.has_value ? '•••••••• configured' : 'Not set'}
          color={cleared ? 'warning' : setting.has_value ? 'success' : 'default'} variant="outlined"
        />
        <Button onClick={() => setReplacing(true)} disabled={disabled}>
          {setting.has_value ? 'Replace…' : 'Set value…'}
        </Button>
        {cleared ? (
          <Button onClick={() => onChange(undefined)}>Undo clear</Button>
        ) : (
          setting.has_value && (
            <Button color="error" onClick={() => onChange(null)} disabled={disabled}>
              Clear
            </Button>
          )
        )}
      </Box>
      <Typography variant="caption" color={error ? 'error' : 'text.secondary'}>
        {helper}
      </Typography>
    </Box>
  );
}
