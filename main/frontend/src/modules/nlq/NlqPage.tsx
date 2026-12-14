import { Alert, Box, Button, Chip, Divider, IconButton, List, ListItemButton, ListItemText, Paper, Stack, TextField, Tooltip, Typography } from '@mui/material';
import AddCommentOutlinedIcon from '@mui/icons-material/AddCommentOutlined';
import DeleteOutlineIcon from '@mui/icons-material/DeleteOutline';
import PlaylistPlayIcon from '@mui/icons-material/PlaylistPlay';
import SendIcon from '@mui/icons-material/Send';
import { useQueryClient } from '@tanstack/react-query';
import { useCallback, useEffect, useRef, useState } from 'react';
import { ConfirmDialog } from '@/components/ConfirmDialog';
import { LoadingState } from '@/components/States';
import { useApi, useApiQuery } from '@/hooks/useApi';
import { errorMessage } from '@/lib/http';
import { AnswerCard } from './AnswerCard';
import type { ChartType, NlqAnswer, SessionMessage, SessionSummary, Turn } from './types';

interface Examples {
  examples: string[];
  followups: string[];
  demo_chain: string[];
}
interface AiStatus {
  mode: 'llm' | 'deterministic';
  mode_label: string;
  llm: { provider: string; model: string };
}

let seq = 0;
const nid = () => `t${++seq}`;

function turnsFromMessages(msgs: SessionMessage[]): Turn[] {
  return msgs.map((m) =>
    m.role === 'user'
      ? ({ kind: 'user', id: `m${m.id}`, text: m.content ?? '' } as Turn)
      : ({ kind: 'answer', id: `m${m.id}`, answer: { ...(m.payload as NlqAnswer), message_id: m.id } } as Turn),
  );
}

const ACTIVE_KEY = 'nlq.activeSession';

export default function NlqPage() {
  const api = useApi();
  const qc = useQueryClient();
  const sessions = useApiQuery<{ items: SessionSummary[] }>('/nlq/sessions');
  const examples = useApiQuery<Examples>('/nlq/examples');
  const status = useApiQuery<AiStatus>('/ai/status', undefined, { retry: false });
  const [sid, setSid] = useState<string | null>(null);
  const [turns, setTurns] = useState<Turn[]>([]);
  const [text, setText] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [loadingSession, setLoadingSession] = useState(false);
  const [confirmDel, setConfirmDel] = useState<SessionSummary | null>(null);
  const chartPref = useRef<ChartType | undefined>(undefined);
  const bottom = useRef<HTMLDivElement>(null);

  useEffect(() => {
    bottom.current?.scrollIntoView({ behavior: 'smooth', block: 'end' });
  }, [turns.length, busy]);

  // keep the open conversation across a page reload (the history itself is stored server-side)
  const restored = useRef(false);
  useEffect(() => {
    if (restored.current) return;
    restored.current = true;
    let saved: string | null = null;
    try {
      saved = window.sessionStorage.getItem(ACTIVE_KEY);
    } catch {
      /* storage unavailable */
    }
    if (saved) void openSession(saved, true);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  useEffect(() => {
    if (!restored.current) return;
    try {
      if (sid) window.sessionStorage.setItem(ACTIVE_KEY, sid);
      else window.sessionStorage.removeItem(ACTIVE_KEY);
    } catch {
      /* storage unavailable */
    }
  }, [sid]);

  const ask = useCallback(
    async (question: string, sessionId: string | null): Promise<string | null> => {
      const q = question.trim();
      if (!q) return sessionId;
      setError(null);
      setBusy(true);
      setTurns((t) => [...t, { kind: 'user', id: nid(), text: q }, { kind: 'pending', id: 'pending', text: q }]);
      try {
        const r = await api.post<NlqAnswer>('/nlq/ask', { question: q, session_id: sessionId ?? undefined });
        setTurns((t) => [...t.filter((x) => x.kind !== 'pending'), { kind: 'answer', id: nid(), answer: r }]);
        if (r.session_id) setSid(r.session_id);
        qc.invalidateQueries({ queryKey: ['/nlq/sessions'] });
        return r.session_id ?? sessionId;
      } catch (e) {
        setTurns((t) => t.filter((x) => x.kind !== 'pending'));
        setError(errorMessage(e));
        return sessionId;
      } finally {
        setBusy(false);
      }
    },
    [api, qc],
  );

  const send = async (q?: string) => {
    const question = (q ?? text).trim();
    if (!question || busy) return;
    setText('');
    await ask(question, sid);
  };

  const runDemo = async () => {
    if (!examples.data || busy) return;
    let cur: string | null = null; // the demo chain always starts a fresh conversation
    setSid(null);
    setTurns([]);
    for (const q of examples.data.demo_chain) {
      cur = await ask(q, cur);
      await new Promise((r) => setTimeout(r, 400));
    }
  };

  const openSession = async (id: string, silent = false) => {
    setLoadingSession(true);
    setError(null);
    try {
      const s = await api.get<{ id: string; messages: SessionMessage[] }>(`/nlq/sessions/${id}`);
      setSid(s.id);
      setTurns(turnsFromMessages(s.messages));
    } catch (e) {
      if (!silent) setError(errorMessage(e));  // a conversation deleted meanwhile simply starts a fresh chat
    } finally {
      setLoadingSession(false);
    }
  };

  const newChat = () => {
    setSid(null);
    setTurns([]);
    setError(null);
    chartPref.current = undefined;
  };

  const deleteSession = async (s: SessionSummary) => {
    try {
      await api.del(`/nlq/sessions/${s.id}`);
      if (sid === s.id) newChat();
      qc.invalidateQueries({ queryKey: ['/nlq/sessions'] });
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setConfirmDel(null);
    }
  };

  return (
    <Box sx={{ display: 'flex', gap: 2, height: { md: 'calc(100vh - 150px)' }, minHeight: 520, flexDirection: { xs: 'column', md: 'row' } }}>
      {/* sessions */}
      <Paper variant="outlined" sx={{ width: { xs: '100%', md: 264 }, flexShrink: 0, display: 'flex', flexDirection: 'column', maxHeight: { xs: 220, md: 'none' }, overflow: 'hidden' }}>
        <Stack direction="row" alignItems="center" justifyContent="space-between" sx={{ p: 1.5 }}>
          <Typography variant="subtitle2">Conversations</Typography>
          <Tooltip title="New conversation">
            <IconButton size="small" onClick={newChat} aria-label="New conversation">
              <AddCommentOutlinedIcon fontSize="small" />
            </IconButton>
          </Tooltip>
        </Stack>
        <Divider />
        <List dense sx={{ overflow: 'auto', flexGrow: 1, py: 0 }}>
          {(sessions.data?.items ?? []).map((s) => (
            <ListItemButton key={s.id} selected={s.id === sid} onClick={() => openSession(s.id)} sx={{ pr: 6 }}>
              <ListItemText primary={s.title} secondary={`${Math.ceil(s.messages / 2)} question${s.messages > 2 ? 's' : ''}`} primaryTypographyProps={{ noWrap: true }} />
              <IconButton size="small" edge="end" aria-label={`Delete conversation ${s.title}`} onClick={(e) => { e.stopPropagation(); setConfirmDel(s); }} sx={{ position: 'absolute', right: 8 }}>
                <DeleteOutlineIcon fontSize="small" />
              </IconButton>
            </ListItemButton>
          ))}
          {sessions.isSuccess && sessions.data.items.length === 0 && (
            <Typography variant="caption" color="text.secondary" sx={{ p: 2, display: 'block' }}>
              No conversations yet.
            </Typography>
          )}
        </List>
      </Paper>

      {/* conversation */}
      <Paper variant="outlined" sx={{ flexGrow: 1, minWidth: 0, display: 'flex', flexDirection: 'column', overflow: 'hidden' }}>
        <Stack direction="row" alignItems="center" spacing={1} sx={{ p: 1.5 }} flexWrap="wrap" useFlexGap>
          <Typography variant="subtitle1" sx={{ fontWeight: 600, flexGrow: 1 }}>
            Ask questions about your network data
          </Typography>
          {status.data && (
            <Tooltip title={status.data.mode === 'llm' ? `Language model ${status.data.llm.provider}/${status.data.llm.model} writes the SQL; the same validator and read-only executor apply.` : 'No language model configured: questions are answered by the built-in deterministic planner.'}>
              <Chip size="small" variant="outlined" color={status.data.mode === 'llm' ? 'secondary' : 'default'} label={status.data.mode_label} data-testid="mode-badge" />
            </Tooltip>
          )}
          <Button size="small" startIcon={<PlaylistPlayIcon />} onClick={runDemo} disabled={busy || !examples.data}>
            Run 3-step demo
          </Button>
        </Stack>
        <Divider />

        <Box sx={{ flexGrow: 1, overflow: 'auto', p: 2 }}>
          {loadingSession && <LoadingState message="Loading conversation…" />}
          {!loadingSession && turns.length === 0 && (
            <Stack spacing={2} sx={{ maxWidth: 880, mx: 'auto', py: { xs: 1, md: 4 } }}>
              <Typography variant="body1" color="text.secondary">
                Type a question in plain English. The generated SQL, execution time and data source are always shown. Follow-up questions keep the context of the previous one.
              </Typography>
              <Typography variant="overline" color="text.secondary">Try one of these</Typography>
              <Stack direction="row" gap={1} flexWrap="wrap">
                {(examples.data?.examples ?? []).map((e) => (
                  <Chip key={e} label={e} onClick={() => send(e)} clickable color="primary" variant="outlined" disabled={busy} sx={{ height: 'auto', '& .MuiChip-label': { whiteSpace: 'normal', py: 0.75 } }} />
                ))}
              </Stack>
              <Typography variant="overline" color="text.secondary">Follow-up style</Typography>
              <Stack direction="row" gap={1} flexWrap="wrap">
                {(examples.data?.demo_chain ?? []).map((e, i) => (
                  <Chip key={e} label={`${i + 1}. ${e}`} size="small" variant="outlined" onClick={() => setText(e)} clickable />
                ))}
              </Stack>
            </Stack>
          )}
          <Stack spacing={2}>
            {turns.map((t) =>
              t.kind === 'user' ? (
                <Box key={t.id} sx={{ alignSelf: 'flex-end', maxWidth: '85%' }}>
                  <Paper sx={{ px: 1.75, py: 1, bgcolor: 'primary.main', color: 'primary.contrastText', borderRadius: 2 }} data-testid="user-turn">
                    <Typography variant="body2">{t.text}</Typography>
                  </Paper>
                </Box>
              ) : t.kind === 'pending' ? (
                <Typography key={t.id} variant="body2" color="text.secondary" sx={{ pl: 1 }} aria-live="polite">
                  Working on “{t.text}” …
                </Typography>
              ) : (
                <AnswerCard key={t.id} answer={t.answer} onAsk={(q) => send(q)} onChartType={(ty) => (chartPref.current = ty)} disabled={busy} />
              ),
            )}
            {error && <Alert severity="error" onClose={() => setError(null)}>{error}</Alert>}
            <div ref={bottom} />
          </Stack>
        </Box>

        <Divider />
        <Box sx={{ p: 1.5 }}>
          <Stack direction="row" spacing={1} alignItems="flex-end">
            <TextField
              fullWidth
              multiline
              maxRows={4}
              size="small"
              placeholder={turns.length ? 'Ask a follow-up, e.g. “Filter only Zone 1” or “as a line chart”' : 'e.g. Show the top 10 overloaded feeders and generate a bar chart'}
              value={text}
              onChange={(e) => setText(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && !e.shiftKey) {
                  e.preventDefault();
                  send();
                }
              }}
              inputProps={{ 'aria-label': 'Your question', maxLength: 2000 }}
              disabled={busy}
            />
            <Button variant="contained" endIcon={<SendIcon />} onClick={() => send()} disabled={busy || !text.trim()}>
              Ask
            </Button>
          </Stack>
        </Box>
      </Paper>

      <ConfirmDialog
        open={!!confirmDel}
        title="Delete conversation?"
        message={`“${confirmDel?.title ?? ''}” and its results will be removed.`}
        confirmLabel="Delete"
        onConfirm={async () => { if (confirmDel) await deleteSession(confirmDel); }}
        onClose={() => setConfirmDel(null)}
      />
    </Box>
  );
}
