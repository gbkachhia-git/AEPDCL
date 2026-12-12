import { Box, Checkbox, FormControlLabel, Tooltip, Typography } from '@mui/material';
import SecurityIcon from '@mui/icons-material/Security';
import { domainState, groupPermissions, isSensitive, permissionAction, setDomain, type PermissionDef } from '../lib/permissions';

interface Props {
  permissions: PermissionDef[];
  value: ReadonlySet<string>;
  onChange: (next: Set<string>) => void;
  disabled?: boolean;
}

/** Grouped permission checklist (domain header = tri-state "select all"). Used when creating a custom role. */
export function PermissionPicker({ permissions, value, onChange, disabled }: Props) {
  const groups = groupPermissions(permissions);
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 1.5 }}>
      {groups.map((g) => {
        const st = domainState(value, g);
        return (
          <Box key={g.domain} sx={{ border: 1, borderColor: 'divider', borderRadius: 1, p: 1 }}>
            <FormControlLabel
              control={
                <Checkbox
                  size="small" disabled={disabled} checked={st === 'all'} indeterminate={st === 'some'}
                  onChange={() => onChange(setDomain(value, g, st !== 'all'))}
                  inputProps={{ 'aria-label': `Select all ${g.label} permissions` }}
                />
              }
              label={<Typography variant="subtitle2">{g.label}</Typography>}
            />
            <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', sm: '1fr 1fr' }, columnGap: 2, pl: 3 }}>
              {g.permissions.map((p) => (
                <FormControlLabel
                  key={p.name}
                  control={
                    <Checkbox
                      size="small" disabled={disabled} checked={value.has(p.name)}
                      onChange={(e) => {
                        const next = new Set(value);
                        if (e.target.checked) next.add(p.name);
                        else next.delete(p.name);
                        onChange(next);
                      }}
                    />
                  }
                  label={
                    <Tooltip title={p.description ?? ''} placement="top-start" enterDelay={400}>
                      <Box sx={{ display: 'flex', alignItems: 'center', gap: 0.5 }}>
                        <Typography variant="body2" className="mono" sx={{ fontSize: '0.78rem' }}>
                          {permissionAction(p.name) || p.name}
                        </Typography>
                        {isSensitive(p.name) && <SecurityIcon sx={{ fontSize: 14, color: 'warning.main' }} titleAccess="Sensitive permission" />}
                      </Box>
                    </Tooltip>
                  }
                />
              ))}
            </Box>
          </Box>
        );
      })}
    </Box>
  );
}
