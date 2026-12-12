import { Alert as MuiAlert, Box, Button, Dialog, DialogActions, DialogContent, DialogTitle, InputAdornment, MenuItem, Paper, Stack, Tab, Tabs, TextField, ToggleButton, ToggleButtonGroup, Tooltip, Typography } from '@mui/material';
import type { GridColDef } from '@mui/x-data-grid';
import AddIcon from '@mui/icons-material/Add';
import PowerOffIcon from '@mui/icons-material/PowerOff';
import GroupOffIcon from '@mui/icons-material/PersonOff';
import PlayCircleOutlineIcon from '@mui/icons-material/PlayCircleOutline';
import CheckCircleOutlineIcon from '@mui/icons-material/CheckCircleOutline';
import SearchIcon from '@mui/icons-material/Search';
import { useQueryClient } from '@tanstack/react-query';
import { useEffect, useMemo, useRef, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { AssetLink } from '@/components/AssetLink';
import { DataClassBadge } from '@/components/DataClassBadge';
import { ServerDataGrid } from '@/components/DataGrid';
import { StatCard } from '@/components/StatCard';
import { StatusChip } from '@/components/StatusChip';
import { useApi, useApiQuery } from '@/hooks/useApi';
import { useLive } from '@/hooks/useLive';
import { errorMessage } from '@/lib/http';
import { hasAnyPermission } from '@/lib/permissions';
import { timeRangeParams, useTimeRange } from '@/stores/timeRange';
import { ago, fmtDuration, invalidateOutages, when, usePerms } from '../alerts/common';
import { FaultsTab } from './FaultsTab';
import { OutageDrawer } from './OutageDrawer';
import { OutageTimeline } from './OutageTimeline';
import { ReliabilityTab } from './ReliabilityTab';
import { FAULT_LABEL, type OutageRow, type OutageSummary } from './types';

const stateLevel = (s: string) => (s === 'restored' ? 'normal' : s === 'partially_restored' ? 'high' : 'critical');

export default function OutagesPage() {
  const [params, setParams] = useSearchParams();
  const sel = params.get('outage') && /^\d+$/.test(params.get('outage')!) ? Number(params.get('outage')) : null;
  const [tab, setTab] = useState<'outages' | 'reliability' | 'faults'>('outages');
  const qc = useQueryClient();
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  useLive('events', (f) => {
    const kind = (f.event as { kind?: string } | undefined)?.kind;
    if (!kind || !kind.startsWith('outage') || timer.current) return;
    timer.current = setTimeout(() => { timer.current = null; invalidateOutages(qc); }, 400);
  });
  useEffect(() => () => { if (timer.current) clearTimeout(timer.current); }, []);
  const open = (id: number | null) => {
    const next = new URLSearchParams(params);
    if (id === null) next.delete('outage'); else next.set('outage', String(id));
    setParams(next, { replace: true });
  };
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
      <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, flexWrap: 'wrap' }}>
        <Typography variant="h5" sx={{ flex: 1 }}>Outages &amp; fault analytics</Typography>
        <Tabs value={tab} onChange={(_, v) => setTab(v)} sx={{ minHeight: 40 }}>
          <Tab value="outages" label="Outages" sx={{ minHeight: 40 }} />
          <Tab value="reliability" label="Reliability indices" sx={{ minHeight: 40 }} />
          <Tab value="faults" label="Fault analytics" sx={{ minHeight: 40 }} />
        </Tabs>
      </Box>
      {tab === 'outages' && <OutagesTab onOpen={open} />}
      {tab === 'reliability' && <ReliabilityTab />}
      {tab === 'faults' && <FaultsTab onOpen={(id) => { setTab('outages'); open(id); }} />}
      <OutageDrawer outageId={sel} onClose={() => open(null)} />
    </Box>
  );
}

function OutagesTab({ onOpen }: { onOpen: (id: number) => void }) {
  const tr = useTimeRange();
  const perms = usePerms();
  const canManage = hasAnyPermission(perms, 'outages:manage');
  const [view, setView] = useState<'active' | 'restored' | 'all'>('active');
  const [kind, setKind] = useState('');
  const [q, setQ] = useState('');
  const [createOpen, setCreateOpen] = useState(false);
  const range = timeRangeParams(tr);
  const summary = useApiQuery<OutageSummary>('/outages/summary', undefined, { refetchInterval: 15_000 });
  const params = useMemo(() => ({ ...(view === 'active' ? { state: 'active,partially_restored' } : view === 'restored' ? { state: 'restored', ...range } : range), kind: kind || undefined, q: q || undefined }), [view, kind, q, range.range, (range as any).from, (range as any).to]); // eslint-disable-line react-hooks/exhaustive-deps
  const timeline = useApiQuery<{ items: OutageRow[] }>('/outages', { ...range, sort: '-started_at', page_size: 30 }, { refetchInterval: 30_000 });
  const s = summary.data;

  const columns: GridColDef<OutageRow>[] = [
    { field: 'id', headerName: 'Outage', width: 110, renderCell: (p) => p.row.outage_no },
    { field: 'root_asset_id', headerName: 'Root asset', flex: 1.2, minWidth: 200, renderCell: (p) => <AssetLink asset={p.row.asset} /> },
    { field: 'state', headerName: 'State', width: 150, renderCell: (p) => <StatusChip level={stateLevel(p.row.state)} label={p.row.state.replace('_', ' ')} /> },
    { field: 'fault_type', headerName: 'Type', width: 180, renderCell: (p) => FAULT_LABEL[p.row.fault_type ?? ''] ?? p.row.fault_type ?? p.row.kind },
    { field: 'customers_affected', headerName: 'Consumers', width: 105, align: 'right', headerAlign: 'right' },
    { field: 'duration_min', headerName: 'Duration', width: 110, renderCell: (p) => fmtDuration(p.row.duration_min) },
    { field: 'started_at', headerName: 'Started', width: 120, renderCell: (p) => <Tooltip title={when(p.row.started_at)}><span>{ago(p.row.started_at)}</span></Tooltip> },
    { field: 'crew_status', headerName: 'Crew', width: 110, sortable: false, renderCell: (p) => p.row.crew_status.replace('_', ' ') },
    { field: 'source', headerName: 'Source', width: 110, sortable: false, renderCell: (p) => <DataClassBadge dataClass={p.row.data_class} origin={p.row.source} compact /> },
  ];

  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
      <Box sx={{ display: 'grid', gridTemplateColumns: { xs: 'repeat(2, 1fr)', md: 'repeat(4, 1fr)' }, gap: 1.5 }}>
        <StatCard label="Active outages" value={s?.active_outages} icon={PowerOffIcon} status={s && s.active_outages > 0 ? 'critical' : 'normal'} dataClass="measured" loading={summary.isLoading} onClick={() => setView('active')} />
        <StatCard label="Consumers without supply" value={s?.customers_without_supply} icon={GroupOffIcon} status={s && s.customers_without_supply > 0 ? 'critical' : 'normal'} loading={summary.isLoading} />
        <StatCard label="Started (24 h)" value={s?.started_24h} icon={PlayCircleOutlineIcon} loading={summary.isLoading} />
        <StatCard label="Restored (24 h)" value={s?.restored_24h} icon={CheckCircleOutlineIcon} loading={summary.isLoading} onClick={() => setView('restored')} />
      </Box>

      <Paper variant="outlined" sx={{ p: 2 }}>
        <Typography variant="subtitle2" gutterBottom>Timeline (top-bar time range) — click a bar for details</Typography>
        <OutageTimeline rows={timeline.data?.items ?? []} onSelect={onOpen} />
      </Paper>

      <Stack direction="row" spacing={1.5} sx={{ flexWrap: 'wrap', rowGap: 1.5, alignItems: 'center' }}>
        <ToggleButtonGroup size="small" exclusive value={view} onChange={(_, v) => v && setView(v)} aria-label="Outage view">
          <ToggleButton value="active">Active</ToggleButton>
          <ToggleButton value="restored">Restored</ToggleButton>
          <ToggleButton value="all">All</ToggleButton>
        </ToggleButtonGroup>
        <TextField select size="small" label="Kind" value={kind} onChange={(e) => setKind(e.target.value)} sx={{ minWidth: 140 }}>
          <MenuItem value="">All kinds</MenuItem><MenuItem value="fault">Fault</MenuItem><MenuItem value="planned">Planned</MenuItem><MenuItem value="interruption">Interruption</MenuItem>
        </TextField>
        <TextField size="small" placeholder="Search asset or cause…" value={q} onChange={(e) => setQ(e.target.value)} sx={{ minWidth: 240 }}
          slotProps={{ input: { startAdornment: <InputAdornment position="start"><SearchIcon fontSize="small" /></InputAdornment> } }} inputProps={{ 'aria-label': 'Search outages' }} />
        <Box sx={{ flex: 1 }} />
        {canManage && <Button size="small" variant="contained" startIcon={<AddIcon />} onClick={() => setCreateOpen(true)}>Register outage</Button>}
      </Stack>
      <ServerDataGrid<OutageRow> endpoint="/outages" params={params} columns={columns} defaultSort={{ field: 'started_at', dir: 'desc' }} getRowId={(r) => r.id} onRowClick={(r) => onOpen(r.id)} height={440}
        emptyMessage={view === 'active' ? 'No active outages — all monitored supply points are energised.' : 'No outages match.'} refetchIntervalMs={20_000} />
      {createOpen && <CreateOutageDialog onClose={() => setCreateOpen(false)} onCreated={(id) => { setCreateOpen(false); onOpen(id); }} />}
    </Box>
  );
}

function CreateOutageDialog({ onClose, onCreated }: { onClose: () => void; onCreated: (id: number) => void }) {
  const api = useApi();
  const qc = useQueryClient();
  const [f, setF] = useState({ asset_id: '', kind: 'planned', cause: '' });
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const save = async () => {
    setBusy(true);
    setErr(null);
    try {
      const r = await api.post<{ id: number; created: boolean }>('/outages', { asset_id: f.asset_id.trim(), kind: f.kind, cause: f.cause || undefined });
      invalidateOutages(qc);
      onCreated(r.id);
    } catch (e) {
      setErr(errorMessage(e));
      setBusy(false);
    }
  };
  return (
    <Dialog open onClose={busy ? undefined : onClose} fullWidth maxWidth="sm">
      <DialogTitle>Register an outage</DialogTitle>
      <DialogContent>
        <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2, pt: 1 }}>
          <MuiAlert severity="info" icon={false}>Affected downstream assets and consumers are computed from the network connectivity (open switches respected).</MuiAlert>
          <TextField size="small" label="Asset ID (feeder, transformer, …)" value={f.asset_id} onChange={(e) => setF({ ...f, asset_id: e.target.value })} placeholder="FDR-SS01-01" autoFocus required />
          <TextField select size="small" label="Kind" value={f.kind} onChange={(e) => setF({ ...f, kind: e.target.value })}>
            <MenuItem value="planned">Planned shutdown</MenuItem><MenuItem value="fault">Fault reported</MenuItem><MenuItem value="interruption">Interruption</MenuItem>
          </TextField>
          <TextField size="small" label="Cause / description" value={f.cause} onChange={(e) => setF({ ...f, cause: e.target.value })} multiline minRows={2} />
          {err && <MuiAlert severity="error">{err}</MuiAlert>}
        </Box>
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose} disabled={busy}>Cancel</Button>
        <Button variant="contained" onClick={save} disabled={busy || !f.asset_id.trim()}>Register</Button>
      </DialogActions>
    </Dialog>
  );
}
