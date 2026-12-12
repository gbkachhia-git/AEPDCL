import {
  Alert, Box, Button, Card, CardContent, Chip, Dialog, DialogActions, DialogContent, DialogTitle, Drawer, IconButton, InputAdornment, MenuItem, Stack, Table, TableBody, TableCell,
  TableContainer, TableHead, TableRow, TextField, Tooltip, Typography,
} from '@mui/material';
import CloseIcon from '@mui/icons-material/Close';
import DeleteOutlineIcon from '@mui/icons-material/DeleteOutline';
import RefreshIcon from '@mui/icons-material/Refresh';
import SearchIcon from '@mui/icons-material/Search';
import UploadFileIcon from '@mui/icons-material/UploadFile';
import VisibilityOutlinedIcon from '@mui/icons-material/VisibilityOutlined';
import { useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { ConfirmDialog } from '@/components/ConfirmDialog';
import { EmptyState, ErrorState, LoadingState } from '@/components/States';
import { useApi, useApiQuery } from '@/hooks/useApi';
import { errorMessage } from '@/lib/http';
import { useAuth } from '@/stores/auth';
import { highlight, MarkdownView, queryTerms } from './highlight';

interface Doc {
  id: number;
  key: string;
  title: string;
  filename: string | null;
  category: string | null;
  source: 'seed' | 'upload';
  synthetic: boolean;
  chunks: number;
  chars: number;
  uploaded_by: string | null;
  updated_at: string;
}
interface DocDetail extends Doc {
  content: string;
  sections: { id: number; section: string | null; page: number | null }[];
}
interface Hit {
  doc_id: number;
  key: string;
  title: string;
  section: string | null;
  page: number | null;
  snippet: string;
  score: number;
  scope: string;
  category: string | null;
  synthetic: boolean;
}
interface SearchResult {
  query: string;
  results: Hit[];
  answer: string;
  provenance: { source: string; method: string };
}

const CATEGORY_LABEL: Record<string, string> = {
  operating_procedure: 'Operating procedure', policy: 'Policy', asset_management: 'Asset management', energy_audit: 'Energy audit', reference: 'Reference', planning: 'Planning',
  uploaded: 'Uploaded', test: 'Test',
};
const catLabel = (c: string | null) => (c ? CATEGORY_LABEL[c] ?? c : 'General');

export default function KnowledgePage() {
  const api = useApi();
  const qc = useQueryClient();
  const canManage = useAuth((s) => s.can('knowledge:manage'));
  const [category, setCategory] = useState<string>('');
  const docs = useApiQuery<{ items: Doc[]; total: number; categories: string[] }>('/knowledge/documents', category ? { category } : undefined);
  const [q, setQ] = useState('');
  const [submitted, setSubmitted] = useState('');
  const search = useApiQuery<SearchResult>('/knowledge/search', { q: submitted, k: 8 }, { enabled: submitted.trim().length >= 2 });
  const [viewId, setViewId] = useState<number | null>(null);
  const [viewTerms, setViewTerms] = useState<string[]>([]);
  const detail = useApiQuery<DocDetail>(`/knowledge/documents/${viewId}`, undefined, { enabled: viewId !== null });
  const [uploadOpen, setUploadOpen] = useState(false);
  const [delDoc, setDelDoc] = useState<Doc | null>(null);
  const [msg, setMsg] = useState<{ sev: 'success' | 'error'; text: string } | null>(null);
  const [busy, setBusy] = useState(false);

  const refresh = () => {
    qc.invalidateQueries({ queryKey: ['/knowledge/documents'] });
    qc.invalidateQueries({ queryKey: ['/knowledge/search'] });
  };
  const doSearch = () => setSubmitted(q.trim());
  const open = (id: number, terms: string[]) => {
    setViewId(id);
    setViewTerms(terms);
  };
  const reindex = async () => {
    setBusy(true);
    try {
      const r = await api.post<{ documents: number; chunks: number; added: number }>('/knowledge/reindex');
      setMsg({ sev: 'success', text: `Index rebuilt: ${r.documents} documents, ${r.chunks} passages.` });
      refresh();
    } catch (e) {
      setMsg({ sev: 'error', text: errorMessage(e) });
    } finally {
      setBusy(false);
    }
  };
  const del = async (d: Doc) => {
    await api.del(`/knowledge/documents/${d.id}`);
    setMsg({ sev: 'success', text: `Deleted “${d.title}”.` });
    refresh();
  };
  const terms = queryTerms(submitted);

  return (
    <Stack spacing={2}>
      <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap" useFlexGap>
        <Typography variant="h6" sx={{ flexGrow: 1 }}>Knowledge base</Typography>
        {canManage && (
          <>
            <Button size="small" startIcon={<RefreshIcon />} onClick={reindex} disabled={busy}>Reindex</Button>
            <Button size="small" variant="contained" startIcon={<UploadFileIcon />} onClick={() => setUploadOpen(true)}>Upload document</Button>
          </>
        )}
      </Stack>
      <Alert severity="info" variant="outlined">
        Seeded documents are <b>synthetic training material</b> written for this demonstration (operating procedures, policies, KPI definitions, glossary). Answers cite the passage and document they come from.
        Documents you attach to a chat conversation are private to that conversation and never appear here.
      </Alert>
      {msg && <Alert severity={msg.sev} onClose={() => setMsg(null)}>{msg.text}</Alert>}

      <TextField
        fullWidth
        placeholder="Search procedures, policies and definitions — e.g. “what to do when a transformer is overloaded”"
        value={q}
        onChange={(e) => setQ(e.target.value)}
        onKeyDown={(e) => { if (e.key === 'Enter') doSearch(); if (e.key === 'Escape') { setQ(''); setSubmitted(''); } }}
        slotProps={{
          input: {
            startAdornment: <InputAdornment position="start"><SearchIcon /></InputAdornment>,
            endAdornment: (
              <InputAdornment position="end">
                {submitted && <IconButton size="small" aria-label="Clear search" onClick={() => { setQ(''); setSubmitted(''); }}><CloseIcon fontSize="small" /></IconButton>}
                <Button size="small" onClick={doSearch} disabled={q.trim().length < 2}>Search</Button>
              </InputAdornment>
            ),
          },
          htmlInput: { 'aria-label': 'Search the knowledge base' },
        }}
      />

      {submitted ? (
        <Stack spacing={1.5}>
          {search.isLoading && <LoadingState message="Searching…" />}
          {search.isError && <ErrorState error={search.error} onRetry={() => search.refetch()} />}
          {search.data && (
            <>
              <Typography variant="body2" color="text.secondary">
                {search.data.results.length} passage{search.data.results.length === 1 ? '' : 's'} for “{search.data.query}” · {search.data.provenance.method} ranking
              </Typography>
              {search.data.results.length === 0 && (
                <EmptyState title="Nothing found" description="This is not covered by the knowledge base. Rephrase the question, or upload the relevant document." />
              )}
              {search.data.results.map((h, i) => (
                <Card key={`${h.doc_id}-${i}`} variant="outlined" data-testid="kb-hit">
                  <CardContent>
                    <Stack spacing={0.75}>
                      <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap" useFlexGap>
                        <Chip size="small" label={h.key} color="primary" variant="outlined" className="mono" />
                        <Typography variant="subtitle2" sx={{ flexGrow: 1 }}>{h.title}</Typography>
                        {h.synthetic && <Chip size="small" label="Synthetic training material" variant="outlined" />}
                        <Tooltip title="BM25 relevance score"><Chip size="small" label={`score ${h.score.toFixed(1)}`} variant="outlined" /></Tooltip>
                      </Stack>
                      {h.section && <Typography variant="caption" color="text.secondary">{h.section}{h.page ? ` · page ${h.page}` : ''}</Typography>}
                      <Typography variant="body2">{highlight(h.snippet, terms)}</Typography>
                      <Box><Button size="small" startIcon={<VisibilityOutlinedIcon />} onClick={() => open(h.doc_id, terms)}>Open document</Button></Box>
                    </Stack>
                  </CardContent>
                </Card>
              ))}
            </>
          )}
        </Stack>
      ) : (
        <Stack spacing={1.5}>
          <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap" useFlexGap>
            <Chip label="All" clickable color={category === '' ? 'primary' : 'default'} onClick={() => setCategory('')} />
            {(docs.data?.categories ?? []).map((c) => (
              <Chip key={c} label={catLabel(c)} clickable color={category === c ? 'primary' : 'default'} onClick={() => setCategory(c)} />
            ))}
            <Box sx={{ flexGrow: 1 }} />
            {docs.data && <Typography variant="caption" color="text.secondary">{docs.data.total} documents</Typography>}
          </Stack>
          {docs.isLoading && <LoadingState message="Loading documents…" />}
          {docs.isError && <ErrorState error={docs.error} onRetry={() => docs.refetch()} />}
          {docs.data && docs.data.items.length === 0 && <EmptyState title="No documents" description="Upload a document to build the knowledge base." />}
          {docs.data && docs.data.items.length > 0 && (
            <TableContainer sx={{ border: 1, borderColor: 'divider', borderRadius: 1 }}>
              <Table size="small">
                <TableHead>
                  <TableRow>
                    <TableCell>Key</TableCell><TableCell>Title</TableCell><TableCell>Category</TableCell><TableCell>Source</TableCell>
                    <TableCell align="right">Passages</TableCell><TableCell align="right">Actions</TableCell>
                  </TableRow>
                </TableHead>
                <TableBody>
                  {docs.data.items.map((d) => (
                    <TableRow key={d.id} hover>
                      <TableCell className="mono">{d.key}</TableCell>
                      <TableCell>{d.title}</TableCell>
                      <TableCell>{catLabel(d.category)}</TableCell>
                      <TableCell>{d.synthetic ? <Chip size="small" variant="outlined" label="Synthetic seed" /> : <Chip size="small" variant="outlined" color="primary" label={`Uploaded${d.uploaded_by ? ` by ${d.uploaded_by}` : ''}`} />}</TableCell>
                      <TableCell align="right">{d.chunks}</TableCell>
                      <TableCell align="right" sx={{ whiteSpace: 'nowrap' }}>
                        <Tooltip title="View document"><IconButton size="small" aria-label={`View ${d.title}`} onClick={() => open(d.id, [])}><VisibilityOutlinedIcon fontSize="small" /></IconButton></Tooltip>
                        {canManage && <Tooltip title="Delete"><IconButton size="small" aria-label={`Delete ${d.title}`} onClick={() => setDelDoc(d)}><DeleteOutlineIcon fontSize="small" /></IconButton></Tooltip>}
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </TableContainer>
          )}
        </Stack>
      )}

      <Drawer anchor="right" open={viewId !== null} onClose={() => setViewId(null)} slotProps={{ paper: { sx: { width: { xs: '100%', sm: 640 }, p: 0 } } }}>
        <Stack direction="row" alignItems="center" sx={{ p: 2, borderBottom: 1, borderColor: 'divider' }}>
          <Typography variant="subtitle1" sx={{ flexGrow: 1, fontWeight: 600 }}>{detail.data?.title ?? 'Document'}</Typography>
          <IconButton onClick={() => setViewId(null)} aria-label="Close"><CloseIcon /></IconButton>
        </Stack>
        <Box sx={{ p: 2.5, overflow: 'auto' }}>
          {detail.isLoading && <LoadingState message="Loading document…" />}
          {detail.isError && <ErrorState error={detail.error} />}
          {detail.data && (
            <>
              <Stack direction="row" spacing={1} sx={{ mb: 2 }} flexWrap="wrap" useFlexGap>
                <Chip size="small" className="mono" label={detail.data.key} />
                <Chip size="small" variant="outlined" label={catLabel(detail.data.category)} />
                <Chip size="small" variant="outlined" label={`${detail.data.chunks} passages`} />
                {detail.data.synthetic && <Chip size="small" color="warning" variant="outlined" label="Synthetic training material" />}
              </Stack>
              <MarkdownView text={detail.data.content ?? ''} terms={viewTerms} />
            </>
          )}
        </Box>
      </Drawer>

      <UploadDialog open={uploadOpen} onClose={() => setUploadOpen(false)} categories={docs.data?.categories ?? []} onDone={(t) => { setMsg({ sev: 'success', text: t }); refresh(); }} />
      <ConfirmDialog open={!!delDoc} title="Delete document?" danger confirmLabel="Delete" message={`“${delDoc?.title ?? ''}” will be removed from the knowledge base and from search results.`} onConfirm={async () => { if (delDoc) await del(delDoc); }} onClose={() => setDelDoc(null)} />
    </Stack>
  );
}

function UploadDialog({ open, onClose, categories, onDone }: { open: boolean; onClose: () => void; categories: string[]; onDone: (msg: string) => void }) {
  const api = useApi();
  const [file, setFile] = useState<File | null>(null);
  const [title, setTitle] = useState('');
  const [category, setCategory] = useState('uploaded');
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const reset = () => { setFile(null); setTitle(''); setErr(null); setBusy(false); };
  const submit = async () => {
    if (!file) return;
    setBusy(true);
    setErr(null);
    try {
      const fd = new FormData();
      fd.append('file', file);
      if (title.trim()) fd.append('title', title.trim());
      fd.append('category', category);
      const r = await api.client.post<{ title: string; chunks: number }>('/knowledge/documents', fd, { headers: { 'Content-Type': 'multipart/form-data' } });
      onDone(`Uploaded “${r.data.title}” (${r.data.chunks} passages indexed).`);
      reset();
      onClose();
    } catch (e) {
      setErr(errorMessage(e));
      setBusy(false);
    }
  };
  const cats = [...new Set(['uploaded', 'operating_procedure', 'policy', 'asset_management', 'planning', 'reference', ...categories])];
  return (
    <Dialog open={open} onClose={() => { if (!busy) { reset(); onClose(); } }} fullWidth maxWidth="sm">
      <DialogTitle>Upload a document</DialogTitle>
      <DialogContent>
        <Stack spacing={2} sx={{ pt: 1 }}>
          <Typography variant="body2" color="text.secondary">PDF, Word, Excel, CSV, Markdown, text or JSON (max 12 MB). The text is chunked and becomes searchable for everyone with access to the knowledge base.</Typography>
          <Button component="label" variant="outlined" startIcon={<UploadFileIcon />}>
            {file ? file.name : 'Choose file'}
            <input hidden type="file" accept=".pdf,.docx,.xlsx,.xlsm,.csv,.txt,.md,.markdown,.json" onChange={(e) => { const f = e.target.files?.[0] ?? null; setFile(f); if (f && !title) setTitle(f.name.replace(/\.[^.]+$/, '')); }} aria-label="Choose file" />
          </Button>
          <TextField label="Title" value={title} onChange={(e) => setTitle(e.target.value)} size="small" fullWidth />
          <TextField select label="Category" value={category} onChange={(e) => setCategory(e.target.value)} size="small" fullWidth>
            {cats.map((c) => <MenuItem key={c} value={c}>{catLabel(c)}</MenuItem>)}
          </TextField>
          {err && <Alert severity="error">{err}</Alert>}
        </Stack>
      </DialogContent>
      <DialogActions>
        <Button onClick={() => { reset(); onClose(); }} disabled={busy}>Cancel</Button>
        <Button variant="contained" onClick={submit} disabled={!file || busy}>{busy ? 'Uploading…' : 'Upload'}</Button>
      </DialogActions>
    </Dialog>
  );
}
