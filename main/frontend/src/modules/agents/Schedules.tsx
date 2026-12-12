import { Alert, Box, Button, Dialog, DialogActions, DialogContent, DialogTitle, FormControlLabel, IconButton, MenuItem, Paper, Radio, RadioGroup, Stack, Switch, Table, TableBody, TableCell, TableHead, TableRow, TextField, Tooltip, Typography } from '@mui/material';
import AddIcon from '@mui/icons-material/Add';
import DeleteIcon from '@mui/icons-material/Delete';
import EditIcon from '@mui/icons-material/Edit';
import PlayArrowIcon from '@mui/icons-material/PlayArrow';
import { useState } from 'react';
import { ConfirmDialog } from '@/components/ConfirmDialog';
import { EmptyState } from '@/components/States';
import { useApi, useApiQuery } from '@/hooks/useApi';
import { errorMessage } from '@/lib/http';
import { useAgentsInvalidate, type Catalog, type Schedule } from './api';
import { scheduleText } from './format';
import { usePerms } from './perms';

interface Draft {
  name: string;
  target: 'workflow' | 'agent' | 'objective';
  workflow: string;
  agent_key: string;
  objective: string;
  params: string;
  mode: 'interval' | 'daily';
  interval_min: string;
  daily_at: string;
  enabled: boolean;
}

const blank = (cat?: Catalog): Draft => ({ name: '', target: 'workflow', workflow: cat?.workflows[0]?.key ?? 'executive_summary', agent_key: '', objective: '', params: '{}', mode: 'daily', interval_min: '60', daily_at: '07:30', enabled: true });

const fromSchedule = (s: Schedule): Draft => ({
  name: s.name,
  target: s.agent_key ? 'agent' : s.workflow ? 'workflow' : 'objective',
  workflow: s.workflow ?? 'executive_summary',
  agent_key: s.agent_key ?? '',
  objective: s.objective ?? '',
  params: JSON.stringify(s.params ?? {}),
  mode: s.interval_min ? 'interval' : 'daily',
  interval_min: String(s.interval_min ?? 60),
  daily_at: s.daily_at ?? '07:30',
  enabled: s.enabled,
});

function ScheduleDialog({ cat, id, initial, onClose, onSaved }: { cat: Catalog; id: number | null; initial: Draft; onClose: () => void; onSaved: () => void }) {
  const api = useApi();
  const [d, setD] = useState<Draft>(initial);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const set = <K extends keyof Draft>(k: K, v: Draft[K]) => setD((x) => ({ ...x, [k]: v }));
  const agents = [...cat.agents, ...cat.custom_agents];
  const save = async () => {
    setErr(null);
    let params: Record<string, unknown> = {};
    try {
      params = JSON.parse(d.params || '{}');
    } catch (e) {
      setErr(`Parameters are not valid JSON: ${(e as Error).message}`);
      return;
    }
    setBusy(true);
    try {
      const body = {
        name: d.name,
        workflow: d.target === 'workflow' ? d.workflow : null,
        agent_key: d.target === 'agent' ? d.agent_key : null,
        objective: d.target === 'objective' ? d.objective : null,
        params,
        interval_min: d.mode === 'interval' ? Number(d.interval_min) : null,
        daily_at: d.mode === 'daily' ? d.daily_at : null,
        enabled: d.enabled,
      };
      if (id) await api.put(`/agents/schedules/${id}`, body);
      else await api.post('/agents/schedules', body);
      onSaved();
      onClose();
    } catch (e) {
      setErr(errorMessage(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Dialog open onClose={busy ? undefined : onClose} fullWidth maxWidth="sm">
      <DialogTitle>{id ? 'Edit schedule' : 'New schedule'}</DialogTitle>
      <DialogContent>
        <Stack spacing={2} sx={{ mt: 1 }}>
          <TextField label="Name" value={d.name} onChange={(e) => set('name', e.target.value)} fullWidth required />
          <TextField select label="What to run" value={d.target} onChange={(e) => set('target', e.target.value as Draft['target'])}>
            <MenuItem value="workflow">A built-in workflow</MenuItem>
            <MenuItem value="agent">A single agent</MenuItem>
            <MenuItem value="objective">A natural-language objective</MenuItem>
          </TextField>
          {d.target === 'workflow' && (
            <TextField select label="Workflow" value={d.workflow} onChange={(e) => set('workflow', e.target.value)}>
              {cat.workflows.map((w) => (
                <MenuItem key={w.key} value={w.key}>
                  {w.name}
                </MenuItem>
              ))}
            </TextField>
          )}
          {d.target === 'agent' && (
            <TextField select label="Agent" value={d.agent_key} onChange={(e) => set('agent_key', e.target.value)}>
              {agents.map((a) => (
                <MenuItem key={a.key} value={a.key}>
                  {a.name}
                </MenuItem>
              ))}
            </TextField>
          )}
          {d.target === 'objective' && <TextField label="Objective" value={d.objective} onChange={(e) => set('objective', e.target.value)} multiline minRows={2} />}
          <TextField label="Parameters (JSON)" value={d.params} onChange={(e) => set('params', e.target.value)} slotProps={{ input: { sx: { fontFamily: 'monospace' } } }} />
          <RadioGroup row value={d.mode} onChange={(_, v) => set('mode', v as Draft['mode'])}>
            <FormControlLabel value="daily" control={<Radio />} label="Daily at (IST)" />
            <FormControlLabel value="interval" control={<Radio />} label="Every N minutes" />
          </RadioGroup>
          {d.mode === 'daily' ? (
            <TextField label="Time (HH:MM, IST)" value={d.daily_at} onChange={(e) => set('daily_at', e.target.value)} />
          ) : (
            <TextField label="Interval (minutes)" type="number" value={d.interval_min} onChange={(e) => set('interval_min', e.target.value)} />
          )}
          <FormControlLabel control={<Switch checked={d.enabled} onChange={(_, v) => set('enabled', v)} />} label="Enabled" />
          <Alert severity="info">Scheduled runs execute as you, produce reports and pending proposals, and notify you on completion. They never execute actions: approvals are always a human step.</Alert>
          {err && <Alert severity="error">{err}</Alert>}
        </Stack>
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose} disabled={busy}>
          Cancel
        </Button>
        <Button variant="contained" onClick={save} disabled={busy || !d.name || (d.target === 'agent' && !d.agent_key) || (d.target === 'objective' && !d.objective.trim())}>
          {busy ? 'Saving…' : 'Save'}
        </Button>
      </DialogActions>
    </Dialog>
  );
}

export function SchedulesTab({ onOpenRun }: { onOpenRun: (id: string) => void }) {
  const perms = usePerms();
  const api = useApi();
  const invalidate = useAgentsInvalidate();
  const q = useApiQuery<{ items: Schedule[] }>('/agents/schedules');
  const cat = useApiQuery<Catalog>('/agents/catalog');
  const [dlg, setDlg] = useState<{ id: number | null; draft: Draft } | null>(null);
  const [del, setDel] = useState<Schedule | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const canManage = perms.includes('ai:agents:manage') || perms.includes('*');
  const items = q.data?.items ?? [];
  const runNow = async (s: Schedule) => {
    setErr(null);
    try {
      const r = await api.post<{ id: string }>(`/agents/schedules/${s.id}/run-now`);
      await invalidate();
      onOpenRun(r.id);
    } catch (e) {
      setErr(errorMessage(e));
    }
  };
  const toggle = async (s: Schedule, enabled: boolean) => {
    setErr(null);
    try {
      await api.put(`/agents/schedules/${s.id}`, { name: s.name, workflow: s.workflow, agent_key: s.agent_key, objective: s.objective, params: s.params ?? {}, interval_min: s.interval_min, daily_at: s.daily_at, enabled });
      await invalidate();
    } catch (e) {
      setErr(errorMessage(e));
    }
  };
  return (
    <Stack spacing={2}>
      <Stack direction={{ xs: 'column', sm: 'row' }} alignItems={{ sm: 'center' }} spacing={2}>
        <Typography variant="body2" color="text.secondary" sx={{ flex: 1 }}>
          Run an analysis or report automatically — every N minutes or daily — and be notified when it finishes. Scheduled agents never execute actions.
        </Typography>
        <Tooltip title={canManage ? '' : 'Requires ai:agents:manage'}>
          <span>
            <Button variant="contained" startIcon={<AddIcon />} disabled={!canManage || !cat.data} onClick={() => cat.data && setDlg({ id: null, draft: blank(cat.data) })}>
              New schedule
            </Button>
          </span>
        </Tooltip>
      </Stack>
      {err && <Alert severity="error">{err}</Alert>}
      {items.length === 0 && !q.isLoading ? (
        <EmptyState title="No schedules" description="For example: an executive summary every morning at 07:30." />
      ) : (
        <Paper variant="outlined" sx={{ overflowX: 'auto' }}>
          <Table size="small">
            <TableHead>
              <TableRow>
                <TableCell>Name</TableCell>
                <TableCell>Runs</TableCell>
                <TableCell>When</TableCell>
                <TableCell>Next run</TableCell>
                <TableCell>Last run</TableCell>
                <TableCell>On</TableCell>
                <TableCell align="right">Actions</TableCell>
              </TableRow>
            </TableHead>
            <TableBody>
              {items.map((s) => (
                <TableRow key={s.id} hover>
                  <TableCell>{s.name}</TableCell>
                  <TableCell>{s.agent_key ? `agent ${s.agent_key}` : (s.workflow ?? 'objective')}</TableCell>
                  <TableCell>{scheduleText(s)}</TableCell>
                  <TableCell>{s.next_run_at ? new Date(s.next_run_at).toLocaleString() : '—'}</TableCell>
                  <TableCell>
                    {s.last_run_at ? new Date(s.last_run_at).toLocaleString() : '—'}
                    {s.last_run_id && (
                      <Button size="small" onClick={() => onOpenRun(s.last_run_id!)}>
                        open
                      </Button>
                    )}
                  </TableCell>
                  <TableCell>
                    <Switch size="small" checked={s.enabled} disabled={!canManage} onChange={(_, v) => toggle(s, v)} inputProps={{ 'aria-label': `Enable ${s.name}` }} />
                  </TableCell>
                  <TableCell align="right">
                    <Box sx={{ whiteSpace: 'nowrap' }}>
                      <Tooltip title="Run now">
                        <span>
                          <IconButton size="small" onClick={() => runNow(s)} disabled={!(perms.includes('ai:agents:run') || perms.includes('*'))} aria-label={`Run ${s.name} now`}>
                            <PlayArrowIcon fontSize="small" />
                          </IconButton>
                        </span>
                      </Tooltip>
                      <Tooltip title="Edit">
                        <span>
                          <IconButton size="small" disabled={!canManage} onClick={() => setDlg({ id: s.id, draft: fromSchedule(s) })} aria-label={`Edit ${s.name}`}>
                            <EditIcon fontSize="small" />
                          </IconButton>
                        </span>
                      </Tooltip>
                      <Tooltip title="Delete">
                        <span>
                          <IconButton size="small" disabled={!canManage} onClick={() => setDel(s)} aria-label={`Delete ${s.name}`}>
                            <DeleteIcon fontSize="small" />
                          </IconButton>
                        </span>
                      </Tooltip>
                    </Box>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </Paper>
      )}
      {dlg && cat.data && <ScheduleDialog cat={cat.data} id={dlg.id} initial={dlg.draft} onClose={() => setDlg(null)} onSaved={() => void invalidate()} />}
      <ConfirmDialog
        open={Boolean(del)}
        danger
        title={`Delete schedule “${del?.name ?? ''}”?`}
        confirmLabel="Delete"
        onClose={() => setDel(null)}
        onConfirm={async () => {
          if (!del) return;
          await api.del(`/agents/schedules/${del.id}`);
          await invalidate();
        }}
      />
    </Stack>
  );
}
