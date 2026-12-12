import ExpandLessIcon from '@mui/icons-material/ExpandLess';
import ExpandMoreIcon from '@mui/icons-material/ExpandMore';
import { Box, IconButton, Paper, Stack, Typography } from '@mui/material';
import type { LayersResponse, LegendItem } from './api';
import { useGis } from './gisStore';
import { svgSymbol } from './mapStyle';

function Row({ item }: { item: LegendItem }) {
  return (
    <Stack direction="row" spacing={1} alignItems="center">
      <Box
        component="span"
        sx={{ width: 22, height: 0, borderTop: `4px ${item.dashed ? 'dashed' : 'solid'} ${item.color}`, flexShrink: 0, borderRadius: 2 }}
        aria-hidden
      />
      <Typography variant="caption">{item.label}</Typography>
    </Stack>
  );
}

const SYMBOLS: { shape: 'square' | 'diamond' | 'triangle' | 'battery' | 'bars'; label: string; open?: boolean }[] = [
  { shape: 'square', label: 'Substation / breaker' },
  { shape: 'diamond', label: 'Switch (closed)' },
  { shape: 'diamond', label: 'Switch (open)', open: true },
  { shape: 'bars', label: 'Isolator' },
  { shape: 'triangle', label: 'Solar / DER' },
  { shape: 'battery', label: 'Battery storage' },
];

export function Legend({ catalog, left }: { catalog: LayersResponse; left: number }) {
  const { legendOpen, setLegendOpen, colourBy, visible } = useGis();
  const colour = catalog.colour_by.find((c) => c.key === colourBy) ?? catalog.colour_by[0];
  const overlays = catalog.layers.filter((l) => l.kind === 'overlay' && visible[l.key] && l.key !== 'faults');
  return (
    <Paper elevation={4} sx={{ position: 'absolute', bottom: 12, left, zIndex: 1000, maxWidth: 270, borderRadius: 2, transition: 'left 150ms ease' }} aria-label="Map legend">
      <Stack direction="row" alignItems="center" sx={{ pl: 1.5, pr: 0.5 }}>
        <Typography variant="subtitle2" sx={{ flex: 1, py: 0.5 }}>
          Legend
        </Typography>
        <IconButton size="small" aria-label={legendOpen ? 'Collapse legend' : 'Expand legend'} onClick={() => setLegendOpen(!legendOpen)}>
          {legendOpen ? <ExpandMoreIcon fontSize="small" /> : <ExpandLessIcon fontSize="small" />}
        </IconButton>
      </Stack>
      {legendOpen && (
        <Box sx={{ px: 1.5, pb: 1.25, maxHeight: 360, overflowY: 'auto' }}>
          <Typography variant="overline" color="text.secondary">
            Assets · {colour?.label}
          </Typography>
          <Stack spacing={0.4}>{colour?.legend.map((i) => <Row key={i.label} item={i} />)}</Stack>
          {overlays.map((l) => (
            <Box key={l.key} sx={{ mt: 1 }}>
              <Typography variant="overline" color="text.secondary">
                {l.name}
              </Typography>
              <Stack spacing={0.4}>{l.legend.map((i) => <Row key={i.label} item={i} />)}</Stack>
            </Box>
          ))}
          <Typography variant="overline" color="text.secondary" sx={{ display: 'block', mt: 1 }}>
            Symbols
          </Typography>
          <Box sx={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 0.5 }}>
            {SYMBOLS.map((s) => (
              <Stack key={s.label} direction="row" spacing={0.75} alignItems="center">
                <span dangerouslySetInnerHTML={{ __html: svgSymbol(s.shape, '#8b95a1', 16, { open: s.open }) }} />
                <Typography variant="caption" noWrap>
                  {s.label}
                </Typography>
              </Stack>
            ))}
          </Box>
          <Typography variant="caption" color="text.secondary" component="div" sx={{ mt: 1 }}>
            Dashed line = de-energised. Colours follow the configured operating limits.
          </Typography>
        </Box>
      )}
    </Paper>
  );
}
