import { Alert, Avatar, Box, Button, Chip, CircularProgress, Collapse, IconButton, Paper, Stack, Tooltip, Typography } from '@mui/material';
import ContentCopyIcon from '@mui/icons-material/ContentCopy';
import ExpandMoreIcon from '@mui/icons-material/ExpandMore';
import PersonIcon from '@mui/icons-material/Person';
import SmartToyIcon from '@mui/icons-material/SmartToy';
import ThumbDownAltOutlinedIcon from '@mui/icons-material/ThumbDownAltOutlined';
import ThumbDownAltIcon from '@mui/icons-material/ThumbDownAlt';
import ThumbUpAltOutlinedIcon from '@mui/icons-material/ThumbUpAltOutlined';
import ThumbUpAltIcon from '@mui/icons-material/ThumbUpAlt';
import { useState } from 'react';
import { DataClassBadge, isDataClass } from '@/components/DataClassBadge';
import { api } from '@/lib/http';
import { AgentRunView, AssetChips, ChartCardView, CitationsView, KpiCards, ProposalsView, ReportView, SqlView, TableCardView } from './cards';
import { MiniMarkdown } from './markdown';
import type { AssistantPayload, Card, LiveState, UiMessage } from './types';

const ORDER: Record<string, number> = { agent_run: 0, proposals: 1, report: 2, kpis: 3, table: 4, chart: 5, citations: 6, text: 7, sql: 8, assets: 9 };

export function renderCard(c: Card, i: number) {
  switch (c.type) {
    case 'kpis':
      return <KpiCards key={i} card={c} />;
    case 'table':
      return <TableCardView key={i} card={c} />;
    case 'chart':
      return <ChartCardView key={i} card={c} />;
    case 'assets':
      return <AssetChips key={i} card={c} />;
    case 'citations':
      return <CitationsView key={i} card={c} />;
    case 'sql':
      return <SqlView key={i} card={c} />;
    case 'agent_run':
      return <AgentRunView key={i} card={c} />;
    case 'proposals':
      return <ProposalsView key={i} card={c} />;
    case 'report':
      return <ReportView key={i} card={c} />;
    case 'text':
      return (
        <Typography key={i} variant="body2">
          {c.text}
        </Typography>
      );
    default:
      return null;
  }
}

export const sortCards = (cards: Card[]): Card[] => [...cards].sort((a, b) => (ORDER[a.type] ?? 50) - (ORDER[b.type] ?? 50));

function Provenance({ p, status }: { p: AssistantPayload['provenance']; status: string }) {
  const [open, setOpen] = useState(false);
  return (
    <Box>
      <Stack direction="row" spacing={1} alignItems="center" useFlexGap flexWrap="wrap">
        {p.data_class && isDataClass(p.data_class) && <DataClassBadge dataClass={p.data_class} />}
        <Chip size="small" variant="outlined" label={p.mode_label} color={p.mode === 'deterministic' ? 'default' : 'info'} />
        {p.as_of && (
          <Typography variant="caption" color="text.secondary">
            as of {fmtAsOf(p.as_of)}
          </Typography>
        )}
        {p.sources?.length > 0 && (
          <Typography variant="caption" color="text.secondary" sx={{ minWidth: 0 }} noWrap title={p.sources.join(', ')}>
            Sources: {p.sources.slice(0, 3).join(', ')}
            {p.sources.length > 3 ? ` +${p.sources.length - 3}` : ''}
          </Typography>
        )}
        <Button size="small" onClick={() => setOpen((o) => !o)} endIcon={<ExpandMoreIcon sx={{ transform: open ? 'rotate(180deg)' : 'none' }} />}>
          How I got this
        </Button>
      </Stack>
      <Collapse in={open} unmountOnExit>
        <Paper variant="outlined" sx={{ p: 1, mt: 0.5 }}>
          {p.method && (
            <Typography variant="body2" sx={{ mb: 0.75 }}>
              <strong>Method:</strong> {p.method}
            </Typography>
          )}
          <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mb: 0.5 }}>
            Intent: {p.intent} · {p.total_ms != null ? `${p.total_ms} ms` : ''} · status: {status}
          </Typography>
          <Stack direction="row" spacing={0.75} useFlexGap flexWrap="wrap">
            {p.tools.map((t, i) => (
              <Chip key={i} size="small" variant="outlined" color={t.status === 'ok' ? 'success' : t.status === 'denied' ? 'warning' : t.status === 'error' ? 'error' : 'default'} label={`${t.tool} · ${t.status}${t.duration_ms != null ? ` · ${t.duration_ms} ms` : ''}`} />
            ))}
            {!p.tools.length && (
              <Typography variant="caption" color="text.secondary">
                No data tools were needed.
              </Typography>
            )}
          </Stack>
        </Paper>
      </Collapse>
    </Box>
  );
}

function fmtAsOf(s: string): string {
  const d = new Date(s);
  return Number.isNaN(d.getTime()) ? s : d.toLocaleString();
}

function Feedback({ id }: { id: number }) {
  const [vote, setVote] = useState<0 | 1 | -1>(0);
  const send = async (r: 1 | -1) => {
    setVote(r);
    try {
      await api.post(`/copilot/messages/${id}/feedback`, { rating: r });
    } catch {
      setVote(0);
    }
  };
  return (
    <>
      <Tooltip title="Helpful">
        <IconButton size="small" aria-label="Helpful" aria-pressed={vote === 1} onClick={() => send(1)}>
          {vote === 1 ? <ThumbUpAltIcon fontSize="small" color="primary" /> : <ThumbUpAltOutlinedIcon fontSize="small" />}
        </IconButton>
      </Tooltip>
      <Tooltip title="Not helpful">
        <IconButton size="small" aria-label="Not helpful" aria-pressed={vote === -1} onClick={() => send(-1)}>
          {vote === -1 ? <ThumbDownAltIcon fontSize="small" color="error" /> : <ThumbDownAltOutlinedIcon fontSize="small" />}
        </IconButton>
      </Tooltip>
    </>
  );
}

function LiveProgress({ live }: { live: LiveState }) {
  return (
    <Stack spacing={0.75} aria-live="polite">
      <Stack direction="row" spacing={1} alignItems="center">
        <CircularProgress size={16} />
        <Typography variant="body2" color="text.secondary">
          {live.status ?? 'Working…'}
        </Typography>
      </Stack>
      {live.tools.length > 0 && (
        <Stack direction="row" spacing={0.75} useFlexGap flexWrap="wrap">
          {live.tools.map((t, i) => (
            <Chip key={i} size="small" variant="outlined" color={t.status === 'running' ? 'info' : t.status === 'ok' ? 'success' : 'default'} label={`${t.tool}${t.status === 'running' ? ' …' : ` · ${t.status}${t.duration_ms != null ? ` · ${t.duration_ms} ms` : ''}`}`} />
          ))}
        </Stack>
      )}
      {live.steps.length > 0 && (
        <Paper variant="outlined" sx={{ p: 1 }}>
          <Typography variant="caption" color="text.secondary">
            Agent steps (live)
          </Typography>
          <Stack component="ol" spacing={0.25} sx={{ m: 0, p: 0, listStyle: 'none', maxHeight: 180, overflowY: 'auto' }}>
            {live.steps.map((s) => (
              <Typography key={s.seq} component="li" variant="body2" noWrap title={s.summary ?? ''}>
                {s.agent ? `${s.agent.replace(/_/g, ' ')}: ` : ''}
                {s.title ?? s.tool} {s.summary ? <Typography component="span" variant="caption" color="text.secondary">— {s.summary}</Typography> : null}
              </Typography>
            ))}
          </Stack>
        </Paper>
      )}
      {live.text && <MiniMarkdown text={live.text} />}
    </Stack>
  );
}

interface Props {
  m: UiMessage;
  onAsk: (q: string) => void;
}

export function MessageView({ m, onAsk }: Props) {
  if (m.role === 'user') {
    return (
      <Stack direction="row" justifyContent="flex-end" spacing={1}>
        <Paper sx={{ px: 1.5, py: 1, maxWidth: '85%', bgcolor: 'primary.main', color: 'primary.contrastText' }}>
          <Typography variant="body2" sx={{ whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}>
            {m.content}
          </Typography>
        </Paper>
        <Avatar sx={{ width: 28, height: 28 }}>
          <PersonIcon fontSize="small" />
        </Avatar>
      </Stack>
    );
  }
  const p = m.payload;
  return (
    <Stack direction="row" spacing={1} alignItems="flex-start">
      <Avatar sx={{ width: 28, height: 28, bgcolor: 'secondary.main' }}>
        <SmartToyIcon fontSize="small" />
      </Avatar>
      <Paper variant="outlined" sx={{ p: 1.5, flex: 1, minWidth: 0 }}>
        <Stack spacing={1.25}>
          {m.pending && m.live && <LiveProgress live={m.live} />}
          {m.error && (
            <Alert severity="error" action={<Button size="small" color="inherit" onClick={() => onAsk(m.content)}>Retry</Button>}>
              {m.error}
            </Alert>
          )}
          {p && (
            <>
              {p.status === 'denied' ? (
                <Alert severity="warning" variant="outlined">
                  <MiniMarkdown text={p.answer} />
                </Alert>
              ) : p.status === 'error' ? (
                <Alert severity="error" variant="outlined">
                  <MiniMarkdown text={p.answer} />
                </Alert>
              ) : (
                <MiniMarkdown text={p.answer} />
              )}
              {p.notes.map((n, i) => (
                <Alert key={i} severity="info" variant="outlined" sx={{ py: 0 }}>
                  <Typography variant="caption">{n}</Typography>
                </Alert>
              ))}
              {sortCards(p.cards).map(renderCard)}
              <Provenance p={p.provenance} status={p.status} />
              {p.followups.length > 0 && (
                <Stack direction="row" spacing={0.75} useFlexGap flexWrap="wrap" aria-label="Suggested follow-ups">
                  {p.followups.map((f) => (
                    <Chip key={f} size="small" label={f} onClick={() => onAsk(f)} clickable variant="outlined" color="primary" />
                  ))}
                </Stack>
              )}
              <Stack direction="row" spacing={0.5} alignItems="center">
                <Tooltip title="Copy answer">
                  <IconButton size="small" aria-label="Copy answer" onClick={() => navigator.clipboard?.writeText(p.answer)}>
                    <ContentCopyIcon fontSize="small" />
                  </IconButton>
                </Tooltip>
                {p.message_id != null && <Feedback id={p.message_id} />}
              </Stack>
            </>
          )}
        </Stack>
      </Paper>
    </Stack>
  );
}
