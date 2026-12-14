import { Alert, Autocomplete, Badge, Box, Button, Chip, Divider, FormControlLabel, IconButton, ListItem, List, ListItemText, Menu, MenuItem, Paper, Snackbar, Stack, Switch, Tab, Tabs, TextField, Tooltip, Typography } from '@mui/material';
import UndoIcon from '@mui/icons-material/Undo';
import RedoIcon from '@mui/icons-material/Redo';
import SaveIcon from '@mui/icons-material/Save';
import HistoryIcon from '@mui/icons-material/History';
import FitScreenIcon from '@mui/icons-material/FitScreen';
import FileDownloadIcon from '@mui/icons-material/FileDownload';
import MapOutlinedIcon from '@mui/icons-material/MapOutlined';
import SearchIcon from '@mui/icons-material/Search';
import CloudDoneIcon from '@mui/icons-material/CloudDone';
import CloudSyncIcon from '@mui/icons-material/CloudSync';
import CloudOffIcon from '@mui/icons-material/CloudOff';
import { Background, ConnectionMode, Controls, MiniMap, ReactFlow, ReactFlowProvider, useNodesInitialized, useReactFlow, type Connection, type Edge, type Node } from '@xyflow/react';
import '@xyflow/react/dist/style.css';
import { useCallback, useEffect, useMemo, useRef, useState, type DragEvent } from 'react';
import { Link as RouterLink, useParams } from 'react-router-dom';
import { ErrorState, LoadingState } from '@/components/States';
import { useLive } from '@/hooks/useLive';
import { useThresholds } from '@/hooks/useThresholds';
import type { LiveFrame } from '@/lib/liveSocket';
import { STATUS_COLORS } from '@/lib/status';
import { useAuth } from '@/stores/auth';
import { useBreadcrumbLabel } from '@/stores/breadcrumbs';
import { useUi } from '@/stores/ui';
import { sldApi } from './api';
import { exportPdf, exportPng, download, safeName } from './exportDiagram';
import { LiveRmsPanel, useRouteAvailable } from './LiveRmsPanel';
import { Palette, DND_MIME } from './Palette';
import { PropertiesPanel } from './PropertiesPanel';
import { SldEdgeView, edgeTypes } from './SldEdgeView';
import { nodeTypes } from './SldNodeView';
import { checkConnectionLocal, type Conn } from './rules';
import { useSld } from './store';
import { ValidationPanel } from './ValidationPanel';
import { VersionsPanel } from './VersionsPanel';
import { ReviewDialog } from './ReviewDialog';
import type { SldType } from './types';

void SldEdgeView;

const LEGEND = [
  { label: 'Normal', color: STATUS_COLORS.normal },
  { label: 'Warning 80–90 %', color: STATUS_COLORS.warning },
  { label: 'High 90–100 %', color: STATUS_COLORS.high },
  { label: 'Critical > 100 %', color: STATUS_COLORS.critical },
  { label: 'No comms', color: STATUS_COLORS.nocomms },
  { label: 'De-energised', color: STATUS_COLORS.deenergised },
];

function Legend() {
  return (
    <Stack direction="row" spacing={1.25} flexWrap="wrap" useFlexGap alignItems="center" aria-label="Colour legend">
      {LEGEND.map((l) => (
        <Stack key={l.label} direction="row" spacing={0.5} alignItems="center">
          <Box sx={{ width: 12, height: 4, borderRadius: 1, bgcolor: l.color }} />
          <Typography variant="caption" color="text.secondary">{l.label}</Typography>
        </Stack>
      ))}
      <Stack direction="row" spacing={0.5} alignItems="center"><Box sx={{ width: 12, height: 0, borderTop: `2px dashed ${STATUS_COLORS.normal}` }} /><Typography variant="caption" color="text.secondary">New (not yet approved)</Typography></Stack>
    </Stack>
  );
}

function Editor({ id }: { id: number }) {
  const s = useSld();
  const rf = useReactFlow();
  const mode = useUi((u) => u.mode);
  const can = useAuth((a) => a.can);
  const user = useAuth((a) => a.user);
  const th = useThresholds();
  const [tab, setTab] = useState<'live' | 'props' | 'valid' | 'history'>('props');
  const [versionsOpen, setVersionsOpen] = useState(false);
  const [review, setReview] = useState<number | null>(null);
  const [exportEl, setExportEl] = useState<HTMLElement | null>(null);
  const [renderMs, setRenderMs] = useState<number | null>(null);
  const t0 = useRef(performance.now());
  const refreshTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const hasGis = useRouteAvailable('/gis');
  const hasLf = useRouteAvailable('/loadflow');

  useEffect(() => {
    t0.current = performance.now();
    setRenderMs(null);
    void s.load(id);
    return () => s.reset();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [id]);
  useBreadcrumbLabel(s.meta ? s.meta.name : null);

  // diagram rendered = every node mounted AND measured by React Flow (requirement: < 4 s). Not tied to rAF, which is paused in hidden tabs.
  const initialized = useNodesInitialized();
  const fitted = useRef(false);
  useEffect(() => { fitted.current = false; }, [id]);
  useEffect(() => {
    if (initialized && !fitted.current && s.nodes.length > 0 && !s.loading) {
      fitted.current = true;
      setRenderMs(Math.round(performance.now() - t0.current));
      rf.fitView({ padding: 0.1 });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [initialized, s.nodes.length, s.loading]);

  // overlay refresh + live telemetry
  useEffect(() => {
    if (!s.overlayOn) return;
    const h = setInterval(() => void useSld.getState().refreshOverlay(), 15000);
    return () => clearInterval(h);
  }, [s.overlayOn]);

  const classifier = useMemo(() => ({ loading: th.classify.loading, voltage: th.classify.voltage, temperature: th.classify.temperature }), [th]);
  const assetIds = useMemo(() => [...new Set(s.nodes.map((n) => (n.data as { asset_id?: string }).asset_id).filter((a): a is string => !!a && !a.startsWith('MTR-')))], [s.nodes]);
  const channels = assetIds.length > 0 && assetIds.length <= 200 ? assetIds.map((a) => `telemetry:${a}`) : ['telemetry'];
  const refreshSoon = useCallback(() => {
    if (refreshTimer.current) clearTimeout(refreshTimer.current);
    refreshTimer.current = setTimeout(() => void useSld.getState().refreshOverlay(), 1500);
  }, []);
  const live = useLive(s.overlayOn ? [...channels, 'topology', 'alerts'] : null, (f: LiveFrame) => {
    if (f.type === 'telemetry' && f.asset_id && f.values) s.applyTelemetry(f.asset_id, f.values as Record<string, number | boolean | null>, classifier);
    else if (f.type === 'telemetry_batch' && Array.isArray(f.items)) (f.items as LiveFrame[]).forEach((i) => i.asset_id && i.values && s.applyTelemetry(i.asset_id, i.values as Record<string, number | boolean | null>, classifier));
    else if (f.channel === 'topology' || f.channel === 'alerts') refreshSoon();
  });

  // keyboard shortcuts
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const el = e.target as HTMLElement;
      if (el && (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA' || el.isContentEditable)) return;
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'z') { e.preventDefault(); void (e.shiftKey ? s.redo() : s.undo()); }
      else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'y') { e.preventDefault(); void s.redo(); }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [s]);

  // focus requests (search / validation click)
  useEffect(() => {
    if (!s.focusTick) return;
    rf.fitView({ nodes: [{ id: s.focusTick.id }], duration: 450, maxZoom: 1.4, padding: 0.8 });
    setTab('props');
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [s.focusTick]);

  const isValid = useCallback((c: Edge | Connection) => {
    const st = useSld.getState();
    if (st.readOnly || !st.rules) return false;
    const doc = st.currentDoc();
    const a = doc.nodes.find((n) => n.id === c.source);
    const b = doc.nodes.find((n) => n.id === c.target);
    return checkConnectionLocal(st.rules, doc, c as Conn, a?.type === 'feeder' && b?.type === 'feeder').ok;
  }, []);

  const onDrop = (e: DragEvent) => {
    e.preventDefault();
    const t = e.dataTransfer.getData(DND_MIME) as SldType;
    if (!t) return;
    const pos = rf.screenToFlowPosition({ x: e.clientX, y: e.clientY });
    const nid = s.addNode(t, pos);
    if (nid) { setTab('props'); }
  };

  const meta = s.meta;
  const errors = s.validation?.stats.errors ?? 0;
  const nodeCount = s.nodes.length;
  const syncIcon = s.sync === 'saved' ? <CloudDoneIcon fontSize="small" color="success" /> : s.sync === 'saving' ? <CloudSyncIcon fontSize="small" color="warning" /> : <CloudOffIcon fontSize="small" color="error" />;
  const legend = LEGEND;
  const exportMeta = () => ({ title: meta?.name ?? 'SLD', version: s.version?.version ?? '', status: s.versions.find((v) => v.version === s.version?.version)?.status ?? meta?.status ?? '', user: user?.username ?? '', legend });
  const doExport = async (kind: 'png' | 'pdf' | 'report') => {
    setExportEl(null);
    try {
      if (kind === 'report') { const b = await sldApi.reportPdf(id, meta?.published_version ?? undefined); const url = URL.createObjectURL(b); download(url, `${safeName(meta?.name ?? 'sld')}_report.pdf`); URL.revokeObjectURL(url); }
      else if (kind === 'png') await exportPng(rf.getNodes(), mode === 'dark', exportMeta());
      else await exportPdf(rf.getNodes(), mode === 'dark', exportMeta());
      s.say('success', `Exported ${kind.toUpperCase()}`);
    } catch (e) { s.say('error', `Export failed: ${(e as Error).message}`); }
  };

  if (s.loading && !meta) return <LoadingState message="Loading single-line diagram…" minHeight={400} />;
  if (s.error) return <ErrorState error={new Error(s.error)} onRetry={() => void s.load(id)} />;
  if (!meta) return null;
  const gaps = s.overlay?.summary.gaps.length ?? 0;
  const stale = s.overlay ? Math.max(0, Math.round((Date.now() - new Date(s.overlay.as_of).getTime()) / 1000)) : null;

  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', height: 'calc(100vh - 150px)', minHeight: 560, gap: 1 }}>
      {/* ---- header + toolbar ---- */}
      <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap" useFlexGap>
        <Typography variant="h6" sx={{ mr: 0.5 }}>{meta.name}</Typography>
        <Chip size="small" label={`v${s.version?.version ?? meta.current_version}`} />
        <Chip size="small" color={meta.status === 'approved' ? 'success' : meta.status === 'pending_approval' ? 'warning' : 'default'} label={meta.status.replace('_', ' ')} />
        <Chip size="small" variant="outlined" label={`${meta.scope_type}${meta.scope_id ? ' ' + meta.scope_id : ''}`} />
        <Chip size="small" variant="outlined" label={`${nodeCount} elements`} />
        {renderMs != null && <Tooltip title="Time from opening the page to the diagram being painted (target < 4 s)"><Chip size="small" variant="outlined" color={renderMs < 4000 ? 'success' : 'warning'} label={`rendered in ${(renderMs / 1000).toFixed(2)} s`} /></Tooltip>}
        <Box sx={{ flex: 1 }} />
        <Tooltip title={s.sync === 'saved' ? 'All edits are saved to your server-side draft (survives closing the browser)' : s.sync === 'saving' ? 'Saving…' : 'Offline: edits could not be synced'}><span>{syncIcon}</span></Tooltip>
        {s.readOnly && <Chip size="small" color="info" label="read-only" />}
      </Stack>
      <Paper variant="outlined" sx={{ p: 0.75, display: 'flex', gap: 0.75, alignItems: 'center', flexWrap: 'wrap' }}>
        <Tooltip title="Undo (Ctrl+Z) — persists across sessions"><span><IconButton size="small" disabled={!s.canUndo || s.readOnly} onClick={() => void s.undo()} aria-label="Undo"><UndoIcon /></IconButton></span></Tooltip>
        <Tooltip title="Redo (Ctrl+Y)"><span><IconButton size="small" disabled={!s.canRedo || s.readOnly} onClick={() => void s.redo()} aria-label="Redo"><RedoIcon /></IconButton></span></Tooltip>
        <Divider orientation="vertical" flexItem />
        {can('sld:edit') && <Tooltip title="Save the working copy as a new version"><span><Button size="small" startIcon={<SaveIcon />} disabled={!s.dirty} onClick={() => setVersionsOpen(true)}>Save version</Button></span></Tooltip>}
        <Button size="small" startIcon={<Badge color="warning" variant="dot" invisible={meta.status !== 'pending_approval'}><HistoryIcon /></Badge>} onClick={() => setVersionsOpen(true)}>Versions</Button>
        {meta.status === 'pending_approval' && can('sld:approve') && (
          <Button size="small" color="warning" variant="outlined" onClick={() => setReview(s.versions.find((v) => v.status === 'pending_approval')?.version ?? null)}>Review pending change</Button>
        )}
        <Divider orientation="vertical" flexItem />
        <Tooltip title="Zoom to fit"><IconButton size="small" onClick={() => rf.fitView({ duration: 400, padding: 0.1 })} aria-label="Fit view"><FitScreenIcon /></IconButton></Tooltip>
        <Autocomplete size="small" sx={{ width: 220 }} options={s.nodes} getOptionLabel={(n) => `${(n.data as { asset_id?: string }).asset_id ?? n.id}${(n.data as { label?: string }).label ? ' · ' + (n.data as { label?: string }).label : ''}`}
          onChange={(_, n) => n && s.focusNode(n.id)} renderInput={(p) => <TextField {...p} placeholder="Find element…" InputProps={{ ...p.InputProps, startAdornment: <SearchIcon fontSize="small" sx={{ mr: 0.5 }} /> }} />} />
        <Divider orientation="vertical" flexItem />
        <FormControlLabel sx={{ m: 0 }} control={<Switch size="small" checked={s.overlayOn} onChange={(e) => s.setOverlayOn(e.target.checked)} />} label="Live overlay" />
        <FormControlLabel sx={{ m: 0 }} control={<Switch size="small" checked={s.gapsOn} onChange={(e) => s.setGapsOn(e.target.checked)} />} label={`Data gaps${gaps ? ` (${gaps})` : ''}`} />
        {s.overlayOn && stale != null && <Tooltip title={`Overlay data as of ${new Date(s.overlay!.as_of).toLocaleTimeString()}. WebSocket: ${live.status}`}><Chip size="small" variant="outlined" label={`${live.status === 'open' ? 'live' : live.status} · ${stale}s`} color={live.status === 'open' ? 'success' : 'default'} /></Tooltip>}
        <Box sx={{ flex: 1 }} />
        <Button size="small" startIcon={<FileDownloadIcon />} onClick={(e) => setExportEl(e.currentTarget)}>Export</Button>
        <Menu anchorEl={exportEl} open={!!exportEl} onClose={() => setExportEl(null)}>
          <MenuItem onClick={() => void doExport('png')}>Diagram as PNG</MenuItem>
          <MenuItem onClick={() => void doExport('pdf')}>Diagram as PDF (A3, title block + legend)</MenuItem>
          <MenuItem onClick={() => void doExport('report')}>Inventory &amp; validation report (PDF)</MenuItem>
        </Menu>
        {hasGis && meta.scope_id && <Button size="small" startIcon={<MapOutlinedIcon />} component={RouterLink} to={`/gis?asset=${encodeURIComponent(meta.scope_id)}`}>Map view</Button>}
        {hasLf && meta.scope_id && <Button size="small" component={RouterLink} to={`/loadflow?scope=${meta.scope_type}:${encodeURIComponent(meta.scope_id)}`}>Load flow</Button>}
      </Paper>
      {s.draftNote && (
        <Alert severity="warning" action={<Button color="inherit" size="small" onClick={async () => { await sldApi.discardDraft(id); void s.load(id); }}>Discard draft, load latest</Button>}>{s.draftNote}</Alert>
      )}
      {!s.loading && meta.scope_type !== 'custom' && assetIds.length === 0 && nodeCount === 0 && <Alert severity="info">This diagram is empty. Use “Refresh from topology” in Versions.</Alert>}
      {s.overlayOn && <Legend />}

      {/* ---- palette | canvas | side panel ---- */}
      <Box sx={{ display: 'flex', gap: 1, flex: 1, minHeight: 0 }}>
        <Palette />
        <Box className="sld-canvas" sx={{ flex: 1, minWidth: 0, border: 1, borderColor: 'divider', borderRadius: 1, overflow: 'hidden', position: 'relative' }}
          onDragOver={(e) => { e.preventDefault(); e.dataTransfer.dropEffect = 'move'; }} onDrop={onDrop}>
          <ReactFlow
            nodes={s.nodes as Node[]} edges={s.edges as Edge[]} nodeTypes={nodeTypes} edgeTypes={edgeTypes}
            onNodesChange={s.onNodesChange} onEdgesChange={s.onEdgesChange}
            onConnect={(c) => void s.connect(c)} isValidConnection={isValid} connectionMode={ConnectionMode.Loose}
            onConnectEnd={(_, st) => {
              if (st.toNode && st.fromNode && st.isValid === false) {
                const cur = useSld.getState();
                const chk = cur.rules ? checkConnectionLocal(cur.rules, cur.currentDoc(), { source: st.fromNode.id, sourceHandle: st.fromHandle?.id, target: st.toNode.id, targetHandle: st.toHandle?.id }) : null;
                cur.say('error', `Connection refused: ${chk ? chk.reasons.filter((r) => r.severity === 'error').map((r) => r.message).join('; ') : 'invalid'}`);
              }
            }}
            onNodeDragStop={(_, n) => s.commit(`Move ${(n.data as { asset_id?: string }).asset_id ?? n.id}`)}
            onSelectionDragStop={() => s.commit('Move selection')}
            onNodesDelete={() => setTimeout(() => s.commit('Delete elements'), 0)} onEdgesDelete={() => setTimeout(() => s.commit('Delete link'), 0)}
            onSelectionChange={({ nodes, edges }) => s.setSelection(nodes.map((n) => n.id), edges.map((e) => e.id))}
            onNodeClick={() => setTab('live')} onNodeDoubleClick={() => setTab('props')} onEdgeClick={() => setTab('props')}
            snapToGrid snapGrid={[20, 20]} minZoom={0.05} maxZoom={4} fitView fitViewOptions={{ padding: 0.1 }} colorMode={mode} proOptions={{ hideAttribution: true }}
            deleteKeyCode={s.readOnly ? null : ['Delete', 'Backspace']} nodesDraggable={!s.readOnly} nodesConnectable={!s.readOnly}
            onlyRenderVisibleElements={nodeCount > 250} selectionOnDrag={false}
          >
            <Background gap={20} />
            <Controls showInteractive={false} />
            <MiniMap pannable zoomable ariaLabel="Diagram overview" style={{ width: 120, height: 80 }} />
          </ReactFlow>
        </Box>
        <Box sx={{ width: { xs: 260, lg: 280, xl: 350 }, flexShrink: 0, display: 'flex', flexDirection: 'column', minHeight: 0 }}>
          <Tabs value={tab} onChange={(_, v) => { setTab(v); if (v === 'history') void s.loadHistory(); }} variant="fullWidth" sx={{ minHeight: 36, '& .MuiTab-root': { minHeight: 36, py: 0, fontSize: 12 } }}>
            <Tab value="live" label="Live" />
            <Tab value="props" label="Properties" />
            <Tab value="valid" label={<Badge color={errors ? 'error' : 'success'} variant="dot" invisible={!s.validation} sx={{ '& .MuiBadge-badge': { right: -8 } }}>Rules</Badge>} />
            <Tab value="history" label="History" />
          </Tabs>
          <Box sx={{ flex: 1, minHeight: 0, mt: 0.5 }}>
            {tab === 'live' && (s.selection.nodes.length === 1 ? <LiveRmsPanel nodeId={s.selection.nodes[0]} onClose={() => setTab('props')} /> : <Paper variant="outlined" sx={{ p: 1.5 }}><Typography variant="body2" color="text.secondary">Click a component to see its live RMS parameters (voltage, current, power, PF, loading, communication status) and trend.</Typography></Paper>)}
            {tab === 'props' && <PropertiesPanel />}
            {tab === 'valid' && <ValidationPanel />}
            {tab === 'history' && (
              <Paper variant="outlined" sx={{ p: 1, height: '100%', overflowY: 'auto' }}>
                <Typography variant="overline" color="text.secondary">Edit history (kept on the server)</Typography>
                {s.history.length === 0 ? <Typography variant="body2" color="text.secondary">No edits yet.</Typography> : (
                  <List dense disablePadding>
                    {[...s.history].reverse().map((h) => (
                      <ListItem key={h.seq} disableGutters sx={{ opacity: h.applied ? 1 : 0.45 }}>
                        <ListItemText primary={h.label} secondary={`#${h.seq} · ${new Date(h.ts).toLocaleTimeString()}${h.applied ? '' : ' · undone'}`} primaryTypographyProps={{ variant: 'body2' }} secondaryTypographyProps={{ variant: 'caption' }} />
                      </ListItem>
                    ))}
                  </List>
                )}
              </Paper>
            )}
          </Box>
        </Box>
      </Box>

      <VersionsPanel open={versionsOpen} onClose={() => setVersionsOpen(false)} onReload={() => void s.load(id)} />
      {review != null && <ReviewDialog open onClose={() => setReview(null)} diagramId={id} version={review} onDone={() => void s.load(id)} />}
      <Snackbar key={s.toast?.key} open={!!s.toast} autoHideDuration={s.toast?.severity === 'error' ? 8000 : 3500} onClose={() => useSld.setState({ toast: null })} anchorOrigin={{ vertical: 'bottom', horizontal: 'center' }}>
        {s.toast ? <Alert severity={s.toast.severity} variant="filled" onClose={() => useSld.setState({ toast: null })} sx={{ maxWidth: 720 }}>{s.toast.message}</Alert> : undefined}
      </Snackbar>
    </Box>
  );
}

export default function SldEditorPage() {
  const { diagramId } = useParams();
  const id = Number(diagramId);
  if (!Number.isFinite(id)) return <ErrorState error={new Error('Invalid diagram id')} />;
  return (
    <ReactFlowProvider>
      <Editor id={id} />
    </ReactFlowProvider>
  );
}
