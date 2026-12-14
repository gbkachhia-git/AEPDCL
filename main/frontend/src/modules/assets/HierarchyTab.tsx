import { Box, Card, CardContent, Chip, CircularProgress, IconButton, Typography } from '@mui/material';
import ChevronRightIcon from '@mui/icons-material/ChevronRight';
import ExpandMoreIcon from '@mui/icons-material/ExpandMore';
import { useCallback, useEffect, useState } from 'react';
import { ErrorState, LoadingState, StatusChip, assetTypeIcon, assetTypeLabel } from '@/components';
import { api, errorMessage } from '@/lib/http';
import { useLevelLabels, levelLabel } from '@/lib/orgLevels';
import type { TreeNode } from './api';

const COUNT_LABELS: [string, string][] = [['substations', 'substations'], ['feeders', 'feeders'], ['power_transformers', 'PTRs'], ['distribution_transformers', 'DTs'], ['smart_meters', 'meters'], ['der', 'DER'], ['consumers', 'consumers']];

function Row({ node, depth, expanded, loading, onToggle, onSelect, selected, labels }: { node: TreeNode; depth: number; expanded: boolean; loading: boolean; onToggle: () => void; onSelect: () => void; selected: boolean; labels: Record<string, string> }) {
  const Icon = assetTypeIcon(node.type);
  const expandable = node.child_count > 0;
  return (
    <Box
      role="treeitem"
      aria-expanded={expandable ? expanded : undefined}
      aria-selected={selected}
      onClick={onSelect}
      sx={{ display: 'flex', alignItems: 'center', gap: 0.75, pl: depth * 2.25 + 0.5, pr: 1, py: 0.4, cursor: 'pointer', borderRadius: 1, bgcolor: selected ? 'action.selected' : undefined, '&:hover': { bgcolor: 'action.hover' } }}
    >
      <IconButton size="small" sx={{ visibility: expandable ? 'visible' : 'hidden' }} aria-label={expanded ? 'Collapse' : 'Expand'} onClick={(e) => { e.stopPropagation(); onToggle(); }}>
        {loading ? <CircularProgress size={14} /> : expanded ? <ExpandMoreIcon fontSize="small" /> : <ChevronRightIcon fontSize="small" />}
      </IconButton>
      {node.kind === 'asset' ? <Icon sx={{ fontSize: 16, color: 'text.secondary' }} /> : null}
      <Typography variant="body2" noWrap sx={{ flex: 1, fontWeight: node.kind === 'org' ? 600 : 400 }}>
        {node.kind === 'asset' && <span className="mono" style={{ opacity: 0.7 }}>{node.node_id} </span>}
        {node.label}
      </Typography>
      {node.kind === 'asset' && node.status && node.status !== 'in_service' && <StatusChip level="nocomms" label={node.status.replace('_', ' ')} />}
      {node.kind === 'org' && <Chip size="small" variant="outlined" label={levelLabel(node.type, labels)} sx={{ height: 18, fontSize: 11 }} />}
      {node.kind === 'org' && node.counts && <Typography variant="caption" color="text.secondary" className="mono" sx={{ display: { xs: 'none', md: 'block' } }}>{node.counts.substations ?? 0} SS · {node.counts.feeders ?? 0} fdr · {node.counts.distribution_transformers ?? 0} DT</Typography>}
    </Box>
  );
}

interface Props {
  onOpen: (id: string) => void;
}

/** DISCOM → Region → Zone → Circle → Division → Sub-division → Substation → equipment → feeder → DT → meters, lazily loaded with rolled-up counts. */
export function HierarchyTab({ onOpen }: Props) {
  const labels = useLevelLabels();
  const [roots, setRoots] = useState<TreeNode[] | null>(null);
  const [err, setErr] = useState<unknown>(null);
  const [open, setOpen] = useState<Record<string, boolean>>({});
  const [loading, setLoading] = useState<Record<string, boolean>>({});
  const [kids, setKids] = useState<Record<string, TreeNode[]>>({});
  const [sel, setSel] = useState<TreeNode | null>(null);

  useEffect(() => {
    api.get('/hierarchy/tree', { params: { depth: 1 } }).then((r) => {
      const nodes: TreeNode[] = r.data.nodes;
      setRoots(nodes);
      if (nodes[0]) {
        setSel(nodes[0]);
        if (nodes[0].children) {
          setKids({ [nodes[0].node_id]: nodes[0].children });
          setOpen({ [nodes[0].node_id]: true });
        }
      }
    }).catch(setErr);
  }, []);

  const toggle = useCallback(async (n: TreeNode) => {
    const id = n.node_id;
    if (open[id]) return setOpen((o) => ({ ...o, [id]: false }));
    if (!kids[id]) {
      setLoading((l) => ({ ...l, [id]: true }));
      try {
        const r = await api.get('/hierarchy/tree', { params: { root: id, depth: 1, limit: 300 } });
        const node: TreeNode | undefined = r.data.nodes?.[0];
        setKids((k) => ({ ...k, [id]: node?.children ?? [] }));
      } catch (e) {
        setErr(e);
        return;
      } finally {
        setLoading((l) => ({ ...l, [id]: false }));
      }
    }
    setOpen((o) => ({ ...o, [id]: true }));
  }, [open, kids]);

  const render = (n: TreeNode, depth: number): React.ReactNode => (
    <Box key={n.node_id}>
      <Row labels={labels} node={n} depth={depth} expanded={!!open[n.node_id]} loading={!!loading[n.node_id]} selected={sel?.node_id === n.node_id} onToggle={() => toggle(n)} onSelect={() => setSel(n)} />
      {open[n.node_id] && (kids[n.node_id] ?? []).map((c) => render(c, depth + 1))}
    </Box>
  );

  if (err) return <ErrorState error={errorMessage(err)} onRetry={() => window.location.reload()} />;
  if (!roots) return <LoadingState message="Loading hierarchy…" />;
  return (
    <Box sx={{ display: 'grid', gap: 2, gridTemplateColumns: { xs: '1fr', lg: '3fr 2fr' }, alignItems: 'start' }}>
      <Card><CardContent sx={{ maxHeight: 640, overflow: 'auto' }}><Box role="tree" aria-label="Network hierarchy">{roots.map((r) => render(r, 0))}</Box></CardContent></Card>
      <Card>
        <CardContent sx={{ display: 'flex', flexDirection: 'column', gap: 1.5 }}>
          {sel ? (
            <>
              <Box>
                <Typography variant="overline" color="text.secondary">{sel.kind === 'org' ? levelLabel(sel.type, labels) : assetTypeLabel(sel.type)}</Typography>
                <Typography variant="h6">{sel.label}</Typography>
                <Typography variant="caption" className="mono" color="text.secondary">{sel.node_id}</Typography>
              </Box>
              {sel.counts && (
                <Box sx={{ display: 'flex', gap: 1, flexWrap: 'wrap' }}>
                  {COUNT_LABELS.filter(([k]) => sel.counts![k]).map(([k, l]) => <Chip key={k} size="small" variant="outlined" label={`${sel.counts![k].toLocaleString()} ${l}`} />)}
                </Box>
              )}
              {sel.kind === 'asset' ? (
                <Box><Chip clickable color="primary" label="Open details, connectivity and maintenance" onClick={() => onOpen(sel.node_id)} /></Box>
              ) : (
                <Typography variant="body2" color="text.secondary">Expand the tree to move down the hierarchy; select an asset to manage it. Counts are rolled up from the asset registry.</Typography>
              )}
            </>
          ) : null}
        </CardContent>
      </Card>
    </Box>
  );
}
