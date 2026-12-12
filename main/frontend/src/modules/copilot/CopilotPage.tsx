import { Alert, Box, Button, Chip, Drawer, IconButton, Menu, MenuItem, Paper, Stack, TextField, Tooltip, Typography, useMediaQuery } from '@mui/material';
import { useTheme } from '@mui/material/styles';
import AttachFileIcon from '@mui/icons-material/AttachFile';
import FileDownloadIcon from '@mui/icons-material/FileDownload';
import ForumOutlinedIcon from '@mui/icons-material/ForumOutlined';
import MenuIcon from '@mui/icons-material/Menu';
import SendIcon from '@mui/icons-material/Send';
import SmartToyIcon from '@mui/icons-material/SmartToy';
import StopIcon from '@mui/icons-material/Stop';
import { useEffect, useRef, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import { useApiQuery } from '@/hooks/useApi';
import { api, errorMessage } from '@/lib/http';
import { MessageView } from './MessageView';
import { SessionList } from './SessionList';
import type { ChatDoc, CopilotStatus, Suggestion } from './types';
import { useCopilot } from './useCopilot';
import { filenameFromDisposition, saveBlob } from './utils';

function Suggestions({ items, onAsk }: { items: Suggestion[]; onAsk: (q: string) => void }) {
  return (
    <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', md: 'repeat(2, 1fr)' }, gap: 1 }}>
      {items.map((s) => (
        <Tooltip key={s.text} title={s.available ? '' : `Needs permission: ${(s.requires ?? []).join(' or ')}`} placement="top">
          <span>
            <Paper
              variant="outlined"
              component="button"
              type="button"
              disabled={!s.available}
              onClick={() => onAsk(s.text)}
              sx={{ width: '100%', textAlign: 'left', p: 1.25, cursor: s.available ? 'pointer' : 'not-allowed', opacity: s.available ? 1 : 0.5, font: 'inherit', color: 'inherit', bgcolor: 'background.paper', '&:hover': s.available ? { borderColor: 'primary.main' } : undefined }}
            >
              <Typography variant="body2">{s.text}</Typography>
            </Paper>
          </span>
        </Tooltip>
      ))}
    </Box>
  );
}

export default function CopilotPage() {
  const theme = useTheme();
  const narrow = useMediaQuery(theme.breakpoints.down('md'));
  const [params, setParams] = useSearchParams();
  const sessionId = params.get('s');
  const setSessionId = (id: string | null) =>
    setParams((p) => {
      const n = new URLSearchParams(p);
      if (id) n.set('s', id);
      else n.delete('s');
      return n;
    }, { replace: true });
  const qc = useQueryClient();
  const { messages, busy, loading, send, stop } = useCopilot(sessionId, setSessionId);
  const status = useApiQuery<CopilotStatus>('/copilot/status', undefined, { staleTime: 60_000 });
  const sugg = useApiQuery<{ items: Suggestion[] }>('/copilot/suggestions', undefined, { staleTime: 60_000 });
  const docs = useApiQuery<{ items: ChatDoc[] }>(`/chat/sessions/${sessionId ?? 'none'}/documents`, undefined, { enabled: !!sessionId });
  const [text, setText] = useState('');
  const [drawer, setDrawer] = useState(false);
  const [menu, setMenu] = useState<HTMLElement | null>(null);
  const [attachErr, setAttachErr] = useState<string | null>(null);
  const endRef = useRef<HTMLDivElement>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const prefilled = useRef(false);

  useEffect(() => {
    // block body on purpose: an effect must not return scrollIntoView's value (React would call it as cleanup)
    endRef.current?.scrollIntoView?.({ block: 'end', behavior: 'smooth' });
  }, [messages]);
  // deep link: /copilot?q=Investigate DT-0042  (asked once, then removed from the URL)
  useEffect(() => {
    const q = params.get('q');
    if (q && !prefilled.current && !sessionId) {
      prefilled.current = true;
      setParams((p) => { const n = new URLSearchParams(p); n.delete('q'); return n; }, { replace: true });
      void send(q);
    }
  }, [params, sessionId, send, setParams]);

  const ask = (q: string) => {
    setText('');
    void send(q);
  };
  const upload = async (file: File) => {
    setAttachErr(null);
    try {
      let sid = sessionId;
      if (!sid) {
        sid = (await api.post('/copilot/sessions')).data.id as string;
        setSessionId(sid);
      }
      const fd = new FormData();
      fd.append('file', file);
      await api.post(`/chat/sessions/${sid}/documents`, fd);
      qc.invalidateQueries({ queryKey: [`/chat/sessions/${sid}/documents`] });
    } catch (e) {
      setAttachErr(errorMessage(e));
    }
  };
  const exportChat = async (format: 'md' | 'json') => {
    setMenu(null);
    const r = await api.get(`/copilot/sessions/${sessionId}/export`, { params: { format }, responseType: 'blob' });
    saveBlob(r.data as Blob, filenameFromDisposition(r.headers['content-disposition'], `copilot.${format}`));
  };

  const panel = <SessionList activeId={sessionId} onSelect={(id) => { setSessionId(id); setDrawer(false); }} />;
  const llm = status.data && status.data.mode !== 'deterministic';

  return (
    <Box sx={{ display: 'flex', height: { xs: 'calc(100vh - 170px)', md: 'calc(100vh - 150px)' }, minHeight: 480, gap: 2 }}>
      {!narrow && (
        <Paper variant="outlined" sx={{ width: 260, flexShrink: 0, overflow: 'hidden' }}>
          {panel}
        </Paper>
      )}
      <Drawer open={drawer} onClose={() => setDrawer(false)} PaperProps={{ sx: { width: 280 } }}>
        {panel}
      </Drawer>
      <Paper variant="outlined" sx={{ flex: 1, minWidth: 0, display: 'flex', flexDirection: 'column' }}>
        <Stack direction="row" spacing={1} alignItems="center" sx={{ px: 1.5, py: 1, borderBottom: 1, borderColor: 'divider' }}>
          {narrow && (
            <IconButton aria-label="Conversations" onClick={() => setDrawer(true)}>
              <MenuIcon />
            </IconButton>
          )}
          <SmartToyIcon color="secondary" />
          <Typography variant="subtitle1" sx={{ fontWeight: 600 }}>
            Grid Copilot
          </Typography>
          {status.data && (
            <Tooltip title={llm ? 'A language model plans tool calls; every number still comes from the platform tools.' : 'Rule-based engine: no language model is needed. Every answer is grounded in platform data with its sources shown.'}>
              <Chip size="small" variant="outlined" color={llm ? 'info' : 'default'} label={status.data.mode_label} />
            </Tooltip>
          )}
          <Box sx={{ flexGrow: 1 }} />
          {sessionId && (
            <>
              <Button size="small" startIcon={<FileDownloadIcon />} onClick={(e) => setMenu(e.currentTarget)}>
                Export
              </Button>
              <Menu anchorEl={menu} open={!!menu} onClose={() => setMenu(null)}>
                <MenuItem onClick={() => exportChat('md')}>Markdown transcript</MenuItem>
                <MenuItem onClick={() => exportChat('json')}>JSON (with data and provenance)</MenuItem>
              </Menu>
            </>
          )}
        </Stack>

        <Box sx={{ flex: 1, overflowY: 'auto', p: 2 }} aria-live="polite" aria-label="Conversation">
          {!messages.length && !loading && (
            <Stack spacing={2} alignItems="center" sx={{ maxWidth: 820, mx: 'auto', py: 3 }}>
              <ForumOutlinedIcon sx={{ fontSize: 40 }} color="disabled" />
              <Typography variant="h6">Ask about your grid</Typography>
              <Typography variant="body2" color="text.secondary" align="center">
                I answer from live platform data and always show the sources, time and kind of data (measured, calculated, forecast, AI-inferred). I can start investigations, but I cannot switch equipment or approve anything —
                recommendations wait for an authorised operator.
              </Typography>
              {sugg.data && <Suggestions items={sugg.data.items} onAsk={ask} />}
            </Stack>
          )}
          {loading && (
            <Typography variant="body2" color="text.secondary">
              Loading conversation…
            </Typography>
          )}
          <Stack spacing={2}>
            {messages.map((m) => (
              <MessageView key={m.key} m={m} onAsk={ask} />
            ))}
          </Stack>
          <div ref={endRef} />
        </Box>

        <Box sx={{ p: 1.5, borderTop: 1, borderColor: 'divider' }}>
          {docs.data && sessionId && 'items' in docs.data && (docs.data as { items: ChatDoc[] }).items.length > 0 && (
            <Stack direction="row" spacing={0.75} useFlexGap flexWrap="wrap" sx={{ mb: 1 }} alignItems="center">
              <Typography variant="caption" color="text.secondary">
                Attached to this conversation only (not added to the knowledge base):
              </Typography>
              {(docs.data as { items: ChatDoc[] }).items.map((d) => (
                <Chip
                  key={d.id}
                  size="small"
                  label={d.title || d.filename}
                  onDelete={async () => {
                    await api.delete(`/chat/sessions/${sessionId}/documents/${d.id}`);
                    qc.invalidateQueries({ queryKey: [`/chat/sessions/${sessionId}/documents`] });
                  }}
                />
              ))}
            </Stack>
          )}
          {attachErr && (
            <Alert severity="error" onClose={() => setAttachErr(null)} sx={{ mb: 1 }}>
              {attachErr}
            </Alert>
          )}
          <Stack direction="row" spacing={1} alignItems="flex-end">
            <input ref={fileRef} type="file" hidden accept=".pdf,.docx,.xlsx,.csv,.txt,.md,.json" onChange={(e) => { const f = e.target.files?.[0]; if (f) void upload(f); e.target.value = ''; }} />
            <Tooltip title="Attach a document (PDF, Word, Excel, CSV, text) as context for this conversation only">
              <span>
                <IconButton aria-label="Attach a document" onClick={() => fileRef.current?.click()} disabled={busy}>
                  <AttachFileIcon />
                </IconButton>
              </span>
            </Tooltip>
            <TextField
              fullWidth
              multiline
              maxRows={5}
              size="small"
              placeholder="Ask about loading, voltage, losses, outages, procedures — or “Investigate the overload on DT-0001”"
              value={text}
              onChange={(e) => setText(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
                  e.preventDefault();
                  if (text.trim() && !busy) ask(text);
                }
              }}
              inputProps={{ 'aria-label': 'Message the Copilot', maxLength: 4000 }}
            />
            {busy ? (
              <Button variant="outlined" color="inherit" startIcon={<StopIcon />} onClick={stop}>
                Stop
              </Button>
            ) : (
              <Button variant="contained" endIcon={<SendIcon />} disabled={!text.trim()} onClick={() => ask(text)}>
                Send
              </Button>
            )}
          </Stack>
        </Box>
      </Paper>
    </Box>
  );
}
