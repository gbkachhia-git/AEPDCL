import { Alert as MuiAlert, Box, Button, Chip, Dialog, DialogActions, DialogContent, DialogTitle, FormControlLabel, IconButton, MenuItem, Paper, Stack, Switch, Table, TableBody, TableCell, TableContainer, TableHead, TableRow, TextField, Tooltip, Typography } from '@mui/material';
import EditIcon from '@mui/icons-material/Edit';
import AddIcon from '@mui/icons-material/Add';
import DeleteOutlineIcon from '@mui/icons-material/DeleteOutline';
import PlayArrowIcon from '@mui/icons-material/PlayArrow';
import { useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { ErrorState, LoadingState } from '@/components/States';
import { useApi, useApiQuery } from '@/hooks/useApi';
import { errorMessage } from '@/lib/http';
import { hasAnyPermission } from '@/lib/permissions';
import { SEVERITIES, SeverityChip, Severity, ago, fmtNum, invalidateAlerts, usePerms } from './common';

interface Level { severity: Severity; op: string; value?: number | null; setting?: string | null }
interface ResolvedLevel { severity: Severity; op: string; value: number; setting?: string }
interface Rule {
  id: number; code: string; name: string; category: string; category_label: string; kind: string; description: string | null; enabled: boolean; applies_to: string[];
  metric: string | null; unit: string | null; levels: Level[]; resolved_levels: ResolvedLevel[]; guards: Record<string, number>; for_samples: number; for_seconds: number;
  clear_samples: number; clear_margin: number; params: Record<string, any>; is_builtin: boolean; updated_by: string | null; updated_at: string | null;
}
interface EngineStatus {
  engine: { batches: number; rows: number; raised: number; cleared: number; errors: number; skipped_quality: number; skipped_old: number; last_batch_ms: number | null; last_batch_at: string | null; rules_loaded: number; tracked_assets: number; active_alerts_tracked: number; enabled: boolean };
  workers: { enabled: boolean; running: boolean; queue_depth: number; dropped_batches: number; enqueued_batches: number; jobs: Record<string, { last_run?: string; last_ms?: number; runs: number; errors: number; last_error?: string | null; last_result?: Record<string, any> }> };
  analytics_enabled: boolean;
}

const OPS: Record<string, string> = { gt: '>', ge: '≥', lt: '<', le: '≤', abs_lt: '|x| <' };
const ASSET_TYPES = ['substation', 'feeder', 'power_transformer', 'distribution_transformer', 'smart_meter', 'solar_pv', 'bess', 'wind', 'other_der', 'capacitor_bank', 'busbar'];
const METRICS = ['v_pu', 'loading_pct', 'p_kw', 'q_kvar', 'pf', 'temp_c', 'winding_temp_c', 'freq_hz', 'i_avg_a', 'i_unbalance_pct', 'thd_v_pct', 'thd_i_pct', 'soc_pct', 'availability_pct'];

interface Draft {
  enabled: boolean; applies_to: string[]; levels: { severity: Severity; op: string; value: string; setting?: string | null; resolved?: number }[];
  for_samples: string; for_seconds: string; clear_samples: string; clear_margin: string; paramsText: string;
}

const toDraft = (r: Rule): Draft => ({
  enabled: r.enabled, applies_to: r.applies_to,
  levels: r.levels.map((l) => {
    const res = r.resolved_levels.find((x) => x.severity === l.severity && x.op === l.op);
    return { severity: l.severity, op: l.op, value: String(l.value ?? res?.value ?? ''), setting: l.value == null ? l.setting : null, resolved: res?.value };
  }),
  for_samples: String(r.for_samples), for_seconds: String(r.for_seconds), clear_samples: String(r.clear_samples), clear_margin: String(r.clear_margin),
  paramsText: Object.keys(r.params ?? {}).length ? JSON.stringify(r.params, null, 2) : '',
});

export function RulesTab() {
  const api = useApi();
  const qc = useQueryClient();
  const perms = usePerms();
  const canConfigure = hasAnyPermission(perms, 'alerts:configure');
  const rules = useApiQuery<{ items: Rule[] }>('/alerts/rules');
  const status = useApiQuery<EngineStatus>('/alerts/engine/status', undefined, { refetchInterval: 10_000 });
  const [edit, setEdit] = useState<Rule | null>(null);
  const [creating, setCreating] = useState(false);
  const [msg, setMsg] = useState<{ kind: 'success' | 'error'; text: string } | null>(null);
  const [busy, setBusy] = useState(false);

  const toggle = async (r: Rule) => {
    try {
      await api.put(`/alerts/rules/${r.id}`, { enabled: !r.enabled });
      invalidateAlerts(qc);
    } catch (e) {
      setMsg({ kind: 'error', text: errorMessage(e) });
    }
  };
  const runNow = async () => {
    setBusy(true);
    setMsg(null);
    try {
      const r = await api.post<{ ran: Record<string, any> }>('/alerts/engine/run');
      setMsg({ kind: 'success', text: Object.entries(r.ran).map(([k, v]) => `${k}: ${v.error ? `error ${v.error}` : `${v.evaluated ?? v.monitored ?? 0} evaluated, ${v.flagged ?? v.raised ?? 0} flagged, ${v.cleared ?? 0} cleared`}`).join(' · ') });
      invalidateAlerts(qc);
    } catch (e) {
      setMsg({ kind: 'error', text: errorMessage(e) });
    } finally {
      setBusy(false);
    }
  };

  if (rules.isLoading) return <LoadingState message="Loading rules…" />;
  if (rules.isError) return <ErrorState error={rules.error} onRetry={() => rules.refetch()} />;
  const st = status.data;
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
      <Paper variant="outlined" sx={{ p: 2 }}>
        <Stack direction="row" sx={{ alignItems: 'center', flexWrap: 'wrap', rowGap: 1, gap: 2 }}>
          <Typography variant="subtitle1" sx={{ fontWeight: 600 }}>Rule engine</Typography>
          <Chip size="small" color={st?.engine.enabled ? 'success' : 'default'} label={st?.engine.enabled ? 'live evaluation on' : 'evaluation off'} />
          <Chip size="small" color={st?.workers.running ? 'success' : 'warning'} label={st?.workers.running ? 'workers running' : 'workers stopped'} />
          <Typography variant="body2" color="text.secondary">{st ? `${st.engine.rules_loaded} rules · ${st.engine.batches} batches · ${st.engine.rows} samples · ${st.engine.raised} raised · ${st.engine.cleared} cleared · last batch ${st.engine.last_batch_ms ?? '—'} ms · queue ${st.workers.queue_depth}` : ''}</Typography>
          <Box sx={{ flex: 1 }} />
          {canConfigure && <Button size="small" variant="outlined" startIcon={<PlayArrowIcon />} disabled={busy} onClick={runNow}>Run analytics now</Button>}
          {canConfigure && <Button size="small" variant="contained" startIcon={<AddIcon />} onClick={() => setCreating(true)}>New rule</Button>}
        </Stack>
        {st && Object.keys(st.workers.jobs).length > 0 && (
          <Box sx={{ mt: 1.5, display: 'flex', gap: 1, flexWrap: 'wrap' }}>
            {Object.entries(st.workers.jobs).map(([k, j]) => (
              <Tooltip key={k} title={j.last_error ? `Last error: ${j.last_error}` : j.last_result ? JSON.stringify(j.last_result) : 'no result yet'}>
                <Chip size="small" variant="outlined" color={j.errors ? 'error' : 'default'} label={`${k.replace('analytics:', '')} · ${j.last_run ? ago(j.last_run) : 'pending'}${j.last_ms != null ? ` · ${j.last_ms} ms` : ''}`} />
              </Tooltip>
            ))}
          </Box>
        )}
        {msg && <MuiAlert severity={msg.kind} sx={{ mt: 1.5 }} onClose={() => setMsg(null)}>{msg.text}</MuiAlert>}
        {!canConfigure && <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mt: 1 }}>Read-only: editing rules requires the “alerts:configure” permission.</Typography>}
      </Paper>

      <TableContainer component={Paper} variant="outlined">
        <Table size="small" aria-label="Alert rules">
          <TableHead>
            <TableRow>
              <TableCell>On</TableCell><TableCell>Rule</TableCell><TableCell>Applies to</TableCell><TableCell>Thresholds (live values)</TableCell><TableCell>Persistence</TableCell><TableCell>Clearing</TableCell><TableCell />
            </TableRow>
          </TableHead>
          <TableBody>
            {rules.data!.items.map((r) => (
              <TableRow key={r.id} hover sx={{ opacity: r.enabled ? 1 : 0.55 }}>
                <TableCell><Switch size="small" checked={r.enabled} disabled={!canConfigure} onChange={() => void toggle(r)} inputProps={{ 'aria-label': `${r.enabled ? 'Disable' : 'Enable'} ${r.name}` }} /></TableCell>
                <TableCell sx={{ minWidth: 200 }}>
                  <Typography variant="body2" sx={{ fontWeight: 600 }}>{r.name}</Typography>
                  <Typography variant="caption" color="text.secondary">{r.code} · {r.category_label} · {r.kind}{!r.is_builtin ? ' · custom' : ''}</Typography>
                </TableCell>
                <TableCell sx={{ maxWidth: 220 }}>{r.applies_to.map((t) => <Chip key={t} size="small" label={t.replace(/_/g, ' ')} sx={{ mr: 0.5, mb: 0.5 }} />)}</TableCell>
                <TableCell sx={{ minWidth: 220 }}>
                  {r.resolved_levels.length ? r.resolved_levels.map((l, i) => (
                    <Box key={i} sx={{ display: 'flex', alignItems: 'center', gap: 0.75, mb: 0.25 }}>
                      <SeverityChip severity={l.severity} />
                      <Typography variant="caption">{r.metric} {OPS[l.op]} {fmtNum(l.value)} {r.unit}{l.setting ? <Tooltip title={`Follows setting ${l.setting}`}><span> 🔗</span></Tooltip> : ''}</Typography>
                    </Box>
                  )) : <Typography variant="caption" color="text.secondary">{r.kind === 'analytics' ? `every ${r.params?.interval_s ?? '—'} s` : r.kind === 'stale' ? 'from telemetry.stale_after_s' : '—'}</Typography>}
                </TableCell>
                <TableCell><Typography variant="caption">{r.kind === 'threshold' || r.kind === 'supply' ? `${r.for_samples} sample${r.for_samples > 1 ? 's' : ''}${r.for_seconds ? ` & ${r.for_seconds} s` : ''}` : '—'}</Typography></TableCell>
                <TableCell><Typography variant="caption">{r.kind === 'threshold' || r.kind === 'supply' ? `${r.clear_samples} samples, margin ${fmtNum(r.clear_margin)}` : '—'}</Typography></TableCell>
                <TableCell><Tooltip title={canConfigure ? 'Edit rule' : 'View rule'}><IconButton size="small" onClick={() => setEdit(r)} aria-label={`Edit ${r.name}`}><EditIcon fontSize="small" /></IconButton></Tooltip></TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </TableContainer>
      {edit && <RuleDialog rule={edit} canEdit={canConfigure} onClose={() => setEdit(null)} />}
      {creating && <CreateDialog onClose={() => setCreating(false)} />}
    </Box>
  );
}

function RuleDialog({ rule, canEdit, onClose }: { rule: Rule; canEdit: boolean; onClose: () => void }) {
  const api = useApi();
  const qc = useQueryClient();
  const [d, setD] = useState<Draft>(() => toDraft(rule));
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const patch = (p: Partial<Draft>) => setD((x) => ({ ...x, ...p }));
  const setLevel = (i: number, p: Partial<Draft['levels'][number]>) => patch({ levels: d.levels.map((l, j) => (j === i ? { ...l, ...p } : l)) });

  const save = async () => {
    setBusy(true);
    setErr(null);
    try {
      let params: Record<string, any> | undefined;
      if (d.paramsText.trim()) {
        try { params = JSON.parse(d.paramsText); } catch { throw new Error('Parameters must be valid JSON'); }
      }
      const body: Record<string, unknown> = {
        enabled: d.enabled, applies_to: d.applies_to, for_samples: Number(d.for_samples), for_seconds: Number(d.for_seconds), clear_samples: Number(d.clear_samples), clear_margin: Number(d.clear_margin),
        ...(params ? { params } : {}),
      };
      if (d.levels.length) {
        body.levels = d.levels.map((l) => {
          const v = Number(l.value);
          if (Number.isNaN(v)) throw new Error('Every threshold needs a number');
          return l.setting && l.resolved !== undefined && v === l.resolved ? { severity: l.severity, op: l.op, setting: l.setting } : { severity: l.severity, op: l.op, value: v };
        });
      }
      await api.put(`/alerts/rules/${rule.id}`, body);
      invalidateAlerts(qc);
      onClose();
    } catch (e) {
      setErr(errorMessage(e));
    } finally {
      setBusy(false);
    }
  };
  const reset = async () => {
    setBusy(true);
    try {
      await api.post(`/alerts/rules/${rule.id}/reset`);
      invalidateAlerts(qc);
      onClose();
    } catch (e) {
      setErr(errorMessage(e));
      setBusy(false);
    }
  };
  const remove = async () => {
    setBusy(true);
    try {
      await api.del(`/alerts/rules/${rule.id}`);
      invalidateAlerts(qc);
      onClose();
    } catch (e) {
      setErr(errorMessage(e));
      setBusy(false);
    }
  };

  return (
    <Dialog open onClose={busy ? undefined : onClose} fullWidth maxWidth="md">
      <DialogTitle>{rule.name} <Typography component="span" variant="caption" color="text.secondary">({rule.code})</Typography></DialogTitle>
      <DialogContent>
        <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2, pt: 1 }}>
          {rule.description && <Typography variant="body2" color="text.secondary">{rule.description}</Typography>}
          <FormControlLabel control={<Switch checked={d.enabled} disabled={!canEdit} onChange={(e) => patch({ enabled: e.target.checked })} />} label="Rule enabled" />
          <TextField select SelectProps={{ multiple: true }} size="small" label="Applies to asset types" value={d.applies_to} disabled={!canEdit} onChange={(e) => patch({ applies_to: e.target.value as unknown as string[] })}>
            {ASSET_TYPES.map((t) => <MenuItem key={t} value={t}>{t.replace(/_/g, ' ')}</MenuItem>)}
          </TextField>
          {d.levels.length > 0 && (
            <Box>
              <Typography variant="subtitle2" gutterBottom>Thresholds {rule.metric ? `on ${rule.metric}` : ''} {rule.unit ? `(${rule.unit})` : ''}</Typography>
              {d.levels.map((l, i) => (
                <Stack key={i} direction="row" spacing={1} sx={{ mb: 1, alignItems: 'center' }}>
                  <TextField select size="small" label="Severity" value={l.severity} disabled={!canEdit} onChange={(e) => setLevel(i, { severity: e.target.value as Severity })} sx={{ width: 130 }}>
                    {SEVERITIES.map((s) => <MenuItem key={s} value={s}>{s}</MenuItem>)}
                  </TextField>
                  <TextField select size="small" label="When" value={l.op} disabled={!canEdit} onChange={(e) => setLevel(i, { op: e.target.value })} sx={{ width: 110 }}>
                    {Object.entries(OPS).map(([k, v]) => <MenuItem key={k} value={k}>{v}</MenuItem>)}
                  </TextField>
                  <TextField size="small" type="number" label="Value" value={l.value} disabled={!canEdit} onChange={(e) => setLevel(i, { value: e.target.value })} sx={{ width: 140 }}
                    helperText={l.setting ? `linked: ${l.setting}` : undefined} slotProps={{ htmlInput: { step: 'any' } }} />
                  {canEdit && d.levels.length > 1 && <IconButton size="small" aria-label="Remove threshold" onClick={() => patch({ levels: d.levels.filter((_, j) => j !== i) })}><DeleteOutlineIcon fontSize="small" /></IconButton>}
                </Stack>
              ))}
              {canEdit && <Button size="small" startIcon={<AddIcon />} onClick={() => patch({ levels: [...d.levels, { severity: 'medium', op: d.levels[0]?.op ?? 'gt', value: '' }] })}>Add threshold</Button>}
              <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mt: 0.5 }}>Linked values follow the platform setting (Admin → Configuration); typing a different number overrides it for this rule.</Typography>
            </Box>
          )}
          {(rule.kind === 'threshold' || rule.kind === 'supply') && (
            <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr 1fr', sm: 'repeat(4, 1fr)' }, gap: 1.5 }}>
              <TextField size="small" type="number" label="Raise after (samples)" value={d.for_samples} disabled={!canEdit} onChange={(e) => patch({ for_samples: e.target.value })} />
              <TextField size="small" type="number" label="…and for (seconds)" value={d.for_seconds} disabled={!canEdit} onChange={(e) => patch({ for_seconds: e.target.value })} />
              <TextField size="small" type="number" label="Clear after (samples)" value={d.clear_samples} disabled={!canEdit} onChange={(e) => patch({ clear_samples: e.target.value })} />
              <TextField size="small" type="number" label="Clear margin (hysteresis)" value={d.clear_margin} disabled={!canEdit} onChange={(e) => patch({ clear_margin: e.target.value })} />
            </Box>
          )}
          <TextField size="small" multiline minRows={d.paramsText ? 4 : 2} label="Parameters (JSON)" value={d.paramsText} disabled={!canEdit} onChange={(e) => patch({ paramsText: e.target.value })}
            helperText={rule.kind === 'analytics' ? 'e.g. interval_s, horizon_h, window_days, max_assets …' : undefined} slotProps={{ htmlInput: { style: { fontFamily: 'monospace', fontSize: 12 } } }} />
          {err && <MuiAlert severity="error">{err}</MuiAlert>}
        </Box>
      </DialogContent>
      <DialogActions>
        {canEdit && rule.is_builtin && <Button color="warning" onClick={reset} disabled={busy}>Reset to defaults</Button>}
        {canEdit && !rule.is_builtin && <Button color="error" onClick={remove} disabled={busy}>Delete rule</Button>}
        <Box sx={{ flex: 1 }} />
        <Button onClick={onClose} disabled={busy}>{canEdit ? 'Cancel' : 'Close'}</Button>
        {canEdit && <Button variant="contained" onClick={save} disabled={busy}>Save</Button>}
      </DialogActions>
    </Dialog>
  );
}

function CreateDialog({ onClose }: { onClose: () => void }) {
  const api = useApi();
  const qc = useQueryClient();
  const cats = useApiQuery<{ categories: { code: string; label: string }[] }>('/alerts/categories', undefined, { staleTime: 600_000 });
  const [f, setF] = useState({ code: '', name: '', category: 'overloading', metric: 'loading_pct', unit: '', applies: ['feeder'] as string[], severity: 'medium' as Severity, op: 'gt', value: '', samples: '2' });
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const set = (p: Partial<typeof f>) => setF((x) => ({ ...x, ...p }));
  const save = async () => {
    setBusy(true);
    setErr(null);
    try {
      await api.post('/alerts/rules', {
        code: f.code, name: f.name, category: f.category, metric: f.metric, unit: f.unit || null, applies_to: f.applies, for_samples: Number(f.samples),
        levels: [{ severity: f.severity, op: f.op, value: Number(f.value) }],
      });
      invalidateAlerts(qc);
      onClose();
    } catch (e) {
      setErr(errorMessage(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Dialog open onClose={busy ? undefined : onClose} fullWidth maxWidth="sm">
      <DialogTitle>New threshold rule</DialogTitle>
      <DialogContent>
        <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2, pt: 1 }}>
          <Stack direction="row" spacing={1.5}>
            <TextField size="small" label="Code" value={f.code} onChange={(e) => set({ code: e.target.value.toUpperCase().replace(/[^A-Z0-9_]/g, '') })} helperText="A–Z, 0–9, _ (3–40)" sx={{ width: 200 }} />
            <TextField size="small" label="Name" value={f.name} onChange={(e) => set({ name: e.target.value })} fullWidth />
          </Stack>
          <Stack direction="row" spacing={1.5}>
            <TextField select size="small" label="Alert category" value={f.category} onChange={(e) => set({ category: e.target.value })} fullWidth>
              {(cats.data?.categories ?? []).map((c) => <MenuItem key={c.code} value={c.code}>{c.label}</MenuItem>)}
            </TextField>
            <TextField select size="small" label="Metric" value={f.metric} onChange={(e) => set({ metric: e.target.value })} fullWidth>
              {METRICS.map((m) => <MenuItem key={m} value={m}>{m}</MenuItem>)}
            </TextField>
            <TextField size="small" label="Unit" value={f.unit} onChange={(e) => set({ unit: e.target.value })} sx={{ width: 90 }} />
          </Stack>
          <TextField select SelectProps={{ multiple: true }} size="small" label="Applies to" value={f.applies} onChange={(e) => set({ applies: e.target.value as unknown as string[] })}>
            {ASSET_TYPES.map((t) => <MenuItem key={t} value={t}>{t.replace(/_/g, ' ')}</MenuItem>)}
          </TextField>
          <Stack direction="row" spacing={1.5}>
            <TextField select size="small" label="Severity" value={f.severity} onChange={(e) => set({ severity: e.target.value as Severity })} sx={{ width: 140 }}>
              {SEVERITIES.map((s) => <MenuItem key={s} value={s}>{s}</MenuItem>)}
            </TextField>
            <TextField select size="small" label="When" value={f.op} onChange={(e) => set({ op: e.target.value })} sx={{ width: 110 }}>
              {Object.entries(OPS).map(([k, v]) => <MenuItem key={k} value={k}>{v}</MenuItem>)}
            </TextField>
            <TextField size="small" type="number" label="Value" value={f.value} onChange={(e) => set({ value: e.target.value })} sx={{ width: 140 }} slotProps={{ htmlInput: { step: 'any' } }} />
            <TextField size="small" type="number" label="Raise after (samples)" value={f.samples} onChange={(e) => set({ samples: e.target.value })} sx={{ width: 190 }} />
          </Stack>
          {err && <MuiAlert severity="error">{err}</MuiAlert>}
        </Box>
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose} disabled={busy}>Cancel</Button>
        <Button variant="contained" onClick={save} disabled={busy || f.code.length < 3 || f.name.length < 3 || f.value === '' || !f.applies.length}>Create rule</Button>
      </DialogActions>
    </Dialog>
  );
}
