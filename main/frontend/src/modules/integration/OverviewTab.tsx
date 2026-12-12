import {
  Alert, Box, Button, Card, CardContent, Chip, CircularProgress, Dialog, DialogActions, DialogContent, DialogTitle, FormControlLabel, LinearProgress,
  MenuItem, Stack, Switch, Table, TableBody, TableCell, TableContainer, TableHead, TableRow, TextField, Tooltip, Typography,
} from '@mui/material';
import SyncIcon from '@mui/icons-material/Sync';
import NetworkCheckIcon from '@mui/icons-material/NetworkCheck';
import EditIcon from '@mui/icons-material/Edit';
import HistoryIcon from '@mui/icons-material/History';
import HubIcon from '@mui/icons-material/Hub';
import SpeedIcon from '@mui/icons-material/Speed';
import StorageIcon from '@mui/icons-material/Storage';
import ErrorOutlineIcon from '@mui/icons-material/ErrorOutline';
import HourglassBottomIcon from '@mui/icons-material/HourglassBottom';
import CallMadeIcon from '@mui/icons-material/CallMade';
import TimerIcon from '@mui/icons-material/Timer';
import { useQueryClient } from '@tanstack/react-query';
import { useMemo, useState } from 'react';
import { StatCard, StatusChip, ErrorState, LoadingState } from '@/components';
import { EChart } from '@/components/EChart';
import { useApi, useApiQuery } from '@/hooks/useApi';
import { useLive } from '@/hooks/useLive';
import { errorMessage } from '@/lib/http';
import { useAuth } from '@/stores/auth';
import { fmtAgo, fmtNum, fmtTime, SectionTitle, useToast } from './common';
import { connectorLabel, connectorLevel, SYSTEM_LABEL, type Connector, type Overview, type Run, type Sample } from './types';

const PROTO: Record<string, string> = { rest: 'REST', mqtt: 'MQTT', ws: 'WebSocket', csv: 'CSV' };

function IngestionChart({ samples }: { samples: Sample[] }) {
  const pts = (k: keyof Sample) => samples.map((s) => [s.ts, s[k] as number]);
  return (
    <EChart
      height={260}
      ariaLabel="Live ingestion rate"
      option={{
        tooltip: { trigger: 'axis' },
        legend: { top: 0, data: ['Received (msg/s)', 'Stored rows / 10 s', 'Failed / 10 s'] },
        grid: { left: 48, right: 56, top: 36, bottom: 28 },
        xAxis: { type: 'time' },
        yAxis: [{ type: 'value', name: 'msg/s', min: 0 }, { type: 'value', name: 'rows', min: 0 }],
        series: [
          { name: 'Received (msg/s)', type: 'line', showSymbol: false, smooth: true, data: pts('rate_per_s'), areaStyle: { opacity: 0.12 } },
          { name: 'Stored rows / 10 s', type: 'bar', yAxisIndex: 1, data: pts('stored_rows'), barMaxWidth: 10, itemStyle: { opacity: 0.55 } },
          { name: 'Failed / 10 s', type: 'line', yAxisIndex: 1, showSymbol: false, data: pts('failed'), lineStyle: { color: '#d64545' }, itemStyle: { color: '#d64545' } },
        ],
      }}
    />
  );
}

function ConnectorDialog({ c, onClose, onSaved }: { c: Connector; onClose: () => void; onSaved: () => void }) {
  const api = useApi();
  const toast = useToast();
  const cfg = (c.config ?? {}) as Record<string, unknown>;
  const [name, setName] = useState(c.name);
  const [description, setDescription] = useState(c.description ?? '');
  const [enabled, setEnabled] = useState(c.enabled);
  const [vals, setVals] = useState<Record<string, string>>(() => Object.fromEntries(Object.entries(cfg).filter(([k]) => k !== 'adapter' && k !== 'api_key' && k !== 'password').map(([k, v]) => [k, String(v ?? '')])));
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const isRest = c.protocol === 'rest';
  const fields: [string, string, string][] = [
    ...(isRest ? [['base_url', 'Base URL', 'text'], ['poll_interval_s', 'Polling interval (s)', 'number'], ['sync_interval_s', 'Master-data sync interval (s)', 'number'], ['inbox_path', 'Outbound inbox path', 'text']] : []),
    ...(isRest && cfg.adapter === 'sim_scada' ? [['events_poll_interval_s', 'Event/alarm poll interval (s)', 'number']] : []),
    ...(c.protocol === 'mqtt' ? [['host', 'Broker host', 'text'], ['port', 'Broker port', 'number'], ['topic_prefix', 'Topic prefix', 'text']] : []),
    ...(c.protocol === 'ws' ? [['ws_url', 'WebSocket URL', 'text']] : []),
  ] as [string, string, string][];
  const save = async () => {
    setBusy(true);
    setErr(null);
    try {
      const config: Record<string, unknown> = {};
      for (const [k, , type] of fields) {
        const raw = vals[k];
        if (raw === undefined || raw === '') continue;
        config[k] = type === 'number' ? Number(raw) : raw;
      }
      if (cfg.mode !== undefined && vals.mode) config.mode = vals.mode;
      await api.put(`/integration/connectors/${c.key}`, { name, description, enabled, config });
      toast(`Connector "${name}" saved`);
      onSaved();
      onClose();
    } catch (e) {
      setErr(errorMessage(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Dialog open onClose={onClose} maxWidth="sm" fullWidth>
      <DialogTitle>Configure connector · {c.key}</DialogTitle>
      <DialogContent>
        <Stack spacing={2} sx={{ mt: 1 }}>
          {err ? <Alert severity="error">{err}</Alert> : null}
          <TextField label="Name" value={name} onChange={(e) => setName(e.target.value)} size="small" fullWidth />
          <TextField label="Description" value={description} onChange={(e) => setDescription(e.target.value)} size="small" fullWidth multiline minRows={2} />
          <FormControlLabel control={<Switch checked={enabled} onChange={(e) => setEnabled(e.target.checked)} />} label={enabled ? 'Enabled' : 'Disabled'} />
          {fields.map(([k, label, type]) => (
            <TextField key={k} label={label} type={type} size="small" fullWidth value={vals[k] ?? ''} onChange={(e) => setVals((v) => ({ ...v, [k]: e.target.value }))} />
          ))}
          {cfg.mode !== undefined ? (
            <TextField select label="REST telemetry polling mode" size="small" value={vals.mode ?? String(cfg.mode)} onChange={(e) => setVals((v) => ({ ...v, mode: e.target.value }))}
              helperText="fallback = poll only while MQTT is unhealthy · always = poll continuously (duplicates are removed by the pipeline)">
              <MenuItem value="fallback">fallback</MenuItem>
              <MenuItem value="always">always</MenuItem>
            </TextField>
          ) : null}
          <Typography variant="caption" color="text.secondary">The API key is a secret stored in Administration → Configuration (integration.sim.api_key) and is never shown here.</Typography>
        </Stack>
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="contained" onClick={save} disabled={busy || !name.trim()}>{busy ? 'Saving…' : 'Save'}</Button>
      </DialogActions>
    </Dialog>
  );
}

function BackfillDialog({ onClose, onStarted }: { onClose: () => void; onStarted: () => void }) {
  const api = useApi();
  const toast = useToast();
  const [days, setDays] = useState('14');
  const [meter, setMeter] = useState('72');
  const [err, setErr] = useState<string | null>(null);
  const go = async () => {
    try {
      await api.post('/integration/backfill', { days: Number(days), meter_hours: Number(meter) });
      toast('History backfill started — newest data first');
      onStarted();
      onClose();
    } catch (e) {
      setErr(errorMessage(e));
    }
  };
  return (
    <Dialog open onClose={onClose} maxWidth="xs" fullWidth>
      <DialogTitle>Backfill telemetry history</DialogTitle>
      <DialogContent>
        <Stack spacing={2} sx={{ mt: 1 }}>
          <Typography variant="body2" color="text.secondary">Streams the historian export (15-min HT data, hourly meter data) into the telemetry store, newest day first. Safe to repeat — existing samples are skipped.</Typography>
          {err ? <Alert severity="error">{err}</Alert> : null}
          <TextField label="HT assets: days of history" type="number" size="small" value={days} onChange={(e) => setDays(e.target.value)} />
          <TextField label="Smart meters: hours of history" type="number" size="small" value={meter} onChange={(e) => setMeter(e.target.value)} />
        </Stack>
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="contained" onClick={go}>Start backfill</Button>
      </DialogActions>
    </Dialog>
  );
}

export default function OverviewTab() {
  const api = useApi();
  const qc = useQueryClient();
  const toast = useToast();
  const canManage = useAuth((s) => s.can('integration:manage'));
  const ov = useApiQuery<Overview>('/integration/overview', undefined, { refetchInterval: 5000 });
  const runs = useApiQuery<{ items: Run[] }>('/integration/runs', { page_size: 8 }, { refetchInterval: 10000 });
  const [live, setLive] = useState<Sample[]>([]);
  const [busyKey, setBusyKey] = useState<string | null>(null);
  const [edit, setEdit] = useState<Connector | null>(null);
  const [backfill, setBackfill] = useState(false);

  useLive('integration', (f) => {
    if (f.type === 'ingest_stats' && f.sample) setLive((l) => [...l.slice(-60), f.sample as Sample]);
    if (f.type === 'message_acked' || f.type === 'message_failed') qc.invalidateQueries({ queryKey: ['/integration/overview'] });
  });

  const samples = useMemo(() => {
    const base = ov.data?.ingestion.samples ?? [];
    const lastTs = base.length ? new Date(base[base.length - 1].ts).getTime() : 0;
    return [...base, ...live.filter((s) => new Date(s.ts).getTime() > lastTs)];
  }, [ov.data, live]);

  const refresh = () => {
    qc.invalidateQueries({ queryKey: ['/integration/overview'] });
    qc.invalidateQueries({ queryKey: ['/integration/runs'] });
  };
  const act = async (key: string, label: string, fn: () => Promise<unknown>) => {
    setBusyKey(`${key}:${label}`);
    try {
      const r = (await fn()) as Record<string, unknown> | undefined;
      const ok = r?.ok !== false && r?.status !== 'failed';
      toast(`${label} · ${key}: ${ok ? 'OK' : 'failed'}${r?.detail && typeof r.detail === 'string' ? ` — ${r.detail}` : ''}${r?.error ? ` — ${r.error}` : ''}`, ok ? 'success' : 'error');
    } catch (e) {
      toast(`${label} · ${key}: ${errorMessage(e)}`, 'error');
    } finally {
      setBusyKey(null);
      refresh();
    }
  };

  if (ov.isLoading) return <LoadingState />;
  if (ov.isError || !ov.data) return <ErrorState error={ov.error} onRetry={() => ov.refetch()} />;
  const o = ov.data;
  const conns = o.connectors.items;
  const connected = o.connectors.by_status.connected ?? 0;
  const down = (o.connectors.by_status.error ?? 0) + (o.connectors.by_status.degraded ?? 0);
  const ing = o.ingestion;
  const bf = o.backfill;

  return (
    <Stack spacing={2}>
      <Box sx={{ display: 'grid', gap: 1.5, gridTemplateColumns: { xs: 'repeat(2, 1fr)', md: 'repeat(4, 1fr)', xl: 'repeat(7, 1fr)' } }}>
        <StatCard label="Systems connected" value={`${connected} / ${o.connectors.enabled}`} icon={HubIcon} status={down ? 'warning' : connected ? 'normal' : 'nocomms'} caption={down ? `${down} need attention` : 'enabled connectors'} />
        <StatCard label="Ingestion rate" value={fmtNum(ing.rate_per_s, 1)} unit="msg/s" icon={SpeedIcon} caption={ing.last_message_age_s === null ? 'no data yet' : `last message ${fmtNum(ing.last_message_age_s, 1)} s ago`} status={ing.last_message_age_s !== null && ing.last_message_age_s > 60 ? 'warning' : undefined} />
        <StatCard label="Records processed" value={fmtNum(o.records.processed)} icon={StorageIcon} caption={`${fmtNum(ing.stored_rows)} history rows stored`} />
        <StatCard label="Failed records" value={fmtNum(o.records.failed)} icon={ErrorOutlineIcon} status={o.records.failed ? 'high' : 'normal'} caption={`${fmtNum(o.records.dead_letters_open)} open dead letters`} />
        <StatCard label="Pending messages" value={fmtNum(o.records.pending)} icon={HourglassBottomIcon} caption={`queue ${fmtNum(ing.queue_depth)} · outbound retrying ${fmtNum(o.outbound.pending)}`} />
        <StatCard label="API response time" value={o.api_latency_ms.p50 === null ? null : `${fmtNum(o.api_latency_ms.p50, 0)} / ${fmtNum(o.api_latency_ms.p95, 0)}`} unit="ms p50 / p95" icon={TimerIcon} caption={`${o.api_latency_ms.n} calls (5 min)`} />
        <StatCard label="Outbound published" value={`${fmtNum(o.outbound.acked)} / ${fmtNum(o.outbound.total)}`} icon={CallMadeIcon} status={o.outbound.failed ? 'high' : undefined} caption={`${fmtNum(o.outbound.verified)} checksum-verified · ${fmtNum(o.outbound.failed)} failed`} />
      </Box>

      <Card variant="outlined">
        <CardContent>
          <Stack direction="row" justifyContent="space-between" alignItems="center" flexWrap="wrap" gap={1}>
            <SectionTitle hint={`Live over WebSocket · MQTT ${o.mqtt.connected ? `connected (${o.mqtt.host}:${o.mqtt.port})` : 'NOT connected'} · seq ${fmtNum(o.sequence.max_seq)} · gaps ${fmtNum(ing.gaps)} · duplicates dropped ${fmtNum(ing.duplicates)} · late ${fmtNum(ing.late)}`}>Telemetry ingestion</SectionTitle>
            <Stack direction="row" spacing={1}>
              {Object.entries(ing.by_source).map(([src, v]) => <Chip key={src} size="small" label={`${src}: ${fmtNum(v.received ?? 0)}`} />)}
            </Stack>
          </Stack>
          <IngestionChart samples={samples} />
        </CardContent>
      </Card>

      <Card variant="outlined">
        <CardContent>
          <Stack direction="row" justifyContent="space-between" alignItems="flex-start" flexWrap="wrap" gap={1}>
            <SectionTitle hint="Connected IT/OT systems (all REST/MQTT/WebSocket adapters read the simulator's DISCOM-system façades)">Connectors</SectionTitle>
            {canManage ? (
              <Stack direction="row" spacing={1}>
                <Button size="small" variant="outlined" startIcon={busyKey === 'all:sync' ? <CircularProgress size={14} /> : <SyncIcon />} disabled={busyKey !== null}
                  onClick={() => act('all', 'sync', async () => (await api.post<{ result?: unknown }>('/integration/sync/master', { wait: true })) as unknown)}>
                  Re-sync master data
                </Button>
                <Button size="small" variant="outlined" startIcon={<HistoryIcon />} disabled={bf.running} onClick={() => setBackfill(true)}>Backfill history</Button>
              </Stack>
            ) : null}
          </Stack>
          {o.registry && (o.registry.removed_at_source || o.registry.connections_removed_at_source) ? (
            <Alert severity="info" sx={{ mb: 1 }}>
              Reconciliation: {fmtNum(o.registry.removed_at_source)} asset(s) and {fmtNum(o.registry.connections_removed_at_source)} connection(s) are no longer reported by their source system and were
              soft-removed (status <em>out of service</em>, flagged <code>removed_at_source</code>). Nothing is deleted — they are restored automatically if the source reports them again.
            </Alert>
          ) : null}
          {bf.running || bf.error ? (
            <Alert severity={bf.error ? 'error' : 'info'} sx={{ mb: 1 }}>
              {bf.error ? `Backfill failed: ${bf.error}` : `Backfilling history: chunk ${bf.chunks_done}/${bf.chunks_total}${bf.chunks_skipped ? ` (${bf.chunks_skipped} already complete)` : ''} · ${fmtNum(bf.rows)} rows stored`}
              {bf.running ? <LinearProgress variant="determinate" value={bf.chunks_total ? (100 * bf.chunks_done) / bf.chunks_total : 0} sx={{ mt: 1 }} /> : null}
            </Alert>
          ) : null}
          <TableContainer>
            <Table size="small" aria-label="Connectors">
              <TableHead>
                <TableRow>
                  <TableCell>System</TableCell><TableCell>Connector</TableCell><TableCell>Protocol</TableCell><TableCell>Status</TableCell>
                  <TableCell>Last successful sync</TableCell><TableCell align="right">In</TableCell><TableCell align="right">Failed</TableCell>
                  <TableCell align="right">Out</TableCell><TableCell align="right">Latency</TableCell><TableCell align="right">Actions</TableCell>
                </TableRow>
              </TableHead>
              <TableBody>
                {conns.map((c) => {
                  const runKind = c.supports.includes('sync_master') ? 'sync' : c.supports.includes('pull') ? 'pull' : null;
                  return (
                    <TableRow key={c.key} hover>
                      <TableCell>{SYSTEM_LABEL[c.system] ?? c.system}</TableCell>
                      <TableCell>
                        <Typography variant="body2" sx={{ fontWeight: 600 }}>{c.name}</Typography>
                        <Typography variant="caption" color="text.secondary">{c.key} · {c.direction}</Typography>
                      </TableCell>
                      <TableCell>{PROTO[c.protocol] ?? c.protocol}</TableCell>
                      <TableCell>
                        <Tooltip title={c.last_error ? `Last error: ${c.last_error}` : c.status_detail ?? ''} describeChild>
                          <span><StatusChip level={connectorLevel(c.status)} label={connectorLabel[c.status]} /></span>
                        </Tooltip>
                      </TableCell>
                      <TableCell>
                        <Tooltip title={fmtTime(c.last_success_at)} describeChild><span>{fmtAgo(c.last_success_at)}</span></Tooltip>
                      </TableCell>
                      <TableCell align="right">{fmtNum(c.records_in)}</TableCell>
                      <TableCell align="right" sx={{ color: c.records_failed ? 'error.main' : undefined }}>{fmtNum(c.records_failed)}</TableCell>
                      <TableCell align="right">{fmtNum(c.records_out)}</TableCell>
                      <TableCell align="right">{c.avg_latency_ms ? `${fmtNum(c.avg_latency_ms, 0)} ms` : '—'}</TableCell>
                      <TableCell align="right">
                        {canManage ? (
                          <Stack direction="row" spacing={0.5} justifyContent="flex-end">
                            <Button size="small" startIcon={busyKey === `${c.key}:test` ? <CircularProgress size={12} /> : <NetworkCheckIcon />} disabled={busyKey !== null}
                              onClick={() => act(c.key, 'test', () => api.post(`/integration/connectors/${c.key}/test`))}>Test</Button>
                            {runKind ? (
                              <Button size="small" startIcon={busyKey === `${c.key}:${runKind}` ? <CircularProgress size={12} /> : <SyncIcon />} disabled={busyKey !== null || !c.enabled}
                                onClick={() => act(c.key, runKind, () => api.post(`/integration/connectors/${c.key}/sync`, { kind: runKind === 'sync' ? 'sync_master' : 'pull' }))}>
                                {runKind === 'sync' ? 'Sync' : 'Pull'}
                              </Button>
                            ) : null}
                            <Button size="small" startIcon={<EditIcon />} onClick={async () => { try { setEdit(await api.get<Connector>(`/integration/connectors/${c.key}`)); } catch (e) { toast(errorMessage(e), 'error'); } }}>Edit</Button>
                            <Switch size="small" checked={c.enabled} inputProps={{ 'aria-label': `${c.enabled ? 'Disable' : 'Enable'} ${c.name}` }}
                              onChange={() => act(c.key, c.enabled ? 'disable' : 'enable', () => api.post(`/integration/connectors/${c.key}/${c.enabled ? 'disable' : 'enable'}`))} />
                          </Stack>
                        ) : <Typography variant="caption" color="text.secondary">read-only</Typography>}
                      </TableCell>
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>
          </TableContainer>
        </CardContent>
      </Card>

      <Card variant="outlined">
        <CardContent>
          <SectionTitle hint="Most recent synchronisation / pull / backfill / import runs">Recent runs</SectionTitle>
          <TableContainer>
            <Table size="small" aria-label="Recent integration runs">
              <TableHead><TableRow><TableCell>Started</TableCell><TableCell>Connector</TableCell><TableCell>Kind</TableCell><TableCell>Status</TableCell><TableCell align="right">Read</TableCell><TableCell align="right">OK</TableCell><TableCell align="right">Failed</TableCell><TableCell align="right">Duration</TableCell><TableCell>By</TableCell></TableRow></TableHead>
              <TableBody>
                {(runs.data?.items ?? []).map((r) => (
                  <TableRow key={r.id} hover>
                    <TableCell>{fmtTime(r.started_at)}</TableCell><TableCell>{r.connector_key ?? '—'}</TableCell><TableCell>{r.kind}</TableCell>
                    <TableCell><Tooltip title={r.error ?? ''} describeChild><span><StatusChip level={r.status === 'ok' ? 'normal' : r.status === 'running' ? 'warning' : r.status === 'partial' ? 'high' : 'critical'} label={r.status} /></span></Tooltip></TableCell>
                    <TableCell align="right">{fmtNum(r.records_read)}</TableCell><TableCell align="right">{fmtNum(r.records_ok)}</TableCell><TableCell align="right">{fmtNum(r.records_failed)}</TableCell>
                    <TableCell align="right">{r.duration_ms ? `${(r.duration_ms / 1000).toFixed(1)} s` : '—'}</TableCell><TableCell>{r.triggered_by ?? '—'}</TableCell>
                  </TableRow>
                ))}
                {!runs.data?.items.length ? <TableRow><TableCell colSpan={9}><Typography variant="body2" color="text.secondary">No runs yet.</Typography></TableCell></TableRow> : null}
              </TableBody>
            </Table>
          </TableContainer>
        </CardContent>
      </Card>

      {edit ? <ConnectorDialog c={edit} onClose={() => setEdit(null)} onSaved={refresh} /> : null}
      {backfill ? <BackfillDialog onClose={() => setBackfill(false)} onStarted={refresh} /> : null}
    </Stack>
  );
}
