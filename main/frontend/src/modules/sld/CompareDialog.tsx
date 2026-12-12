import { Box, Chip, Dialog, DialogContent, DialogTitle, IconButton, MenuItem, Stack, TextField, Typography, useTheme } from '@mui/material';
import CloseIcon from '@mui/icons-material/Close';
import { Background, Handle, ReactFlow, ReactFlowProvider, type Edge, type Node, type NodeProps } from '@xyflow/react';
import '@xyflow/react/dist/style.css';
import { memo, useEffect, useMemo, useState } from 'react';
import { ErrorState, LoadingState } from '@/components/States';
import { STATUS_COLORS } from '@/lib/status';
import { useUi } from '@/stores/ui';
import { sldApi } from './api';
import { docToFlow } from './convert';
import { FALLBACK_SIZE } from './patch';
import { PORT_SIDES, toPosition } from './ports';
import { SldSymbol } from './symbols';
import { useSld } from './store';
import type { DiffResult, SldDoc, SldNodeData, SldType, TopologyChange, VersionMeta } from './types';

type Mark = 'added' | 'removed' | 'changed' | 'moved';
const COLORS: Record<Mark, string> = { added: STATUS_COLORS.normal, removed: STATUS_COLORS.critical, changed: STATUS_COLORS.warning, moved: '#3b9dff' };

const CompareNode = memo(function CompareNode({ type, data, width, height }: NodeProps) {
  const t = type as SldType;
  const d = data as SldNodeData & { __mark?: Mark };
  const [dw, dh] = FALLBACK_SIZE[t] ?? [40, 40];
  const w = (width as number) ?? dw;
  const h = (height as number) ?? dh;
  const mark = d.__mark;
  const base = useUi((s) => s.mode) === 'dark' ? '#cbd5e1' : '#1f2937';
  const c = mark ? COLORS[mark] : base;
  return (
    <Box sx={{ position: 'relative', width: '100%', height: '100%' }}>
      {mark && <Box sx={{ position: 'absolute', inset: -5, border: `2px ${mark === 'moved' ? 'dotted' : 'solid'} ${c}`, borderRadius: 2 }} />}
      <SldSymbol type={t} w={w} h={h} color={c} closed={d.state !== 'open'} />
      {Object.entries(PORT_SIDES[t] ?? {}).map(([id, side]) => <Handle key={id} id={id} type="source" position={toPosition(side)} style={{ opacity: 0, pointerEvents: 'none' }} isConnectable={false} />)}
      <Box sx={{ position: 'absolute', top: '100%', left: '50%', transform: 'translateX(-50%)', whiteSpace: 'nowrap', fontSize: 10, fontWeight: 600, color: c }}>{d.virtual ? d.label : d.asset_id || d.label}</Box>
    </Box>
  );
});
const types = Object.fromEntries(['grid_source', 'busbar', 'power_transformer', 'circuit_breaker', 'isolator', 'switch', 'feeder', 'distribution_transformer', 'capacitor_bank', 'generator', 'solar_pv', 'battery', 'load', 'meter'].map((t) => [t, CompareNode]));

function Side({ doc, marks, edgeMarks, title }: { doc: SldDoc; marks: Record<string, Mark>; edgeMarks: Record<string, Mark>; title: string }) {
  const mode = useUi((s) => s.mode);
  const f = useMemo(() => {
    const { nodes, edges } = docToFlow(doc);
    return {
      nodes: nodes.map((n) => ({ ...n, draggable: false, selectable: false, data: { ...n.data, __mark: marks[n.id] } })) as Node[],
      edges: edges.map((e) => ({ ...e, type: 'smoothstep', style: { stroke: edgeMarks[e.id] ? COLORS[edgeMarks[e.id]] : mode === 'dark' ? '#64748b' : '#94a3b8', strokeWidth: edgeMarks[e.id] ? 3 : 1.6 } })) as Edge[],
    };
  }, [doc, marks, edgeMarks, mode]);
  return (
    <Box sx={{ flex: 1, minWidth: 0, display: 'flex', flexDirection: 'column' }}>
      <Typography variant="subtitle2" sx={{ mb: 0.5 }}>{title}</Typography>
      <Box sx={{ height: 420, border: 1, borderColor: 'divider', borderRadius: 1, overflow: 'hidden' }}>
        <ReactFlowProvider>
          <ReactFlow nodes={f.nodes} edges={f.edges} nodeTypes={types} fitView minZoom={0.05} nodesDraggable={false} nodesConnectable={false} elementsSelectable={false} colorMode={mode}
            proOptions={{ hideAttribution: true }} onlyRenderVisibleElements={f.nodes.length > 250}>
            <Background gap={20} />
          </ReactFlow>
        </ReactFlowProvider>
      </Box>
    </Box>
  );
}

/** Side-by-side comparison of two versions: removed (red) / added (green) / electrically changed (amber) / only moved (blue). */
export function CompareDialog({ open, onClose, diagramId, initialFrom, initialTo }: { open: boolean; onClose: () => void; diagramId: number; initialFrom: number; initialTo: number }) {
  const versions = useSld((s) => s.versions);
  const [from, setFrom] = useState(initialFrom);
  const [to, setTo] = useState(initialTo);
  const [state, setState] = useState<{ a: SldDoc; b: SldDoc; diff: DiffResult; changes: TopologyChange[]; ma: VersionMeta; mb: VersionMeta } | null>(null);
  const [err, setErr] = useState<unknown>(null);
  const theme = useTheme();
  useEffect(() => { if (open) { setFrom(initialFrom); setTo(initialTo); } }, [open, initialFrom, initialTo]);
  useEffect(() => {
    if (!open || from === to) return setState(null);
    let alive = true;
    setErr(null);
    Promise.all([sldApi.version(diagramId, from), sldApi.version(diagramId, to), sldApi.compare(diagramId, from, to)])
      .then(([a, b, c]) => alive && setState({ a: a.doc, b: b.doc, diff: c.diff, changes: c.topology_changes, ma: a, mb: b }))
      .catch((e) => alive && setErr(e));
    return () => { alive = false; };
  }, [open, diagramId, from, to]);

  const { left, right, leftE, rightE } = useMemo(() => {
    const L: Record<string, Mark> = {}, R: Record<string, Mark> = {}, LE: Record<string, Mark> = {}, RE: Record<string, Mark> = {};
    if (state) {
      state.diff.nodes.removed.forEach((n) => (L[n.id] = 'removed'));
      state.diff.nodes.added.forEach((n) => (R[n.id] = 'added'));
      state.diff.nodes.moved.forEach((n) => { L[n.id] ??= 'moved'; R[n.id] ??= 'moved'; });
      state.diff.nodes.changed.forEach((n) => { L[n.id] = 'changed'; R[n.id] = 'changed'; });
      state.diff.edges.removed.forEach((e) => (LE[e.id] = 'removed'));
      state.diff.edges.added.forEach((e) => (RE[e.id] = 'added'));
    }
    return { left: L, right: R, leftE: LE, rightE: RE };
  }, [state]);
  const s = state?.diff.summary;
  return (
    <Dialog open={open} onClose={onClose} maxWidth="xl" fullWidth>
      <DialogTitle sx={{ display: 'flex', alignItems: 'center', gap: 2 }}>
        Compare versions
        <TextField select size="small" label="From (older)" value={from} onChange={(e) => setFrom(Number(e.target.value))} sx={{ minWidth: 130 }}>{versions.map((v) => <MenuItem key={v.version} value={v.version}>v{v.version} · {v.status}</MenuItem>)}</TextField>
        <TextField select size="small" label="To (newer)" value={to} onChange={(e) => setTo(Number(e.target.value))} sx={{ minWidth: 130 }}>{versions.map((v) => <MenuItem key={v.version} value={v.version}>v{v.version} · {v.status}</MenuItem>)}</TextField>
        <Box sx={{ flex: 1 }} />
        <IconButton onClick={onClose} aria-label="Close"><CloseIcon /></IconButton>
      </DialogTitle>
      <DialogContent>
        {from === to && <Typography color="text.secondary">Pick two different versions.</Typography>}
        {err != null && <ErrorState error={err} />}
        {from !== to && !state && !err && <LoadingState message="Comparing…" />}
        {state && s && (
          <>
            <Stack direction="row" spacing={1} flexWrap="wrap" useFlexGap sx={{ mb: 1.5 }}>
              <Chip size="small" label={`+${s.nodes_added} elements`} sx={{ bgcolor: COLORS.added, color: '#fff' }} />
              <Chip size="small" label={`−${s.nodes_removed} elements`} sx={{ bgcolor: COLORS.removed, color: '#fff' }} />
              <Chip size="small" label={`${s.nodes_changed} changed`} sx={{ bgcolor: COLORS.changed, color: '#000' }} />
              <Chip size="small" label={`${s.nodes_moved} moved`} sx={{ bgcolor: COLORS.moved, color: '#fff' }} />
              <Chip size="small" variant="outlined" label={`+${s.edges_added} / −${s.edges_removed} links`} />
              <Chip size="small" variant="outlined" label={`${state.changes.length} topology change(s)`} />
              {s.identical && <Chip size="small" color="success" label="Identical" />}
              {s.layout_only && <Chip size="small" label="Layout-only difference (no electrical change)" />}
            </Stack>
            <Box sx={{ display: 'flex', gap: 2, flexDirection: { xs: 'column', md: 'row' } }}>
              <Side doc={state.a} marks={left} edgeMarks={leftE} title={`v${from} · ${state.ma.author ?? ''} · ${new Date(state.ma.created_at).toLocaleString()}`} />
              <Side doc={state.b} marks={right} edgeMarks={rightE} title={`v${to} · ${state.mb.author ?? ''} · ${new Date(state.mb.created_at).toLocaleString()}`} />
            </Box>
            {state.changes.length > 0 && (
              <Box sx={{ mt: 2, color: theme.palette.text.primary }}>
                <Typography variant="subtitle2">Electrical changes between the versions</Typography>
                {state.changes.map((c, i) => (
                  <Typography key={i} variant="body2" sx={{ fontFamily: 'monospace', fontSize: 12 }}>
                    {c.op.replace('_', ' ')} · {c.asset_id ?? `${c.from_asset_id} → ${c.to_asset_id}`} {c.changes ? `· ${Object.keys(c.changes).join(', ')}` : ''}
                  </Typography>
                ))}
              </Box>
            )}
          </>
        )}
      </DialogContent>
    </Dialog>
  );
}
