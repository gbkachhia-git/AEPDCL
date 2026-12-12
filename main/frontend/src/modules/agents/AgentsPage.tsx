import { Alert, Badge, Box, Button, Card, CardActions, CardContent, Chip, FormControlLabel, MenuItem, Paper, Stack, Switch, Tab, Table, TableBody, TableCell, TableHead, TableRow, TablePagination, Tabs, TextField, Tooltip, Typography } from '@mui/material';
import GppGoodIcon from '@mui/icons-material/GppGood';
import PlayArrowIcon from '@mui/icons-material/PlayArrow';
import SmartToyIcon from '@mui/icons-material/SmartToy';
import { useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { EmptyState, ErrorState, LoadingState } from '@/components/States';
import { useApi, useApiQuery } from '@/hooks/useApi';
import { useLive } from '@/hooks/useLive';
import { errorMessage } from '@/lib/http';
import { useAgentsInvalidate, type AgentSpec, type Catalog, type Proposal, type Run, type WorkflowDef } from './api';
import { BuilderTab } from './Builder';
import { confidencePct, RUN_STATUS } from './format';
import { usePerms } from './perms';
import { ProposalCard } from './Proposals';
import { RunView } from './RunView';
import { SchedulesTab } from './Schedules';

const TABS = ['agents', 'run', 'runs', 'approvals', 'builder', 'schedules'] as const;
type Tab = (typeof TABS)[number];

const EXAMPLES = [
  'Investigate all critical grid issues and prepare an executive summary with recommended corrective actions',
  'Investigate the overloaded transformers and tell me what to do',
  'Which feeders have abnormal power losses? Prepare a report',
  'Check the voltage violations and evaluate capacitor or tap options',
  'A feeder has tripped — investigate the outage and recommend restoration',
];

function AgentCard({ a, canManage, onToggle }: { a: AgentSpec; canManage: boolean; onToggle: (a: AgentSpec, v: boolean) => void }) {
  return (
    <Card variant="outlined" sx={{ height: '100%', display: 'flex', flexDirection: 'column', opacity: a.enabled ? 1 : 0.6 }}>
      <CardContent sx={{ flex: 1 }}>
        <Stack direction="row" spacing={1} alignItems="center" sx={{ mb: 0.5 }}>
          <SmartToyIcon fontSize="small" color="primary" />
          <Typography variant="subtitle1" sx={{ fontWeight: 600, flex: 1 }}>
            {a.name}
          </Typography>
          <Chip size="small" label={a.permission_level} color={a.permission_level === 'propose' ? 'warning' : 'default'} />
        </Stack>
        <Typography variant="body2" color="text.secondary" sx={{ mb: 1 }}>
          {a.description}
        </Typography>
        <Typography variant="caption" color="text.secondary" sx={{ fontWeight: 600 }}>
          Responsibilities
        </Typography>
        <Box component="ul" sx={{ m: 0, mb: 1, pl: 2.25 }}>
          {(a.responsibilities ?? []).map((r) => (
            <li key={r}>
              <Typography variant="caption">{r}</Typography>
            </li>
          ))}
        </Box>
        <Typography variant="caption" color="text.secondary" sx={{ fontWeight: 600, display: 'block' }}>
          Tools it may use ({a.allowed_tools.length})
        </Typography>
        <Stack direction="row" spacing={0.5} flexWrap="wrap" useFlexGap sx={{ mt: 0.5 }}>
          {a.allowed_tools.map((t) => (
            <Chip key={t} size="small" variant="outlined" label={t} sx={{ fontSize: 11 }} />
          ))}
        </Stack>
      </CardContent>
      <CardActions sx={{ px: 2, pb: 1.5, justifyContent: 'space-between' }}>
        <Typography variant="caption" color="text.secondary">
          {a.last_run_at ? `last run ${new Date(a.last_run_at).toLocaleString()}` : 'used by the workflows'}
        </Typography>
        <Tooltip title={canManage ? (a.enabled ? 'Disable this agent' : 'Enable this agent') : 'Requires ai:agents:manage'}>
          <span>
            <Switch size="small" checked={a.enabled} disabled={!canManage} onChange={(_, v) => onToggle(a, v)} inputProps={{ 'aria-label': `Enable ${a.name}` }} />
          </span>
        </Tooltip>
      </CardActions>
    </Card>
  );
}

function AgentsTab({ cat }: { cat: Catalog }) {
  const perms = usePerms();
  const api = useApi();
  const invalidate = useAgentsInvalidate();
  const [err, setErr] = useState<string | null>(null);
  const canManage = perms.includes('ai:agents:manage') || perms.includes('*');
  const toggle = async (a: AgentSpec, enabled: boolean) => {
    setErr(null);
    try {
      await api.patch(`/agents/definitions/${a.key}/enabled`, { enabled });
      await invalidate();
    } catch (e) {
      setErr(errorMessage(e));
    }
  };
  return (
    <Stack spacing={2}>
      <Alert severity="info" icon={<GppGoodIcon />}>
        Ten specialised agents collaborate under an orchestrator. They read data, run engineering analyses (load flow, forecasting, health, energy balance) and <b>create proposals</b> — only a human with the right permission can approve an action, and approved
        operations execute on the simulator only.
      </Alert>
      {err && <Alert severity="error">{err}</Alert>}
      <Box sx={{ display: 'grid', gap: 2, gridTemplateColumns: { xs: '1fr', md: 'repeat(2, 1fr)', xl: 'repeat(3, 1fr)' } }}>
        {cat.agents.map((a) => (
          <AgentCard key={a.key} a={a} canManage={canManage} onToggle={toggle} />
        ))}
      </Box>
    </Stack>
  );
}

function WorkflowCard({ w, onStart }: { w: WorkflowDef; onStart: (runId: string) => void }) {
  const api = useApi();
  const perms = usePerms();
  const [vals, setVals] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const canRun = perms.includes('ai:agents:run') || perms.includes('*');
  const go = async () => {
    setBusy(true);
    setErr(null);
    try {
      const params: Record<string, unknown> = {};
      for (const p of w.params) {
        const v = (vals[p.key] ?? '').trim();
        if (v) params[p.key] = p.type === 'number' ? Number(v) : v;
        else if (p.default !== undefined && p.type === 'number') params[p.key] = p.default;
      }
      const r = await api.post<{ id: string }>('/agents/runs', { workflow: w.key, params });
      onStart(r.id);
    } catch (e) {
      setErr(errorMessage(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Card variant="outlined" sx={{ height: '100%', display: 'flex', flexDirection: 'column' }}>
      <CardContent sx={{ flex: 1 }}>
        <Typography variant="caption" color="text.secondary">
          {w.scenario === 6 ? 'Demo D6 — multi-agent' : `Scenario ${w.scenario}`}
        </Typography>
        <Typography variant="subtitle1" sx={{ fontWeight: 600 }}>
          {w.name}
        </Typography>
        <Typography variant="body2" color="text.secondary" sx={{ mb: 1.5 }}>
          {w.description}
        </Typography>
        <Stack spacing={1}>
          {w.params.map((p) => (
            <TextField
              key={p.key}
              size="small"
              label={p.label}
              type={p.type === 'number' ? 'number' : 'text'}
              value={vals[p.key] ?? ''}
              placeholder={p.default !== undefined ? String(p.default) : p.type === 'asset' ? 'e.g. DT-0042' : ''}
              onChange={(e) => setVals((x) => ({ ...x, [p.key]: e.target.value }))}
            />
          ))}
        </Stack>
        {err && (
          <Alert severity="error" sx={{ mt: 1 }}>
            {err}
          </Alert>
        )}
      </CardContent>
      <CardActions sx={{ px: 2, pb: 1.5 }}>
        <Tooltip title={canRun ? '' : 'Requires ai:agents:run'}>
          <span>
            <Button variant="contained" size="small" startIcon={<PlayArrowIcon />} onClick={go} disabled={busy || !canRun}>
              {busy ? 'Starting…' : 'Run'}
            </Button>
          </span>
        </Tooltip>
      </CardActions>
    </Card>
  );
}

function RunTab({ cat, onOpenRun }: { cat: Catalog; onOpenRun: (id: string) => void }) {
  const api = useApi();
  const perms = usePerms();
  const [objective, setObjective] = useState('');
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const canRun = perms.includes('ai:agents:run') || perms.includes('*');
  const ask = async () => {
    setBusy(true);
    setErr(null);
    try {
      const r = await api.post<{ id: string }>('/agents/runs', { objective: objective.trim() });
      onOpenRun(r.id);
    } catch (e) {
      setErr(errorMessage(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Stack spacing={3}>
      <Paper variant="outlined" sx={{ p: 2 }}>
        <Typography variant="subtitle1" sx={{ fontWeight: 600, mb: 0.5 }}>
          Give the agents an objective
        </Typography>
        <Typography variant="body2" color="text.secondary" sx={{ mb: 1.5 }}>
          The orchestrator routes your request to the right workflow, delegates to the specialised agents, and ends with recommendations that need your approval.{' '}
          {cat.ai.mode === 'llm' ? `An LLM (${cat.ai.model}) may assist routing within the same tool whitelist.` : 'Running in deterministic mode (no LLM configured) — every feature works.'}
        </Typography>
        <Stack direction={{ xs: 'column', md: 'row' }} spacing={1.5} alignItems={{ md: 'flex-start' }}>
          <TextField fullWidth multiline minRows={2} label="Objective" value={objective} onChange={(e) => setObjective(e.target.value)} placeholder="e.g. Investigate all critical grid issues and prepare an executive summary with recommended corrective actions" />
          <Button variant="contained" startIcon={<PlayArrowIcon />} onClick={ask} disabled={busy || !canRun || objective.trim().length < 3} sx={{ minWidth: 130, mt: { md: 0.5 } }}>
            {busy ? 'Starting…' : 'Run agents'}
          </Button>
        </Stack>
        <Stack direction="row" spacing={1} flexWrap="wrap" useFlexGap sx={{ mt: 1.5 }}>
          {EXAMPLES.map((ex) => (
            <Chip key={ex} label={ex} size="small" variant="outlined" onClick={() => setObjective(ex)} sx={{ maxWidth: '100%' }} />
          ))}
        </Stack>
        {err && (
          <Alert severity="error" sx={{ mt: 1.5 }}>
            {err}
          </Alert>
        )}
      </Paper>
      <Box>
        <Typography variant="subtitle1" sx={{ fontWeight: 600, mb: 1 }}>
          Or start a workflow directly
        </Typography>
        <Box sx={{ display: 'grid', gap: 2, gridTemplateColumns: { xs: '1fr', md: 'repeat(2, 1fr)', xl: 'repeat(3, 1fr)' } }}>
          {cat.workflows.map((w) => (
            <WorkflowCard key={w.key} w={w} onStart={onOpenRun} />
          ))}
        </Box>
      </Box>
    </Stack>
  );
}

function HistoryTab({ onOpenRun }: { onOpenRun: (id: string) => void }) {
  const [status, setStatus] = useState('');
  const [trigger, setTrigger] = useState('');
  const [page, setPage] = useState(0);
  const [size, setSize] = useState(15);
  const q = useApiQuery<{ items: Run[]; total: number }>('/agents/runs', { status: status || undefined, trigger: trigger || undefined, page: page + 1, page_size: size }, { refetchInterval: 4000 });
  return (
    <Stack spacing={2}>
      <Stack direction="row" spacing={2} flexWrap="wrap" useFlexGap>
        <TextField select size="small" label="Status" value={status} onChange={(e) => { setStatus(e.target.value); setPage(0); }} sx={{ minWidth: 150, flex: { xs: '1 1 140px', sm: '0 0 190px' } }}>
          <MenuItem value="">All</MenuItem>
          {Object.entries(RUN_STATUS).map(([k, v]) => (
            <MenuItem key={k} value={k}>
              {v.label}
            </MenuItem>
          ))}
        </TextField>
        <TextField select size="small" label="Trigger" value={trigger} onChange={(e) => { setTrigger(e.target.value); setPage(0); }} sx={{ minWidth: 130, flex: { xs: '1 1 120px', sm: '0 0 150px' } }}>
          <MenuItem value="">All</MenuItem>
          {['manual', 'alert', 'schedule', 'chat'].map((t) => (
            <MenuItem key={t} value={t}>
              {t}
            </MenuItem>
          ))}
        </TextField>
      </Stack>
      {q.isLoading ? (
        <LoadingState />
      ) : q.isError ? (
        <ErrorState error={q.error} onRetry={() => q.refetch()} />
      ) : q.data && q.data.items.length === 0 ? (
        <EmptyState title="No runs yet" description="Start one from the Run tab." />
      ) : (
        <Paper variant="outlined" sx={{ overflowX: 'auto' }}>
          <Table size="small">
            <TableHead>
              <TableRow>
                <TableCell>Run</TableCell>
                <TableCell>Workflow</TableCell>
                <TableCell>Status</TableCell>
                <TableCell>Trigger / user</TableCell>
                <TableCell>Asset</TableCell>
                <TableCell>Conf.</TableCell>
                <TableCell>Started</TableCell>
                <TableCell>Summary</TableCell>
              </TableRow>
            </TableHead>
            <TableBody>
              {q.data?.items.map((r) => (
                <TableRow key={r.id} hover onClick={() => onOpenRun(r.id)} sx={{ cursor: 'pointer' }}>
                  <TableCell sx={{ whiteSpace: 'nowrap' }}>{r.id}</TableCell>
                  <TableCell>{r.workflow}</TableCell>
                  <TableCell>
                    <Chip size="small" label={RUN_STATUS[r.status].label} color={RUN_STATUS[r.status].color} />
                  </TableCell>
                  <TableCell>
                    {r.trigger} · {r.user ?? '—'}
                  </TableCell>
                  <TableCell>{r.asset_id ?? '—'}</TableCell>
                  <TableCell>{confidencePct(r.confidence)}</TableCell>
                  <TableCell sx={{ whiteSpace: 'nowrap' }}>{r.created_at ? new Date(r.created_at).toLocaleString() : '—'}</TableCell>
                  <TableCell sx={{ maxWidth: 420, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }} title={r.summary ?? r.error ?? ''}>
                    {r.summary ?? r.error ?? ''}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
          <TablePagination
            component="div"
            count={q.data?.total ?? 0}
            page={page}
            onPageChange={(_, p) => setPage(p)}
            rowsPerPage={size}
            onRowsPerPageChange={(e) => { setSize(Number(e.target.value)); setPage(0); }}
            rowsPerPageOptions={[15, 30, 60]}
          />
        </Paper>
      )}
    </Stack>
  );
}

function ApprovalsTab() {
  const [all, setAll] = useState(false);
  const q = useApiQuery<{ items: Proposal[]; total: number }>('/agents/proposals', { status: all ? undefined : 'pending', page_size: 50 }, { refetchInterval: 5000 });
  return (
    <Stack spacing={2}>
      <Stack direction={{ xs: 'column', sm: 'row' }} alignItems={{ sm: 'center' }} spacing={2}>
        <Typography variant="body2" color="text.secondary" sx={{ flex: 1 }}>
          Every recommended action waits here for a human decision. Approving records your identity, the exact payload hash and an approval reference; the action then runs once and is verified.
        </Typography>
        <FormControlLabel control={<Switch checked={all} onChange={(_, v) => setAll(v)} />} label="Show decided / executed" />
      </Stack>
      {q.isLoading ? (
        <LoadingState />
      ) : q.isError ? (
        <ErrorState error={q.error} onRetry={() => q.refetch()} />
      ) : (q.data?.items.length ?? 0) === 0 ? (
        <EmptyState title={all ? 'No proposals' : 'Nothing is waiting for approval'} description="Run an investigation to generate recommendations." />
      ) : (
        <Stack spacing={1.5}>
          {q.data!.items.map((p) => (
            <ProposalCard key={p.id} proposalId={p.id} initial={undefined} defaultOpen={!all && q.data!.items.length <= 3} />
          ))}
        </Stack>
      )}
      <Typography variant="caption" color="text.secondary">
        Lifecycle: pending → approved → executing → executed / failed. Rejected, expired and failed proposals can be re-proposed (a new decision is always required).
      </Typography>
    </Stack>
  );
}

export default function AgentsPage() {
  const [sp, setSp] = useSearchParams();
  const tab: Tab = (TABS as readonly string[]).includes(sp.get('tab') ?? '') ? (sp.get('tab') as Tab) : 'agents';
  const runId = sp.get('run');
  const cat = useApiQuery<Catalog>('/agents/catalog');
  const status = useApiQuery<{ pending_proposals: number; runs: Record<string, number> }>('/agents/status', undefined, { refetchInterval: 6000 });
  const invalidate = useAgentsInvalidate();
  useLive('agents', () => void invalidate());
  const go = (t: Tab, run?: string | null) => {
    const n = new URLSearchParams(sp);
    n.set('tab', t);
    if (run) n.set('run', run);
    else n.delete('run');
    setSp(n);
  };
  const pending = status.data?.pending_proposals ?? 0;
  const openRun = (id: string) => go('runs', id);
  if (cat.isLoading) return <LoadingState message="Loading agents…" />;
  if (cat.isError || !cat.data) return <ErrorState error={cat.error} onRetry={() => cat.refetch()} />;
  return (
    <Stack spacing={2}>
      <Stack direction="row" spacing={1.5} alignItems="center" flexWrap="wrap" useFlexGap>
        <Typography variant="h5" sx={{ fontWeight: 600 }}>
          AI Agents
        </Typography>
        <Chip size="small" color={cat.data.ai.mode === 'llm' ? 'info' : 'default'} label={cat.data.ai.mode === 'llm' ? `LLM: ${cat.data.ai.model}` : 'Deterministic engine'} />
        <Chip size="small" variant="outlined" icon={<GppGoodIcon />} label="Human approval required for every action" />
        {cat.data.governance.auto_investigate && <Chip size="small" color="warning" variant="outlined" label="Auto-investigation of Critical/High alerts ON (read-only)" />}
      </Stack>
      <Tabs value={tab} onChange={(_, v: Tab) => go(v)} variant="scrollable" scrollButtons="auto" aria-label="Agent sections">
        <Tab value="agents" label="Agents" />
        <Tab value="run" label="Run" />
        <Tab value="runs" label="Runs & timeline" />
        <Tab value="approvals" label={<Badge color="warning" badgeContent={pending} max={99}>Approvals&nbsp;&nbsp;</Badge>} />
        <Tab value="builder" label="Agent builder" />
        <Tab value="schedules" label="Schedules" />
      </Tabs>
      {tab === 'agents' && <AgentsTab cat={cat.data} />}
      {tab === 'run' && <RunTab cat={cat.data} onOpenRun={openRun} />}
      {tab === 'runs' && (runId ? <RunView runId={runId} onClose={() => go('runs')} /> : <HistoryTab onOpenRun={openRun} />)}
      {tab === 'approvals' && <ApprovalsTab />}
      {tab === 'builder' && <BuilderTab onOpenRun={openRun} />}
      {tab === 'schedules' && <SchedulesTab onOpenRun={openRun} />}
    </Stack>
  );
}
