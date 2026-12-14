import ChevronLeftIcon from '@mui/icons-material/ChevronLeft';
import ExtensionIcon from '@mui/icons-material/Extension';
import { Box, IconButton, Paper, Tooltip, Typography } from '@mui/material';
import { useState, type DragEvent } from 'react';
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
  // laptop-width screens: start collapsed to a narrow rail so the diagram keeps its room (one click opens the palette)
  const [open, setOpen] = useState(() => typeof window === 'undefined' || window.innerWidth >= 1500);
  const start = (e: DragEvent, t: SldType) => {
    e.dataTransfer.setData(DND_MIME, t);
    e.dataTransfer.effectAllowed = 'move';
  };
  if (!open) {
    return (
      <Paper variant="outlined" sx={{ p: 0.5, width: 40, flexShrink: 0, opacity: readOnly ? 0.5 : 1, textAlign: 'center' }} aria-label="Component palette (collapsed)">
        <Tooltip title="Show component palette (drag components onto the diagram)">
          <IconButton size="small" aria-label="Show component palette" onClick={() => setOpen(true)}><ExtensionIcon fontSize="small" /></IconButton>
        </Tooltip>
      </Paper>
    );
  }
  return (
    <Paper variant="outlined" sx={{ p: 1, width: 168, flexShrink: 0, overflowY: 'auto', opacity: readOnly ? 0.5 : 1 }} aria-label="Component palette">
      <Box sx={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
        <Typography variant="overline" color="text.secondary" sx={{ lineHeight: 1.4 }}>Components</Typography>
        <Tooltip title="Hide palette"><IconButton size="small" aria-label="Hide component palette" onClick={() => setOpen(false)}><ChevronLeftIcon fontSize="small" /></IconButton></Tooltip>
      </Box>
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
