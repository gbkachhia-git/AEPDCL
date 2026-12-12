/** Conversion between the stored SLD document (engine schema) and React Flow nodes/edges. */
import type { Edge, Node } from '@xyflow/react';
import { round2 } from './patch';
import type { SldDoc, SldEdge, SldNode } from './types';

export const EDGE_RENDER_TYPE = 'sld';

type FlowDoc = Pick<SldDoc, 'nodes' | 'edges'>;

export function docToFlow(doc: FlowDoc, previous?: Node[]): { nodes: Node[]; edges: Edge[] } {
  const prev = new Map((previous ?? []).map((n) => [n.id, n]));
  const nodes = doc.nodes.map((n) => {
    const old = prev.get(n.id);
    return {
      ...(old ?? {}),
      id: n.id,
      type: n.type,
      position: { x: n.position.x, y: n.position.y },
      width: n.width ?? undefined,
      height: n.height ?? undefined,
      rotation: n.rotation ?? 0,
      data: { ...n.data },
      selected: old?.selected ?? false,
      draggable: !n.data.stub,
    } as unknown as Node;
  });
  const edges = doc.edges.map(
    (e) =>
      ({
        id: e.id,
        source: e.source,
        target: e.target,
        sourceHandle: e.sourceHandle ?? undefined,
        targetHandle: e.targetHandle ?? undefined,
        type: EDGE_RENDER_TYPE,
        animated: false,
        data: { ...(e.data ?? {}) },
      }) as Edge,
  );
  return { nodes, edges };
}

export function flowToDoc(nodes: Node[], edges: Edge[]): FlowDoc {
  return {
    nodes: nodes.map((n) => {
      const w = (n.width ?? n.measured?.width) as number | undefined;
      const h = (n.height ?? n.measured?.height) as number | undefined;
      return {
        id: n.id,
        type: n.type as SldNode['type'],
        position: { x: round2(n.position.x), y: round2(n.position.y) },
        width: w != null ? round2(w) : null,
        height: h != null ? round2(h) : null,
        rotation: ((n as unknown as { rotation?: number }).rotation ?? 0) as number,
        data: (n.data ?? {}) as SldNode['data'],
      };
    }),
    edges: edges.map(
      (e) =>
        ({
          id: e.id,
          source: e.source,
          target: e.target,
          sourceHandle: e.sourceHandle ?? null,
          targetHandle: e.targetHandle ?? null,
          type: 'smoothstep',
          animated: false,
          data: (e.data ?? {}) as SldEdge['data'],
        }) as SldEdge,
    ),
  };
}
