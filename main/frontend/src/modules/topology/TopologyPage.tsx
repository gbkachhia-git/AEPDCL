import { Handle, MarkerType, Position, type Edge, type Node, type NodeProps, type NodeTypes } from '@xyflow/react';
import { Alert, Box, Button, Chip, FormControl, FormControlLabel, InputLabel, MenuItem, Paper, Select, Stack, Switch, Tooltip, Typography } from '@mui/material';
import MapIcon from '@mui/icons-material/Map';
import { memo, useEffect, useMemo, useState } from 'react';
import { Link as RouterLink, useSearchParams } from 'react-router-dom';
import { AssetDetailPanel } from '@/components/asset/AssetDetailPanel';
import { assetTypeIcon, assetTypeLabel } from '@/components/AssetLink';
import { FlowCanvas } from '@/components/flow/FlowCanvas';
import { EmptyState, ErrorState, LoadingState } from '@/components/States';
import { useApiQuery } from '@/hooks/useApi';
import type { Paged } from '@/lib/http';
import type { TopologyEdge, TopologyNode, TopologyResponse } from '@/modules/gis/api';
import { CLASS_LABEL, FALLBACK_COLORS } from '@/modules/gis/mapStyle';

interface AssetRow {
  asset_id: string;
  name: string;
  substation_id?: string | null;
}

type NodeData = { n: TopologyNode; selected: boolean };

const TopoNode = memo(function TopoNode({ data }: NodeProps<Node<NodeData>>) {
  const { n, selected } = data;
  const Icon = assetTypeIcon(n.asset_type);
  const switchgear = n.position != null;
  const color = n.color || FALLBACK_COLORS[n.cls] || FALLBACK_COLORS.unknown;
  return (
    <Box
      sx={{
        width: switchgear ? 150 : 176,
        display: 'flex',
        alignItems: 'stretch',
        borderRadius: 1.5,
        overflow: 'hidden',
        bgcolor: 'background.paper',
        border: 2,
        borderColor: selected ? 'primary.main' : 'divider',
        borderStyle: n.ghost ? 'dashed' : 'solid',
        opacity: n.ghost ? 0.7 : 1,
        boxShadow: selected ? 4 : 1,
        cursor: 'pointer',
      }}
      aria-label={`${assetTypeLabel(n.asset_type)} ${n.id} ${CLASS_LABEL[n.cls] ?? n.cls}`}
    >
      <Handle type="target" position={Position.Left} style={{ background: color, width: 8, height: 8 }} />
      <Box sx={{ width: 8, bgcolor: color, flexShrink: 0 }} />
      <Box sx={{ px: 1, py: 0.5, minWidth: 0, flex: 1 }}>
        <Stack direction="row" spacing={0.75} alignItems="center">
          <Icon sx={{ fontSize: 15, color: 'text.secondary' }} />
          <Typography variant="caption" sx={{ fontFamily: 'JetBrains Mono, monospace', fontWeight: 600 }} noWrap>
            {n.id}
          </Typography>
        </Stack>
        <Typography variant="caption" color="text.secondary" component="div" noWrap>
          {n.position ? `${n.position.toUpperCase()}${n.ghost ? ' · other feeder' : ''}` : n.ghost ? `${n.name} · other feeder` : n.name}
        </Typography>
        {n.loading_pct != null && (
          <Typography variant="caption" sx={{ fontWeight: 700, color }}>
            {n.loading_pct.toFixed(0)} %{n.v_pu != null ? ` · ${n.v_pu.toFixed(3)} pu` : ''}
          </Typography>
        )}
      </Box>
      <Handle type="source" position={Position.Right} style={{ background: color, width: 8, height: 8 }} />
    </Box>
  );
});
const nodeTypes: NodeTypes = { topo: TopoNode };

function edgeStyle(e: TopologyEdge): Partial<Edge> {
  if (e.type === 'tie') {
    return { style: { stroke: e.state === 'open' ? '#f08a24' : '#2563eb', strokeWidth: 2.5, strokeDasharray: e.state === 'open' ? '7 6' : undefined }, label: e.state === 'open' ? 'tie (open)' : 'tie (closed)', labelStyle: { fontSize: 10 } };
  }
  if (e.state === 'open') return { style: { stroke: '#8b95a1', strokeWidth: 2, strokeDasharray: '6 6' }, label: 'open', labelStyle: { fontSize: 10 } };
  if (!e.energised) return { style: { stroke: FALLBACK_COLORS.de_energised, strokeWidth: 2, strokeDasharray: '4 4' } };
  return { style: { stroke: '#60a5fa', strokeWidth: e.type === 'feeds' ? 2.2 : 1.6 } };
}

export default function TopologyPage() {
  const [sp, setSp] = useSearchParams();
  const subs = useApiQuery<Paged<AssetRow>>('/assets', { type: 'substation', page_size: 100, sort: 'asset_id' }, { staleTime: 120_000 });
  const [sub, setSub] = useState<string>(sp.get('substation') ?? '');
  const [feeder, setFeeder] = useState<string>(sp.get('feeder') ?? '');
  const [meters, setMeters] = useState(false);
  const [sel, setSel] = useState<string | null>(null);

  useEffect(() => {
    if (!sub && subs.data?.items.length) setSub(subs.data.items[0].asset_id);
  }, [subs.data, sub]);
  const feeders = useApiQuery<Paged<AssetRow>>('/assets', { type: 'feeder', substation_id: sub, page_size: 100, sort: 'asset_id' }, { enabled: !!sub, staleTime: 60_000 });
  const scope = feeder || sub;
  const topo = useApiQuery<TopologyResponse>('/gis/topology', { scope, include_meters: meters }, { enabled: !!scope, refetchInterval: 8_000, retry: false, placeholderData: (p) => p });

  useEffect(() => {
    setSp((p) => {
      if (sub) p.set('substation', sub);
      if (feeder) p.set('feeder', feeder);
      else p.delete('feeder');
      return p;
    }, { replace: true });
  }, [sub, feeder, setSp]);

  const { nodes, edges } = useMemo(() => {
    const t = topo.data;
    if (!t) return { nodes: [] as Node<NodeData>[], edges: [] as Edge[] };
    const all = [...t.nodes, ...t.ghosts];
    const ids = new Set(all.map((n) => n.id));
    const nodes: Node<NodeData>[] = all.map((n) => ({ id: n.id, type: 'topo', position: { x: n.x, y: n.y }, data: { n, selected: sel === n.id }, draggable: false, connectable: false }));
    const edges: Edge[] = t.edges
      .filter((e) => ids.has(e.source) && ids.has(e.target))
      .map((e) => ({ id: e.id, source: e.source, target: e.target, type: 'smoothstep', markerEnd: { type: MarkerType.ArrowClosed, width: 14, height: 14 }, ...edgeStyle(e) }) as Edge);
    return { nodes, edges };
  }, [topo.data, sel]);

  const counts = topo.data?.counts ?? {};
  const nonNormal = (topo.data?.nodes ?? []).filter((n) => ['critical', 'high', 'warning', 'no_comms', 'de_energised'].includes(n.cls) && n.asset_type !== 'busbar');

  return (
    <Stack spacing={2}>
      <Paper variant="outlined" sx={{ p: 1.5 }}>
        <Stack direction={{ xs: 'column', md: 'row' }} spacing={1.5} alignItems={{ md: 'center' }}>
          <FormControl size="small" sx={{ minWidth: 220 }}>
            <InputLabel id="sub-l">Substation</InputLabel>
            <Select labelId="sub-l" label="Substation" value={sub} onChange={(e) => { setSub(e.target.value); setFeeder(''); setSel(null); }}>
              {(subs.data?.items ?? []).map((s) => (
                <MenuItem key={s.asset_id} value={s.asset_id}>
                  {s.asset_id} · {s.name.replace(/\(synthetic\)/i, '').trim()}
                </MenuItem>
              ))}
            </Select>
          </FormControl>
          <FormControl size="small" sx={{ minWidth: 200 }} disabled={!sub}>
            <InputLabel id="fdr-l">Feeder</InputLabel>
            <Select labelId="fdr-l" label="Feeder" value={feeder} displayEmpty onChange={(e) => { setFeeder(e.target.value); setSel(null); }}>
              <MenuItem value="">
                <em>Whole substation</em>
              </MenuItem>
              {(feeders.data?.items ?? []).map((f) => (
                <MenuItem key={f.asset_id} value={f.asset_id}>
                  {f.asset_id}
                </MenuItem>
              ))}
            </Select>
          </FormControl>
          <FormControlLabel control={<Switch size="small" checked={meters} onChange={(_, v) => setMeters(v)} />} label="Include smart meters" />
          <Box sx={{ flex: 1 }} />
          <Stack direction="row" spacing={0.75} flexWrap="wrap" useFlexGap>
            {Object.entries(counts).map(([t, n]) => (
              <Chip key={t} size="small" variant="outlined" label={`${n} ${assetTypeLabel(t).toLowerCase()}`} />
            ))}
          </Stack>
          {scope && (
            <Button size="small" variant="outlined" component={RouterLink} to={`/gis?select=${encodeURIComponent(scope)}`} startIcon={<MapIcon />}>
              Show on map
            </Button>
          )}
        </Stack>
      </Paper>

      {topo.data?.truncated && <Alert severity="warning">The graph was truncated at 900 nodes — pick a single feeder for the full picture.</Alert>}
      {nonNormal.length > 0 && (
        <Alert severity={nonNormal.some((n) => n.cls === 'critical' || n.cls === 'de_energised') ? 'error' : 'warning'} variant="outlined">
          {nonNormal.length} asset{nonNormal.length > 1 ? 's' : ''} need attention in this scope:{' '}
          {nonNormal.slice(0, 6).map((n, i) => (
            <Box component="span" key={n.id}>
              {i > 0 ? ', ' : ''}
              <b>{n.id}</b> ({CLASS_LABEL[n.cls]})
            </Box>
          ))}
          {nonNormal.length > 6 ? ` and ${nonNormal.length - 6} more` : ''}
        </Alert>
      )}

      <Box sx={{ position: 'relative' }}>
        {!scope || (topo.isLoading && !topo.data) ? (
          <LoadingState message="Loading topology…" minHeight={400} />
        ) : topo.isError && !topo.data ? (
          <ErrorState error={topo.error} title="Could not load the topology" onRetry={() => topo.refetch()} />
        ) : nodes.length === 0 ? (
          <EmptyState title="No network assets in this scope" description="Sync the GIS / asset systems from the Integration Hub first." />
        ) : (
          <FlowCanvas
            key={`${scope}|${meters}`}
            height={Math.max(480, (typeof window === "undefined" ? 800 : window.innerHeight) - 330)}
            nodes={nodes}
            edges={edges}
            nodeTypes={nodeTypes}
            nodesDraggable={false}
            nodesConnectable={false}
            elementsSelectable
            onNodeClick={(_, n) => setSel(n.id)}
            onPaneClick={() => setSel(null)}
            minZoom={0.15}
          />
        )}
        {sel && (
          <Paper elevation={8} sx={{ position: 'absolute', top: 8, right: 8, bottom: 8, width: 400, zIndex: 10, overflowY: 'auto', borderRadius: 2 }} role="complementary" aria-label="Asset details">
            <AssetDetailPanel assetId={sel} onClose={() => setSel(null)} onNavigate={(id) => setSel(id)} />
          </Paper>
        )}
        <Stack direction="row" spacing={2} flexWrap="wrap" useFlexGap sx={{ mt: 1 }}>
          <LegendLine color="#60a5fa" label="Energised, closed" />
          <LegendLine color={FALLBACK_COLORS.de_energised} label="De-energised" dashed />
          <LegendLine color="#8b95a1" label="Open point" dashed />
          <LegendLine color="#f08a24" label="Tie (normally open)" dashed />
          <Tooltip title="Node colour = overall status class (loading / voltage / communication / supply), as on the map.">
            <Typography variant="caption" color="text.secondary">
              Node colour = status class
            </Typography>
          </Tooltip>
        </Stack>
      </Box>
    </Stack>
  );
}

function LegendLine({ color, label, dashed }: { color: string; label: string; dashed?: boolean }) {
  return (
    <Stack direction="row" spacing={0.75} alignItems="center">
      <Box sx={{ width: 26, borderTop: `3px ${dashed ? 'dashed' : 'solid'} ${color}` }} aria-hidden />
      <Typography variant="caption">{label}</Typography>
    </Stack>
  );
}
