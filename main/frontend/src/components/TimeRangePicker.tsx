import { Alert, Box, Button, Dialog, DialogActions, DialogContent, DialogTitle, Menu, MenuItem, TextField, ToggleButton, ToggleButtonGroup } from '@mui/material';
import ScheduleIcon from '@mui/icons-material/Schedule';
import ArrowDropDownIcon from '@mui/icons-material/ArrowDropDown';
import { useState } from 'react';
import { RANGE_OPTIONS, rangeLabel, useTimeRange, type RangeKey, type TimeRangeValue } from '@/stores/timeRange';

interface Props {
  /** Controlled mode. Omit both to bind to the global time-range store (shared by all modules). */
  value?: TimeRangeValue;
  onChange?: (v: TimeRangeValue) => void;
  /** `menu` = compact button + dropdown (top bar); `chips` = inline toggle group (page toolbars). */
  variant?: 'menu' | 'chips';
}

const toLocalInput = (iso: string | null): string => {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  const p = (n: number) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}`;
};

/** Time-range selector: 15 m · 1 h · 24 h · 7 d · 30 d · custom (docs/05 §3). Custom ranges are validated (from < to). */
export function TimeRangePicker({ value, onChange, variant = 'menu' }: Props) {
  const store = useTimeRange();
  const current: TimeRangeValue = value ?? { range: store.range, from: store.from, to: store.to };
  const [anchor, setAnchor] = useState<HTMLElement | null>(null);
  const [customOpen, setCustomOpen] = useState(false);
  const [from, setFrom] = useState('');
  const [to, setTo] = useState('');
  const [err, setErr] = useState<string | null>(null);

  const apply = (v: TimeRangeValue) => {
    if (onChange) onChange(v);
    else if (v.range === 'custom' && v.from && v.to) store.setCustom(v.from, v.to);
    else if (v.range !== 'custom') store.setRange(v.range);
  };

  const choose = (key: RangeKey) => {
    setAnchor(null);
    if (key === 'custom') {
      setFrom(toLocalInput(current.from) || toLocalInput(new Date(Date.now() - 24 * 3600_000).toISOString()));
      setTo(toLocalInput(current.to) || toLocalInput(new Date().toISOString()));
      setErr(null);
      setCustomOpen(true);
    } else apply({ range: key, from: null, to: null });
  };

  const submitCustom = () => {
    const f = new Date(from);
    const t = new Date(to);
    if (Number.isNaN(f.getTime()) || Number.isNaN(t.getTime())) return setErr('Enter both a start and an end date/time.');
    if (f >= t) return setErr('The start must be earlier than the end.');
    if (t.getTime() > Date.now() + 60_000) return setErr('The end cannot be in the future.');
    apply({ range: 'custom', from: f.toISOString(), to: t.toISOString() });
    setCustomOpen(false);
  };

  return (
    <>
      {variant === 'chips' ? (
        <ToggleButtonGroup
          size="small"
          exclusive
          value={current.range}
          onChange={(_, k: RangeKey | null) => k && choose(k)}
          aria-label="Time range"
        >
          {RANGE_OPTIONS.map((o) => (
            <ToggleButton key={o.key} value={o.key} sx={{ px: 1.25, textTransform: 'none' }}>
              {o.key === 'custom' ? 'Custom' : o.key}
            </ToggleButton>
          ))}
        </ToggleButtonGroup>
      ) : (
        <Button
          variant="outlined"
          color="inherit"
          onClick={(e) => setAnchor(e.currentTarget)}
          startIcon={<ScheduleIcon fontSize="small" />}
          endIcon={<ArrowDropDownIcon />}
          aria-haspopup="menu"
          aria-label={`Time range: ${rangeLabel(current)}`}
          sx={{ borderColor: 'divider', maxWidth: 280 }}
        >
          <Box component="span" sx={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
            {rangeLabel(current)}
          </Box>
        </Button>
      )}
      <Menu anchorEl={anchor} open={Boolean(anchor)} onClose={() => setAnchor(null)}>
        {RANGE_OPTIONS.map((o) => (
          <MenuItem key={o.key} selected={o.key === current.range} onClick={() => choose(o.key)}>
            {o.label}
          </MenuItem>
        ))}
      </Menu>
      <Dialog open={customOpen} onClose={() => setCustomOpen(false)} maxWidth="xs" fullWidth>
        <DialogTitle>Custom time range</DialogTitle>
        <DialogContent sx={{ display: 'flex', flexDirection: 'column', gap: 2, pt: '8px !important' }}>
          <TextField label="From" type="datetime-local" value={from} onChange={(e) => setFrom(e.target.value)} InputLabelProps={{ shrink: true }} />
          <TextField label="To" type="datetime-local" value={to} onChange={(e) => setTo(e.target.value)} InputLabelProps={{ shrink: true }} />
          {err && <Alert severity="error">{err}</Alert>}
        </DialogContent>
        <DialogActions sx={{ px: 3, pb: 2 }}>
          <Button onClick={() => setCustomOpen(false)}>Cancel</Button>
          <Button variant="contained" onClick={submitCustom}>
            Apply
          </Button>
        </DialogActions>
      </Dialog>
    </>
  );
}
