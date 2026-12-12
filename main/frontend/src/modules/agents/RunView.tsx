import { Alert, Box, Button, Chip, Collapse, LinearProgress, Paper, Stack, Tooltip, Typography } from '@mui/material';
import { alpha } from '@mui/material/styles';
import CancelIcon from '@mui/icons-material/Cancel';
import ChevronRightIcon from '@mui/icons-material/ChevronRight';
import DescriptionIcon from '@mui/icons-material/Description';
import ExpandMoreIcon from '@mui/icons-material/ExpandMore';
import { useMemo, useState } from 'react';
import { DataClassBadge } from '@/components/DataClassBadge';
import { ErrorState, LoadingState } from '@/components/States';
import { JsonViewer } from '@/components/JsonViewer';
import { useApi } from '@/hooks/useApi';
import { useLive } from '@/hooks/useLive';
import { errorMessage } from '@/lib/http';
import { downloadArtifact, isActive, useAgentsInvalidate, useRun, type Graph, type Step } from './api';
import { agentLabel, confidenceLevel, confidencePct, groupSteps, layoutGraph, RUN_STATUS } from './format';
import { ProposalCard } from './Proposals';
import { usePerms } from './perms';

const KIND_COLOR: Record<string, string> = { read: '#3b9dff', analyse: '#22c7b8', propose: '#e6c229', execute: '#d64545', plan: '#8b95a1', delegate: '#a78bfa' };
const STATUS_ICON: Record<string, string> = { running: '…', ok: '✓', error: '✕', denied: '⛔', skipped: '–' };

function StepRow({ step, depth }: { step: Step; depth: number }) {
  const [open, setOpen] = useState(false);
  const failed = step.status === 'error' || step.status === 'denied';
  const kc = KIND_COLOR[step.kind] ?? '#8b95a1';
  return (
    <Box sx={{ ml: depth * 3, borderLeft: depth ? '2px solid' : 'none', borderColor: 'divider', pl: depth ? 1.5 : 0 }}>
      <Box
        onClick={() => setOpen((o) => !o)}
        role="button"
        tabIndex={0}
        aria-expanded={open}
        aria-label={`Step ${step.seq}: ${step.title || step.tool}`}
        onKeyDown={(e) => (e.key === 'Enter' || e.key === ' ') && setOpen((o) => !o)}
        sx={{ display: 'flex', gap: 1, alignItems: 'flex-start', py: 0.75, px: 1, borderRadius: 1, cursor: 'pointer', '&:hover': { bgcolor: (t) => alpha(t.palette.primary.main, 0.06) } }}
      >
        <Box sx={{ pt: 0.25 }}>{open ? <ExpandMoreIcon fontSize="small" /> : <ChevronRightIcon fontSize="small" />}</Box>
        <Typography variant="caption" sx={{ width: 22, color: 'text.secondary', pt: 0.4 }}>
          #{step.seq}
        </Typography>
        <Box sx={{ width: 18, textAlign: 'center', color: failed ? 'error.main' : step.status === 'running' ? 'info.main' : 'success.main', fontWeight: 700, pt: 0.15 }}>{STATUS_ICON[step.status] ?? '•'}</Box>
        <Box sx={{ flex: 1, minWidth: 0 }}>
          <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap" useFlexGap>
            <Chip size="small" label={agentLabel(step.agent)} variant="outlined" />
            <Chip size="small" label={step.kind} sx={{ bgcolor: alpha(kc, 0.18), color: kc, fontWeight: 600 }} />
            <Typography variant="body2" sx={{ fontWeight: 600 }}>
              {step.kind === 'delegate' ? step.title : step.tool}
            </Typography>
            {step.data_class && <DataClassBadge dataClass={step.data_class} compact />}
            {step.confidence != null && (
              <Tooltip title="Confidence of this step (see the run's confidence basis)">
                <Chip size="small" label={`conf ${confidencePct(step.confidence)}`} color={confidenceLevel(step.confidence) === 'low' ? 'warning' : 'default'} variant="outlined" />
              </Tooltip>
            )}
            {step.duration_ms != null && step.duration_ms > 0 && (
              <Typography variant="caption" color="text.secondary">
                {step.duration_ms >= 1000 ? `${(step.duration_ms / 1000).toFixed(1)} s` : `${Math.round(step.duration_ms)} ms`}
              </Typography>
            )}
          </Stack>
          <Typography variant="body2" color={failed ? 'error.main' : 'text.secondary'} sx={{ mt: 0.25, wordBreak: 'break-word' }}>
            {step.error || step.summary || step.title}
          </Typography>
        </Box>
      </Box>
      <Collapse in={open} unmountOnExit>
        <Box sx={{ ml: 5, mb: 1.5, display: 'grid', gap: 1 }}>
          {step.input != null && (
            <Box>
              <Typography variant="caption" color="text.secondary">
                Input
              </Typography>
              <JsonViewer data={step.input} defaultExpandDepth={1} maxHeight={220} />
            </Box>
          )}
          {step.output != null && (
            <Box>
              <Typography variant="caption" color="text.secondary">
                Output
              </Typography>
              <JsonViewer data={step.output} defaultExpandDepth={1} maxHeight={320} />
            </Box>
          )}
          {step.evidence != null && (
            <Box>
              <Typography variant="caption" color="text.secondary">
                Evidence
              </Typography>
              <JsonViewer data={step.evidence} defaultExpandDepth={1} maxHeight={220} />
            </Box>
          )}
        </Box>
      </Collapse>
    </Box>
  );
}

function Timeline({ steps }: { steps: Step[] }) {
  const tree = useMemo(() => groupSteps(steps), [steps]);
  if (!steps.length) return <Typography color="text.secondary">No steps yet.</Typography>;
  return (
    <Box>
      {tree.map((n) => (
        <Box key={n.step.seq}>
          <StepRow step={n.step} depth={0} />
          {n.children.map((c) => (
            <StepRow key={c.seq} step={c} depth={1} />
          ))}
        </Box>
      ))}
    </Box>
  );
}

const NODE_COLOR: Record<string, string> = { orchestrator: '#a78bfa', agent: '#3b9dff', execution: '#d64545', tool: '#22c7b8' };

export function DelegationGraph({ graph }: { graph: Graph }) {
  const g = useMemo(() => layoutGraph(graph), [graph]);
  return (
    <Box sx={{ overflowX: 'auto' }}>
      <svg width={g.width} height={g.height} role="img" aria-label="Delegation graph: orchestrator, agents and the tools they called">
        <defs>
          <marker id="arr" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="6" markerHeight="6" orient="auto">
            <path d="M0,0 L8,4 L0,8 z" fill="#8b95a1" />
          </marker>
        </defs>
        {g.edges.map((e, i) => {
          const x1 = e.from.x + e.from.w;
          const y1 = e.from.y + e.from.h / 2;
          const x2 = e.to.x;
          const y2 = e.to.y + e.to.h / 2;
          const mx = (x1 + x2) / 2;
          return (
            <g key={i}>
              <path d={`M${x1},${y1} C${mx},${y1} ${mx},${y2} ${x2},${y2}`} fill="none" stroke="#8b95a1" strokeOpacity={0.55} strokeWidth={1 + Math.min(3, Math.log2(e.calls + 1))} markerEnd="url(#arr)" />
              {e.calls > 1 && (
                <text x={mx} y={(y1 + y2) / 2 - 3} fontSize="10" textAnchor="middle" fill="#8b95a1">
                  ×{e.calls}
                </text>
              )}
            </g>
          );
        })}
        {g.nodes.map((n) => {
          const c = NODE_COLOR[n.type] ?? '#8b95a1';
          const bad = (n.errors ?? 0) > 0;
          return (
            <g key={n.id} transform={`translate(${n.x},${n.y})`}>
              <rect width={n.w} height={n.h} rx={6} fill={c} fillOpacity={0.16} stroke={bad ? '#d64545' : c} strokeWidth={bad ? 2 : 1} />
              <text x={8} y={n.h / 2 + 4} fontSize="11" fill="currentColor" style={{ fontWeight: n.type === 'tool' ? 400 : 600 }}>
                {n.label.length > 26 ? `${n.label.slice(0, 25)}…` : n.label}
              </text>
              {n.calls > 0 && n.type !== 'orchestrator' && (
                <text x={n.w - 8} y={n.h / 2 + 4} fontSize="10" textAnchor="end" fill="#8b95a1">
                  {n.calls}
                </text>
              )}
            </g>
          );
        })}
      </svg>
      <Stack direction="row" spacing={2} sx={{ mt: 0.5 }} flexWrap="wrap" useFlexGap>
        {Object.entries({ Orchestrator: 'orchestrator', 'Specialised agent': 'agent', Tool: 'tool', 'Approved execution': 'execution' }).map(([l, t]) => (
          <Stack key={t} direction="row" spacing={0.75} alignItems="center">
            <Box sx={{ width: 10, height: 10, borderRadius: 0.5, bgcolor: NODE_COLOR[t] }} />
            <Typography variant="caption" color="text.secondary">
              {l}
            </Typography>
          </Stack>
        ))}
      </Stack>
    </Box>
  );
}

export function RunView({ runId, onClose }: { runId: string; onClose?: () => void }) {
  const q = useRun(runId);
  const api = useApi();
  const invalidate = useAgentsInvalidate();
  const perms = usePerms();
  const [err, setErr] = useState<string | null>(null);
  const run = q.data;
  useLive('agents', (f) => {
    const id = (f as { run_id?: string }).run_id;
    if (id === runId) void q.refetch();
  });

  if (q.isLoading) return <LoadingState message="Loading run…" />;
  if (q.isError || !run) return <ErrorState error={q.error} onRetry={() => q.refetch()} />;
  const st = RUN_STATUS[run.status];
  const canCancel = isActive(run.status) && perms.includes('ai:agents:run');
  const cancel = async () => {
    setErr(null);
    try {
      await api.post(`/agents/runs/${run.id}/cancel`);
      await invalidate();
    } catch (e) {
      setErr(errorMessage(e));
    }
  };
  return (
    <Stack spacing={2}>
      <Paper variant="outlined" sx={{ p: 2 }}>
        <Stack direction="row" spacing={1.5} alignItems="center" flexWrap="wrap" useFlexGap>
          <Typography variant="h6" sx={{ mr: 1 }}>
            {run.id}
          </Typography>
          <Chip label={st.label} color={st.color} size="small" />
          <Chip label={run.workflow} size="small" variant="outlined" />
          <Chip label={`trigger: ${run.trigger}`} size="small" variant="outlined" />
          <Chip label={run.llm_used ? 'LLM-assisted routing' : 'Deterministic engine'} size="small" variant="outlined" />
          <Box sx={{ flex: 1 }} />
          {run.duration_s != null && <Typography variant="caption" color="text.secondary">{run.duration_s} s · {run.n_steps} steps</Typography>}
          {canCancel && (
            <Button size="small" color="warning" startIcon={<CancelIcon />} onClick={cancel}>
              Cancel run
            </Button>
          )}
          {onClose && <Button size="small" onClick={onClose}>Close</Button>}
        </Stack>
        {isActive(run.status) && <LinearProgress sx={{ mt: 1.5 }} />}
        {run.objective && (
          <Typography variant="body2" sx={{ mt: 1.5 }} color="text.secondary">
            Objective: {run.objective}
          </Typography>
        )}
        {run.summary && (
          <Typography variant="body1" sx={{ mt: 1.5, whiteSpace: 'pre-line' }}>
            {run.summary}
          </Typography>
        )}
        {run.error && (
          <Alert severity="error" sx={{ mt: 1.5 }}>
            {run.error}
          </Alert>
        )}
        {err && (
          <Alert severity="error" sx={{ mt: 1.5 }}>
            {err}
          </Alert>
        )}
        {run.confidence != null && (
          <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mt: 1 }}>
            Confidence {confidencePct(run.confidence)} — {run.confidence_basis ?? 'basis not stated'}
          </Typography>
        )}
        {run.plan && run.plan.length > 0 && (
          <Stack direction="row" spacing={0.75} sx={{ mt: 1.5 }} flexWrap="wrap" useFlexGap>
            {run.plan.map((p, i) => (
              <Chip key={i} size="small" variant="outlined" label={`${i + 1}. ${agentLabel(p.agent)}: ${p.task}`} />
            ))}
          </Stack>
        )}
        {run.artifacts && run.artifacts.length > 0 && (
          <Stack direction="row" spacing={1} sx={{ mt: 1.5 }} flexWrap="wrap" useFlexGap>
            {run.artifacts.map((a) => (
              <Button key={a.id} size="small" variant="outlined" startIcon={<DescriptionIcon />} onClick={() => downloadArtifact(run.id, a).catch((e) => setErr(errorMessage(e)))}>
                {a.name.endsWith('.pdf') ? 'Report (PDF)' : a.name.endsWith('.md') ? 'Report (Markdown)' : a.name}
              </Button>
            ))}
          </Stack>
        )}
      </Paper>

      {run.proposals && run.proposals.length > 0 && (
        <Box>
          <Typography variant="subtitle1" sx={{ mb: 1, fontWeight: 600 }}>
            Recommendations awaiting a human decision
          </Typography>
          <Stack spacing={1.5}>
            {run.proposals.map((p) => (
              <ProposalCard key={p.id} proposalId={p.id} initial={p} defaultOpen />
            ))}
          </Stack>
        </Box>
      )}

      {run.graph && run.graph.nodes.length > 1 && (
        <Paper variant="outlined" sx={{ p: 2 }}>
          <Typography variant="subtitle1" sx={{ mb: 1, fontWeight: 600 }}>
            Delegation graph
          </Typography>
          <DelegationGraph graph={run.graph} />
        </Paper>
      )}

      <Paper variant="outlined" sx={{ p: 2 }}>
        <Typography variant="subtitle1" sx={{ mb: 1, fontWeight: 600 }}>
          Execution timeline ({run.steps?.length ?? 0} steps)
        </Typography>
        <Timeline steps={run.steps ?? []} />
      </Paper>
      {run.proposals?.some((p) => p.status === 'executed') && (
        <Typography variant="caption" color="text.secondary">
          Executed actions:{' '}
          {run.proposals
            .filter((p) => p.status === 'executed')
            .map((p) => p.title)
            .join(' · ')}
        </Typography>
      )}
    </Stack>
  );
}
