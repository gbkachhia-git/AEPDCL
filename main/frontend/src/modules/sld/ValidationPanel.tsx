import { Alert, Box, Chip, List, ListItemButton, ListItemText, Paper, Stack, Typography } from '@mui/material';
import ErrorOutlineIcon from '@mui/icons-material/ErrorOutline';
import WarningAmberIcon from '@mui/icons-material/WarningAmber';
import InfoOutlinedIcon from '@mui/icons-material/InfoOutlined';
import CheckCircleOutlineIcon from '@mui/icons-material/CheckCircleOutline';
import { STATUS_COLORS } from '@/lib/status';
import { useSld } from './store';

const ICON = { error: <ErrorOutlineIcon fontSize="small" sx={{ color: STATUS_COLORS.critical }} />, warning: <WarningAmberIcon fontSize="small" sx={{ color: STATUS_COLORS.warning }} />, info: <InfoOutlinedIcon fontSize="small" color="info" /> };

/** Grid-rule validation results (server authoritative); click an issue to centre and select the offending element. */
export function ValidationPanel() {
  const v = useSld((s) => s.validation);
  const focus = useSld((s) => s.focusNode);
  const nodes = useSld((s) => s.nodes);
  if (!v) return <Typography variant="body2" color="text.secondary" sx={{ p: 1 }}>Validating…</Typography>;
  const { errors = 0, warnings = 0, infos = 0 } = v.stats;
  const sorted = [...v.issues].sort((a, b) => ({ error: 0, warning: 1, info: 2 })[a.severity] - ({ error: 0, warning: 1, info: 2 })[b.severity]);
  const label = (id: string) => nodes.find((n) => n.id === id)?.data?.asset_id ?? id;
  return (
    <Paper variant="outlined" sx={{ p: 1, height: '100%', overflowY: 'auto' }} aria-label="Validation">
      <Stack direction="row" spacing={1} alignItems="center" sx={{ mb: 1 }}>
        <Typography variant="overline" color="text.secondary">Grid-rule validation</Typography>
        <Chip size="small" color={errors ? 'error' : 'success'} label={errors ? `${errors} error${errors > 1 ? 's' : ''}` : 'Valid'} />
        {warnings > 0 && <Chip size="small" color="warning" variant="outlined" label={`${warnings} warning${warnings > 1 ? 's' : ''}`} />}
        {infos > 0 && <Chip size="small" variant="outlined" label={`${infos} info`} />}
      </Stack>
      {!sorted.length ? (
        <Alert icon={<CheckCircleOutlineIcon />} severity="success" variant="outlined">Connectivity, voltage levels and transformer connections all satisfy the grid rules.</Alert>
      ) : (
        <List dense disablePadding>
          {sorted.map((i, k) => (
            <ListItemButton key={`${i.rule}-${k}`} onClick={() => i.nodes[0] && focus(i.nodes[0])} disabled={!i.nodes.length} sx={{ borderRadius: 1, alignItems: 'flex-start' }}>
              <Box sx={{ mr: 1, mt: 0.25 }}>{ICON[i.severity]}</Box>
              <ListItemText
                primary={i.message}
                secondary={<>{i.rule}{i.nodes.length ? ` · ${i.nodes.slice(0, 4).map(label).join(', ')}${i.nodes.length > 4 ? '…' : ''}` : ''}</>}
                primaryTypographyProps={{ variant: 'body2' }} secondaryTypographyProps={{ variant: 'caption' }}
              />
            </ListItemButton>
          ))}
        </List>
      )}
    </Paper>
  );
}
