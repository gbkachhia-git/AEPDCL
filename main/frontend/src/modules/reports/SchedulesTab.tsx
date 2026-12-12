import { Alert, Box, Button, Checkbox, Chip, Dialog, DialogActions, DialogContent, DialogTitle, FormControlLabel, IconButton, MenuItem, Paper, Stack, Switch, Table, TableBody, TableCell, TableContainer, TableHead, TableRow, TextField, Tooltip, Typography } from '@mui/material';
import AddIcon from '@mui/icons-material/Add';
import DeleteOutlineIcon from '@mui/icons-material/DeleteOutline';
import EditIcon from '@mui/icons-material/Edit';
import PlayArrowIcon from '@mui/icons-material/PlayArrow';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useEffect, useState } from 'react';
import { EmptyState, ErrorState, LoadingState } from '@/components';
import { useApi, useApiQuery } from '@/hooks/useApi';
import { errorMessage } from '@/lib/http';
import { useAuth } from '@/stores/auth';
import { API_RANGES, emptySchedule, scheduleSummary, SCOPE_LABELS, statusColor, validateSchedule, WEEKDAYS } from './helpers';
import { ScopePicker } from './ScopePicker';
import type { CatalogItem, ReportFormat, ReportParams, Schedule, ScheduleForm } from './types';

const toForm = (s: Schedule): ScheduleForm => ({
  name: s.name, report_id: s.report_id, params: s.params, format: s.format, frequency: s.frequency, hour: s.hour, minute: s.minute, weekday: s.weekday ?? 0,
  day_of_month: s.day_of_month ?? 1, enabled: s.enabled, recipients: s.recipients ?? [],
});

export function ScheduleDialog({ open, initial, editId, catalog, onClose }: { open: boolean; initial: ScheduleForm | null; editId: number | null; catalog: CatalogItem[]; onClose: () => void }) {
  const api = useApi();
  const qc = useQueryClient();
  const [f, setF] = useState<ScheduleForm | null>(initial);
  const [recipients, setRecipients] = useState('');
  useEffect(() => {
    setF(initial);
    setRecipients((initial?.recipients ?? []).join(', '));
  }, [initial, open]);
  const save = useMutation({
    mutationFn: () => {
      const body = { ...f!, recipients: recipients.split(/[\s,;]+/).filter(Boolean), weekday: f!.frequency === 'weekly' ? f!.weekday : null, day_of_month: f!.frequency === 'monthly' ? f!.day_of_month : null };
      return editId ? api.put(`/reports/schedules/${editId}`, body) : api.post('/reports/schedules', body);
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['/reports/schedules'] });
      onClose();
    },
  });
  if (!f) return null;
  const item = catalog.find((c) => c.id === f.report_id);
  const problem = validateSchedule(f);
  const set = (patch: Partial<ScheduleForm>) => setF({ ...f, ...patch });
  const setParams = (patch: Partial<ReportParams>) => setF({ ...f, params: { ...f.params, ...patch } });
  return (
    <Dialog open={open} onClose={onClose} fullWidth maxWidth="sm" aria-labelledby="sched-title">
      <DialogTitle id="sched-title">{editId ? 'Edit schedule' : 'New schedule'}</DialogTitle>
      <DialogContent>
        <Stack spacing={2} sx={{ pt: 1 }}>
          <TextField size="small" label="Name" value={f.name} onChange={(e) => set({ name: e.target.value })} autoFocus />
          <TextField select size="small" label="Report" value={f.report_id} onChange={(e) => set({ report_id: e.target.value, params: { ...f.params, scope_type: 'network', scope_id: undefined, options: {} } })}>
            {catalog.map((c) => <MenuItem key={c.id} value={c.id}>{c.title}</MenuItem>)}
          </TextField>
          <Stack direction="row" spacing={1.5} flexWrap="wrap" useFlexGap>
            <TextField select size="small" label="Window (relative)" value={f.params.range} onChange={(e) => setParams({ range: e.target.value })} sx={{ minWidth: 170 }} helperText="Re-anchored at every run">
              {API_RANGES.filter((r) => !item || item.ranges.includes(r)).map((r) => <MenuItem key={r} value={r}>last {r}</MenuItem>)}
            </TextField>
            <TextField select size="small" label="Scope" value={f.params.scope_type} onChange={(e) => setParams({ scope_type: e.target.value, scope_id: undefined })} sx={{ minWidth: 170 }}>
              {(item?.scope_types ?? ['network']).map((s) => <MenuItem key={s} value={s}>{SCOPE_LABELS[s] ?? s}</MenuItem>)}
            </TextField>
            {f.params.scope_type !== 'network' && <ScopePicker scopeType={f.params.scope_type} value={f.params.scope_id ?? null} onChange={(id) => setParams({ scope_id: id })} />}
          </Stack>
          <Stack direction="row" spacing={1.5} flexWrap="wrap" useFlexGap>
            <TextField select size="small" label="Frequency" value={f.frequency} onChange={(e) => set({ frequency: e.target.value as ScheduleForm['frequency'] })} sx={{ minWidth: 140 }}>
              {['hourly', 'daily', 'weekly', 'monthly'].map((x) => <MenuItem key={x} value={x}>{x}</MenuItem>)}
            </TextField>
            {f.frequency === 'weekly' && <TextField select size="small" label="Weekday" value={f.weekday ?? 0} onChange={(e) => set({ weekday: Number(e.target.value) })} sx={{ minWidth: 140 }}>{WEEKDAYS.map((d, i) => <MenuItem key={d} value={i}>{d}</MenuItem>)}</TextField>}
            {f.frequency === 'monthly' && <TextField size="small" type="number" label="Day of month" value={f.day_of_month ?? 1} onChange={(e) => set({ day_of_month: Number(e.target.value) })} slotProps={{ htmlInput: { min: 1, max: 28 } }} sx={{ width: 130 }} />}
            {f.frequency !== 'hourly' && <TextField size="small" type="number" label="Hour (IST)" value={f.hour} onChange={(e) => set({ hour: Number(e.target.value) })} slotProps={{ htmlInput: { min: 0, max: 23 } }} sx={{ width: 110 }} />}
            <TextField size="small" type="number" label="Minute" value={f.minute} onChange={(e) => set({ minute: Number(e.target.value) })} slotProps={{ htmlInput: { min: 0, max: 59 } }} sx={{ width: 100 }} />
            <TextField select size="small" label="Format" value={f.format} onChange={(e) => set({ format: e.target.value as ReportFormat })} sx={{ width: 110 }}>
              {['pdf', 'xlsx', 'csv'].map((x) => <MenuItem key={x} value={x}>{x.toUpperCase()}</MenuItem>)}
            </TextField>
          </Stack>
          <TextField size="small" label="Also notify (usernames)" value={recipients} onChange={(e) => setRecipients(e.target.value)} helperText="Comma-separated; you are always notified. A notification is created when each run completes." />
          <FormControlLabel control={<Checkbox checked={f.enabled} onChange={(e) => set({ enabled: e.target.checked })} />} label="Enabled" />
          {problem && <Alert severity="warning" variant="outlined">{problem}</Alert>}
          {save.error && <Alert severity="error">{errorMessage(save.error)}</Alert>}
          <Typography variant="caption" color="text.secondary">{scheduleSummary(f)}. Files are stored with the other runs and appear in “Run history”.</Typography>
        </Stack>
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="contained" disabled={!!problem || save.isPending} onClick={() => save.mutate()}>{editId ? 'Save changes' : 'Create schedule'}</Button>
      </DialogActions>
    </Dialog>
  );
}

export function SchedulesTab({ draft, onDraftHandled }: { draft: ScheduleForm | null; onDraftHandled: () => void }) {
  const api = useApi();
  const qc = useQueryClient();
  const can = useAuth((s) => s.can);
  const q = useApiQuery<{ items: Schedule[] }>('/reports/schedules');
  const cat = useApiQuery<{ items: CatalogItem[] }>('/reports/catalog');
  const [dlg, setDlg] = useState<{ form: ScheduleForm; id: number | null } | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [info, setInfo] = useState<string | null>(null);
  const catalog = cat.data?.items ?? [];
  useEffect(() => {
    if (draft) {
      setDlg({ form: draft, id: null });
      onDraftHandled();
    }
  }, [draft]); // eslint-disable-line react-hooks/exhaustive-deps
  const toggle = useMutation({
    mutationFn: (s: Schedule) => api.put(`/reports/schedules/${s.id}`, { ...toForm(s), enabled: !s.enabled }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['/reports/schedules'] }),
    onError: (e) => setErr(errorMessage(e)),
  });
  const del = useMutation({
    mutationFn: (id: number) => api.del(`/reports/schedules/${id}`),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['/reports/schedules'] }),
    onError: (e) => setErr(errorMessage(e)),
  });
  const runNow = useMutation({
    mutationFn: (id: number) => api.post<{ run: { status: string; run_id: string } | null }>(`/reports/schedules/${id}/run`),
    onSuccess: (r) => {
      setInfo(r.run ? `Run ${r.run.run_id} finished: ${r.run.status}. Find the file under “Run history”.` : 'The schedule could not run (see its last error).');
      qc.invalidateQueries({ queryKey: ['/reports/schedules'] });
      qc.invalidateQueries({ queryKey: ['/reports/runs'] });
    },
    onError: (e) => setErr(errorMessage(e)),
  });
  const title = (id: string) => catalog.find((c) => c.id === id)?.title ?? id;

  if (q.isLoading) return <LoadingState />;
  if (q.error) return <ErrorState error={q.error} onRetry={() => q.refetch()} />;
  const items = q.data?.items ?? [];
  return (
    <Stack spacing={1.5}>
      <Stack direction="row" alignItems="center" spacing={1}>
        <Typography variant="body2" color="text.secondary" sx={{ flex: 1 }}>Recurring reports run on the server at the chosen time (Asia/Kolkata), are stored with a checksum and notify you when finished.</Typography>
        {can('reports:generate') && catalog.length > 0 && <Button variant="contained" size="small" startIcon={<AddIcon />} onClick={() => setDlg({ form: emptySchedule(catalog[0].id, { range: catalog[0].default_range === '15m' ? '24h' : catalog[0].default_range, scope_type: 'network', options: {} }), id: null })}>New schedule</Button>}
      </Stack>
      {err && <Alert severity="error" onClose={() => setErr(null)}>{err}</Alert>}
      {info && <Alert severity="success" onClose={() => setInfo(null)}>{info}</Alert>}
      {items.length === 0 ? (
        <EmptyState title="No schedules yet" description="Create one here, or press “Schedule…” on a report in the Catalog tab." />
      ) : (
        <TableContainer component={Paper} variant="outlined">
          <Table size="small" aria-label="Report schedules">
            <TableHead><TableRow><TableCell>Name</TableCell><TableCell>Report</TableCell><TableCell>When</TableCell><TableCell>Window</TableCell><TableCell>Next run</TableCell><TableCell>Last run</TableCell><TableCell align="center">Enabled</TableCell><TableCell align="right">Actions</TableCell></TableRow></TableHead>
            <TableBody>
              {items.map((s) => (
                <TableRow key={s.id} hover>
                  <TableCell>{s.name}</TableCell>
                  <TableCell>{title(s.report_id)} <Chip size="small" variant="outlined" label={s.format.toUpperCase()} /></TableCell>
                  <TableCell>{scheduleSummary(s)}</TableCell>
                  <TableCell>last {s.params.range} · {s.params.scope_type === 'network' ? 'network' : `${s.params.scope_type} ${s.params.scope_id ?? ''}`}</TableCell>
                  <TableCell>{s.next_run_at ? new Date(s.next_run_at).toLocaleString() : '—'}</TableCell>
                  <TableCell>{s.last_run_at ? <Tooltip title={s.last_error ?? ''}><Chip size="small" color={statusColor(s.last_status ?? '')} label={`${s.last_status ?? '—'} · ${new Date(s.last_run_at).toLocaleString()}`} /></Tooltip> : '—'}</TableCell>
                  <TableCell align="center"><Switch size="small" checked={s.enabled} disabled={!can('reports:generate')} onChange={() => toggle.mutate(s)} inputProps={{ 'aria-label': `Enable ${s.name}` }} /></TableCell>
                  <TableCell align="right">
                    <Box sx={{ display: 'inline-flex', gap: 0.5 }}>
                      {can('reports:generate') && <Tooltip title="Run now"><IconButton size="small" aria-label={`Run ${s.name} now`} disabled={runNow.isPending} onClick={() => runNow.mutate(s.id)}><PlayArrowIcon fontSize="small" /></IconButton></Tooltip>}
                      {can('reports:generate') && <Tooltip title="Edit"><IconButton size="small" aria-label={`Edit ${s.name}`} onClick={() => setDlg({ form: toForm(s), id: s.id })}><EditIcon fontSize="small" /></IconButton></Tooltip>}
                      {can('reports:generate') && <Tooltip title="Delete"><IconButton size="small" aria-label={`Delete ${s.name}`} onClick={() => del.mutate(s.id)}><DeleteOutlineIcon fontSize="small" /></IconButton></Tooltip>}
                    </Box>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </TableContainer>
      )}
      <ScheduleDialog open={!!dlg} initial={dlg?.form ?? null} editId={dlg?.id ?? null} catalog={catalog} onClose={() => setDlg(null)} />
    </Stack>
  );
}
