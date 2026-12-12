import { Box, Paper, Tooltip, Typography } from '@mui/material';
import type { DragEvent } from 'react';
import { TYPE_LABEL, FALLBACK_SIZE } from './patch';
import { useSld } from './store';
import { SldSymbol } from './symbols';
import type { SldType } from './types';

export const DND_MIME = 'application/x-sld-node-type';

const GROUPS: { title: string; items: SldType[] }[] = [
  { title: 'Supply & busbars', items: ['grid_source', 'busbar', 'power_transformer'] },
  { title: 'Switchgear', items: ['circuit_breaker', 'isolator', 'switch'] },
  { title: 'Distribution', items: ['feeder', 'distribution_transformer', 'capacitor_bank', 'meter'] },
  { title: 'Generation & load', items: ['generator', 'solar_pv', 'battery', 'load'] },
];

/** Drag-and-drop component palette. Dropping on the canvas creates the element (undoable); drop it on a link to see "Insert on link". */
export function Palette() {
  const readOnly = useSld((s) => s.readOnly);
  const start = (e: DragEvent, t: SldType) => {
    e.dataTransfer.setData(DND_MIME, t);
    e.dataTransfer.effectAllowed = 'move';
  };
  return (
    <Paper variant="outlined" sx={{ p: 1, width: 168, flexShrink: 0, overflowY: 'auto', opacity: readOnly ? 0.5 : 1 }} aria-label="Component palette">
      <Typography variant="overline" color="text.secondary" sx={{ lineHeight: 1.4 }}>Components</Typography>
      {readOnly && <Typography variant="caption" color="text.secondary" display="block" sx={{ mb: 1 }}>Read-only (needs sld:edit)</Typography>}
      {GROUPS.map((g) => (
        <Box key={g.title} sx={{ mb: 1 }}>
          <Typography variant="caption" color="text.secondary" sx={{ fontWeight: 600 }}>{g.title}</Typography>
          <Box sx={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 0.75, mt: 0.5 }}>
            {g.items.map((t) => {
              const [w, h] = FALLBACK_SIZE[t];
              const k = Math.min(1, 38 / Math.max(w, h));
              return (
                <Tooltip key={t} title={`${TYPE_LABEL[t]} — drag onto the canvas`} describeChild>
                  <Box
                    draggable={!readOnly}
                    onDragStart={(e) => start(e, t)}
                    role="button"
                    aria-label={`Add ${TYPE_LABEL[t]}`}
                    sx={{ border: 1, borderColor: 'divider', borderRadius: 1, p: 0.5, cursor: readOnly ? 'not-allowed' : 'grab', textAlign: 'center', '&:hover': { borderColor: 'primary.main', bgcolor: 'action.hover' } }}
                  >
                    <Box sx={{ width: w * k, height: h * k, mx: 'auto', color: 'text.primary' }}>
                      <SldSymbol type={t} w={w} h={h} color="currentColor" />
                    </Box>
                    <Typography sx={{ fontSize: 10, lineHeight: 1.1, mt: 0.25 }}>{TYPE_LABEL[t].replace('Distribution transformer', 'Dist. transf.').replace('Power transformer', 'Power transf.')}</Typography>
                  </Box>
                </Tooltip>
              );
            })}
          </Box>
        </Box>
      ))}
    </Paper>
  );
}
