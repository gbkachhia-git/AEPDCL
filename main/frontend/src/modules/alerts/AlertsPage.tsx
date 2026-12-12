import { Alert as MuiAlert, Box, Button, Chip, FormControlLabel, IconButton, InputAdornment, Stack, Switch, Tab, Tabs, TextField, ToggleButton, ToggleButtonGroup, Tooltip, Typography } from '@mui/material';
import type { GridColDef } from '@mui/x-data-grid';
import CheckIcon from '@mui/icons-material/Check';
import SearchIcon from '@mui/icons-material/Search';
import NotificationsActiveIcon from '@mui/icons-material/NotificationsActive';
import ReportProblemIcon from '@mui/icons-material/ReportProblem';
import MarkEmailUnreadIcon from '@mui/icons-material/MarkEmailUnread';
import TrendingUpIcon from '@mui/icons-material/TrendingUp';
import HistoryIcon from '@mui/icons-material/History';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useEffect, useMemo, useRef, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { ConfirmDialog } from '@/components/ConfirmDialog';
import { DataClassBadge } from '@/components/DataClassBadge';
import { ServerDataGrid } from '@/components/DataGrid';
import { StatCard } from '@/components/StatCard';
import { StatusChip } from '@/components/StatusChip';
import { useApi, useApiQuery } from '@/hooks/useApi';
import { useLive } from '@/hooks/useLive';
import { errorMessage } from '@/lib/http';
import { hasAnyPermission } from '@/lib/permissions';
import { timeRangeParams, useTimeRange } from '@/stores/timeRange';
import { AlertDetailDrawer } from './AlertDetailDrawer';
import { AlertRow, SEVERITIES, STATES, SelectField, SeverityChip, Summary, ago, fmtNum, invalidateAlerts, when, usePerms } from './common';
import { NotificationsTab } from './NotificationsTab';
import { RulesTab } from './RulesTab';

const stateLevel = (s: string) => (s === 'resolved' || s === 'closed' ? 'normal' : s === 'open' ? 'high' : 'warning');

function useDebounced<T>(value: T, ms = 350): T {
  const [v, setV] = useState(value);
  useEffect(() => {
    const t = setTimeout(() => setV(value), ms);
    return () => clearTimeout(t);
  }, [value, ms]);
  return v;
}

export default function AlertsPage() {
  const [params, setParams] = useSearchParams();
  const selectedParam = params.get('alert');
  const selected = selectedParam && /^\d+$/.test(selectedParam) ? Number(selectedParam) : null;
  const [tab, setTab] = useState<'alerts' | 'rules' | 'notifications'>('alerts');
  const qc = useQueryClient();

  // live refresh (debounced): any alert/notification frame refetches lists, summary and the open drawer
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  useLive('alerts', () => {
    if (timer.current) return;
    timer.current = setTimeout(() => {
      timer.current = null;
      invalidateAlerts(qc);
    }, 500);
  });
  useEffect(() => () => { if (timer.current) clearTimeout(timer.current); }, []);

  const open = (id: number | null) => {
    const next = new URLSearchParams(params);
    if (id === null) next.delete('alert');
    else next.set('alert', String(id));
    setParams(next, { replace: true });
  };

  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
      <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, flexWrap: 'wrap' }}>
        <Typography variant="h5" sx={{ flex: 1 }}>Alerts &amp; events</Typography>
        <Tabs value={tab} onChange={(_, v) => setTab(v)} sx={{ minHeight: 40 }}>
          <Tab value="alerts" label="Alerts" sx={{ minHeight: 40 }} />
          <Tab value="rules" label="Rules & engine" sx={{ minHeight: 40 }} />
          <Tab value="notifications" label="My notifications" sx={{ minHeight: 40 }} />
        </Tabs>
      </Box>
      {tab === 'alerts' && <AlertsTab onOpen={open} />}
      {tab === 'rules' && <RulesTab />}
      {tab === 'notifications' && <NotificationsTab onOpenAlert={(id) => { setTab('alerts'); open(id); }} />}
      <AlertDetailDrawer alertId={selected} onClose={() => open(null)} />
    </Box>
  );
}

function AlertsTab({ onOpen }: { onOpen: (id: number) => void }) {
  const tr = useTimeRange();
  const api = useApi();
  const qc = useQueryClient();
  const perms = usePerms();
  const canAck = hasAnyPermission(perms, 'alerts:ack');
  const [view, setView] = useState<'active' | 'history'>('active');
  const [sev, setSev] = useState<string[]>([]);
  const [category, setCategory] = useState('');
  const [state, setState] = useState('');
  const [unack, setUnack] = useState(false);
  const [text, setText] = useState('');
  const q = useDebounced(text);
  const [confirmBulk, setConfirmBulk] = useState(false);

  const cats = useApiQuery<{ categories: { code: string; label: string }[] }>('/alerts/categories', undefined, { staleTime: 600_000 });
  const filterParams = useMemo(
    () => ({
      ...(view === 'active' ? { active: true } : timeRangeParams(tr)),
      severity: sev.join(',') || undefined,
      category: category || undefined,
      state: state || undefined,
      unacknowledged: unack || undefined,
      q: q || undefined,
    }),
    [view, tr, sev, category, state, unack, q],
  );
  const summary = useApiQuery<Summary>('/alerts/summary', timeRangeParams(tr), { refetchInterval: 20_000 });
  const s = summary.data;

  const ack = useMutation({ mutationFn: (id: number) => api.post(`/alerts/${id}/ack`, {}), onSuccess: () => invalidateAlerts(qc) });
  const bulk = async () => {
    const list = await api.get<{ items: AlertRow[] }>('/alerts', { active: true, unacknowledged: true, page_size: 500 });
    if (!list.items.length) return;
    await api.post('/alerts/bulk-ack', { ids: list.items.map((a) => a.id) });
    invalidateAlerts(qc);
  };

  const columns: GridColDef<AlertRow>[] = [
    { field: 'severity', headerName: 'Severity', width: 112, renderCell: (p) => <SeverityChip severity={p.row.severity} /> },
    {
      field: 'title', headerName: 'Alert', flex: 1.7, minWidth: 260, sortable: false,
      renderCell: (p) => (
        <Box sx={{ minWidth: 0, py: 0.5 }}>
          <Typography variant="body2" noWrap sx={{ fontWeight: 600 }}>{p.row.title}</Typography>
          <Typography variant="caption" color="text.secondary" noWrap component="div">{p.row.asset_id}{p.row.feeder_id && p.row.feeder_id !== p.row.asset_id ? ` · ${p.row.feeder_id}` : ''} · {p.row.alert_no}</Typography>
        </Box>
      ),
    },
    { field: 'category', headerName: 'Category', width: 170, renderCell: (p) => p.row.category_label },
    { field: 'state', headerName: 'State', width: 130, renderCell: (p) => <StatusChip level={stateLevel(p.row.state)} label={p.row.condition_active ? p.row.state : `${p.row.state} · cleared`} /> },
    { field: 'value', headerName: 'Value / limit', width: 130, sortable: false, renderCell: (p) => `${fmtNum(p.row.value, p.row.unit)}${p.row.threshold != null ? ` / ${fmtNum(p.row.threshold)}` : ''}` },
    { field: 'raised_at', headerName: 'Raised', width: 120, renderCell: (p) => <Tooltip title={when(p.row.raised_at)}><span>{ago(p.row.raised_at)}</span></Tooltip> },
    { field: 'assigned_to', headerName: 'Assigned', width: 110, sortable: false, renderCell: (p) => p.row.assigned_to ?? '—' },
    { field: 'data_class', headerName: 'Basis', width: 120, sortable: false, renderCell: (p) => <DataClassBadge dataClass={p.row.data_class} origin={p.row.source} compact /> },
    {
      field: 'actions', headerName: '', width: 64, sortable: false,
      renderCell: (p) => canAck && p.row.state === 'open' ? (
        <Tooltip title="Acknowledge"><span><IconButton size="small" aria-label={`Acknowledge ${p.row.alert_no}`} disabled={ack.isPending} onClick={(e) => { e.stopPropagation(); ack.mutate(p.row.id); }}><CheckIcon fontSize="small" /></IconButton></span></Tooltip>
      ) : null,
    },
  ];

  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
      <Box sx={{ display: 'grid', gridTemplateColumns: { xs: 'repeat(2, 1fr)', md: 'repeat(5, 1fr)' }, gap: 1.5 }}>
        <StatCard label="Active alerts" value={s?.totals.active} icon={NotificationsActiveIcon} dataClass="measured" loading={summary.isLoading} onClick={() => { setView('active'); setSev([]); setUnack(false); }} caption={s ? `${s.totals.all} in history` : undefined} />
        <StatCard label="Critical" value={s?.totals.critical_active} icon={ReportProblemIcon} status={s && s.totals.critical_active > 0 ? 'critical' : 'normal'} loading={summary.isLoading} onClick={() => { setView('active'); setSev(['critical']); }} />
        <StatCard label="Unacknowledged" value={s?.totals.unacknowledged} icon={MarkEmailUnreadIcon} status={s && s.totals.unacknowledged > 0 ? 'high' : 'normal'} loading={summary.isLoading}
          caption={s?.oldest_unacknowledged_min != null ? `oldest ${Math.round(s.oldest_unacknowledged_min)} min` : undefined} onClick={() => { setView('active'); setUnack(true); }} />
        <StatCard label="Escalated" value={s?.totals.escalated_active} icon={TrendingUpIcon} status={s && s.totals.escalated_active > 0 ? 'high' : 'normal'} loading={summary.isLoading} />
        <StatCard label="Raised in range" value={s?.totals.raised_in_range} icon={HistoryIcon} loading={summary.isLoading} onClick={() => setView('history')} caption="uses the top-bar time range" />
      </Box>

      <Stack direction="row" spacing={1.5} sx={{ flexWrap: 'wrap', rowGap: 1.5, alignItems: 'center' }}>
        <ToggleButtonGroup size="small" exclusive value={view} onChange={(_, v) => v && setView(v)} aria-label="Alert view">
          <ToggleButton value="active">Active</ToggleButton>
          <ToggleButton value="history">History (time range)</ToggleButton>
        </ToggleButtonGroup>
        <Box sx={{ display: 'flex', gap: 0.5 }}>
          {SEVERITIES.map((v) => (
            <Chip key={v} size="small" label={v.toUpperCase()} clickable color={sev.includes(v) ? 'primary' : 'default'} variant={sev.includes(v) ? 'filled' : 'outlined'}
              onClick={() => setSev((x) => (x.includes(v) ? x.filter((y) => y !== v) : [...x, v]))} />
          ))}
        </Box>
        <SelectField label="Category" value={category} onChange={setCategory} options={[{ value: '', label: 'All categories' }, ...(cats.data?.categories ?? []).map((c) => ({ value: c.code, label: c.label }))]} minWidth={190} />
        <SelectField label="State" value={state} onChange={setState} options={[{ value: '', label: 'Any state' }, ...STATES.map((x) => ({ value: x, label: x }))]} minWidth={130} />
        <FormControlLabel control={<Switch size="small" checked={unack} onChange={(e) => setUnack(e.target.checked)} />} label="Unacknowledged only" />
        <TextField size="small" placeholder="Search asset, title…" value={text} onChange={(e) => setText(e.target.value)} sx={{ minWidth: 220 }}
          slotProps={{ input: { startAdornment: <InputAdornment position="start"><SearchIcon fontSize="small" /></InputAdornment> } }} inputProps={{ 'aria-label': 'Search alerts' }} />
        {canAck && <Button size="small" variant="outlined" onClick={() => setConfirmBulk(true)} disabled={!s?.totals.unacknowledged}>Acknowledge all open</Button>}
      </Stack>
      {ack.isError && <MuiAlert severity="error">{errorMessage(ack.error)}</MuiAlert>}

      <ServerDataGrid<AlertRow> endpoint="/alerts" params={filterParams} columns={columns} defaultSort={{ field: 'raised_at', dir: 'desc' }} getRowId={(r) => r.id} onRowClick={(r) => onOpen(r.id)}
        height={560} emptyMessage={view === 'active' ? 'No active alerts match the filters — the network is quiet.' : 'No alerts in this period.'} refetchIntervalMs={30_000} />
      <ConfirmDialog open={confirmBulk} title="Acknowledge all open alerts?" message="Every active, unacknowledged alert you are allowed to see will be acknowledged under your name." confirmLabel="Acknowledge all"
        onConfirm={bulk} onClose={() => setConfirmBulk(false)} />
    </Box>
  );
}
