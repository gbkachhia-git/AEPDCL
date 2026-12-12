import { useTheme } from '@mui/material';
import { BaseEdge, getSmoothStepPath, useInternalNode, type EdgeProps, type InternalNode } from '@xyflow/react';
import { memo } from 'react';
import { STATUS_COLORS } from '@/lib/status';
import { edgeLevel, levelColor } from './levels';
import { useSld } from './store';

/** Point where an edge attaches to a busbar: on the bar, directly in line with the element it serves (clamped to the bar). */
function onBar(node: InternalNode | undefined, handle: string | null | undefined, otherX: number, x: number, y: number) {
  if (!node || node.type !== 'busbar') return { x, y };
  const w = node.measured?.width ?? node.width ?? 200;
  const h = node.measured?.height ?? node.height ?? 14;
  const p = node.internals.positionAbsolute;
  return { x: Math.min(Math.max(otherX, p.x + 8), p.x + w - 8), y: handle === 'top' ? p.y : p.y + h };
}

function SldEdgeViewImpl({ id, source, target, sourceX, sourceY, targetX, targetY, sourcePosition, targetPosition, sourceHandleId, targetHandleId, selected, data }: EdgeProps) {
  const theme = useTheme();
  const sNode = useInternalNode(source);
  const tNode = useInternalNode(target);
  const level = useSld((s) => (s.overlayOn ? edgeLevel(s.live[source], s.live[target]) : undefined));
  const isNew = useSld((s) => s.newEdges.has(id));
  const a = onBar(sNode, sourceHandleId, targetX, sourceX, sourceY);
  const b = onBar(tNode, targetHandleId, sourceX, targetX, targetY);
  const [path] = getSmoothStepPath({ sourceX: a.x, sourceY: a.y, sourcePosition, targetX: b.x, targetY: b.y, targetPosition, borderRadius: 6 });
  const tie = !!(data as { normally_open?: boolean; connection_type?: string } | undefined)?.normally_open && (data as { connection_type?: string })?.connection_type === 'tie';
  const base = theme.palette.mode === 'dark' ? '#94a3b8' : '#475569';
  const stroke = isNew ? STATUS_COLORS.normal : levelColor(level, base);
  const dead = level === 'de_energised';
  return (
    <BaseEdge
      id={id}
      path={path}
      interactionWidth={18}
      style={{ stroke, strokeWidth: selected ? 3.6 : 2.1, strokeDasharray: dead || tie || isNew ? '7 5' : undefined, opacity: dead ? 0.8 : 1 }}
    />
  );
}

export const SldEdgeView = memo(SldEdgeViewImpl);
export const edgeTypes = { sld: SldEdgeView };
