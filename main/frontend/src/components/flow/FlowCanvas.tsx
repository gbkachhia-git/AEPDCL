import { Box } from '@mui/material';
import { Background, Controls, MiniMap, ReactFlow, ReactFlowProvider, type ReactFlowProps } from '@xyflow/react';
import '@xyflow/react/dist/style.css';
import { useUi } from '@/stores/ui';

type Props = ReactFlowProps & { height?: number | string; showMiniMap?: boolean };

/**
 * React Flow canvas wrapper for the SLD / topology editors: theme-aware colour mode, controls, minimap and a dotted
 * background. Slices pass nodes/edges/handlers straight through. Import from '@/components/flow/FlowCanvas'.
 */
export function FlowCanvas({ height = 560, showMiniMap = true, children, ...flow }: Props) {
  const mode = useUi((s) => s.mode);
  return (
    <ReactFlowProvider>
      <Box sx={{ height, width: '100%', border: 1, borderColor: 'divider', borderRadius: 1, overflow: 'hidden' }}>
        <ReactFlow colorMode={mode} fitView minZoom={0.05} maxZoom={4} proOptions={{ hideAttribution: true }} {...flow}>
          <Background gap={20} />
          <Controls />
          {showMiniMap && <MiniMap pannable zoomable />}
          {children}
        </ReactFlow>
      </Box>
    </ReactFlowProvider>
  );
}
