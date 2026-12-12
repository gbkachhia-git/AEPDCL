import ChevronRightIcon from '@mui/icons-material/ChevronRight';
import ExpandMoreIcon from '@mui/icons-material/ExpandMore';
import { Alert, Box, Chip, Collapse, IconButton, Stack, Typography } from '@mui/material';
import { useMemo, useState } from 'react';
import { AssetLink, assetTypeLabel } from '@/components/AssetLink';
import { EmptyState, LoadingState } from '@/components/States';
import { useApiQuery } from '@/hooks/useApi';

interface TNode {
  asset_id: string;
  asset_type: string;
  name: string;
  depth: number;
  parent: string | null;
  connection_type: string | null;
  state: string | null;
  blocked: boolean;
}
interface Traversal {
  nodes: TNode[];
  count_by_type: Record<string, number>;
  boundary: { at: string; toward: string | null; reason: string }[];
}
interface Impact extends Traversal {
  affected_consumers: number;
  affected_dts: string[];
  affected_meters: number;
}

function Tree({ nodes, rootId }: { nodes: TNode[]; rootId: string }) {
  const kids = useMemo(() => {
    const m = new Map<string, TNode[]>();
    for (const n of nodes) if (n.parent) m.set(n.parent, [...(m.get(n.parent) ?? []), n]);
    return m;
  }, [nodes]);
  const [open, setOpen] = useState<Set<string>>(() => new Set([rootId]));
  const toggle = (id: string) => setOpen((s) => {
    const n = new Set(s);
    if (n.has(id)) n.delete(id);
    else n.add(id);
    return n;
  });
  const row = (n: TNode, level: number): React.ReactNode => {
    const ch = kids.get(n.asset_id) ?? [];
    const isOpen = open.has(n.asset_id);
    return (
      <Box key={n.asset_id}>
        <Stack direction="row" alignItems="center" spacing={0.5} sx={{ pl: level * 2.5, py: 0.1 }}>
          {ch.length ? (
            <IconButton size="small" aria-label={isOpen ? 'Collapse' : 'Expand'} onClick={() => toggle(n.asset_id)} sx={{ p: 0.25 }}>
              {isOpen ? <ExpandMoreIcon fontSize="small" /> : <ChevronRightIcon fontSize="small" />}
            </IconButton>
          ) : (
            <Box sx={{ width: 26 }} />
          )}
          <AssetLink asset={n} />
          <Typography variant="caption" color="text.secondary">
            {assetTypeLabel(n.asset_type)} · {n.name}
          </Typography>
          {n.connection_type && n.connection_type !== 'feeds' && <Chip size="small" variant="outlined" label={n.connection_type} sx={{ height: 18, fontSize: 10 }} />}
          {n.blocked && <Chip size="small" color="warning" label="open" sx={{ height: 18, fontSize: 10 }} />}
          {ch.length > 0 && !isOpen && (
            <Typography variant="caption" color="text.disabled">
              ({ch.length})
            </Typography>
          )}
        </Stack>
        <Collapse in={isOpen} unmountOnExit>
          {ch.map((c) => row(c, level + 1))}
        </Collapse>
      </Box>
    );
  };
  const roots = nodes.filter((n) => n.depth === 1 || n.parent === rootId);
  return <>{roots.map((n) => row(n, 0))}</>;
}

export function ConnectivityTab({ assetId }: { assetId: string }) {
  const up = useApiQuery<Traversal>(`/assets/${encodeURIComponent(assetId)}/upstream`, undefined, { retry: false });
  const down = useApiQuery<Traversal>(`/assets/${encodeURIComponent(assetId)}/downstream`, undefined, { retry: false });
  const impact = useApiQuery<Impact>(`/assets/${encodeURIComponent(assetId)}/impact`, undefined, { retry: false });
  if (up.isLoading || down.isLoading) return <LoadingState message="Tracing connectivity…" />;
  const upNodes = (up.data?.nodes ?? []).filter((n) => n.depth > 0).sort((a, b) => a.depth - b.depth);
  const downNodes = (down.data?.nodes ?? []).filter((n) => n.depth > 0);
  const boundary = [...(up.data?.boundary ?? []), ...(down.data?.boundary ?? [])];
  return (
    <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', md: '1fr 1.4fr' }, gap: 3 }}>
      <Box>
        <Typography variant="subtitle2" sx={{ mb: 1 }}>
          Supply path (upstream)
        </Typography>
        {upNodes.length === 0 ? (
          <EmptyState title="This asset is a supply root" description="Nothing supplies it upstream." />
        ) : (
          <Stack spacing={0.25} data-testid="upstream-list">
            {upNodes.map((n) => (
              <Stack key={n.asset_id} direction="row" spacing={1} alignItems="center" sx={{ pl: Math.min(n.depth - 1, 8) * 1.5 }}>
                <Typography variant="caption" color="text.disabled" sx={{ width: 16 }}>
                  ↑
                </Typography>
                <AssetLink asset={n} />
                <Typography variant="caption" color="text.secondary">
                  {assetTypeLabel(n.asset_type)}
                </Typography>
                {n.blocked && <Chip size="small" color="warning" label="open" sx={{ height: 18, fontSize: 10 }} />}
              </Stack>
            ))}
          </Stack>
        )}
      </Box>
      <Box>
        <Stack direction="row" alignItems="center" spacing={1} sx={{ mb: 1 }} flexWrap="wrap" useFlexGap>
          <Typography variant="subtitle2">Downstream network</Typography>
          {Object.entries(down.data?.count_by_type ?? {}).map(([t, n]) => (
            <Chip key={t} size="small" variant="outlined" label={`${n} ${assetTypeLabel(t).toLowerCase()}`} />
          ))}
        </Stack>
        {impact.data && impact.data.affected_consumers > 0 && (
          <Alert severity="info" variant="outlined" sx={{ mb: 1 }}>
            Losing this asset would interrupt supply to <b>{impact.data.affected_consumers}</b> consumers and {impact.data.affected_dts.length} distribution transformers.
          </Alert>
        )}
        {downNodes.length === 0 ? <EmptyState title="Nothing downstream" /> : <Tree nodes={downNodes} rootId={assetId} />}
        {boundary.length > 0 && (
          <Box sx={{ mt: 2 }}>
            <Typography variant="subtitle2" sx={{ mb: 0.5 }}>
              Open points (supply boundary)
            </Typography>
            <Stack direction="row" spacing={0.75} flexWrap="wrap" useFlexGap>
              {boundary.map((b, i) => (
                <Chip key={`${b.at}-${i}`} size="small" color="warning" variant="outlined" label={`${b.at}${b.toward ? ` → ${b.toward}` : ''} (${b.reason.replace(/_/g, ' ')})`} />
              ))}
            </Stack>
          </Box>
        )}
      </Box>
    </Box>
  );
}
