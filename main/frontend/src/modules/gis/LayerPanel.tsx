import ChevronLeftIcon from '@mui/icons-material/ChevronLeft';
import LayersIcon from '@mui/icons-material/Layers';
import {
  Box,
  Chip,
  Divider,
  FormControl,
  IconButton,
  InputLabel,
  MenuItem,
  Paper,
  Select,
  Slider,
  Stack,
  Switch,
  Tooltip,
  Typography,
} from '@mui/material';
import { useMemo } from 'react';
import type { LayerDef, LayersResponse, Metric } from './api';
import { useGis } from './gisStore';

const GROUP_ORDER = ['Assets', 'DER', 'Analysis', 'Operations'];

interface Props {
  catalog: LayersResponse;
  zoom: number;
  /** key → [feature count shown, fetching] from the renderers (for the per-layer badge) */
  shown: Record<string, { n: number; busy: boolean; note?: string }>;
}

export function LayerPanel({ catalog, zoom, shown }: Props) {
  const { visible, toggleLayer, setGroupVisible, opacity, setOpacity, colourBy, setColourBy, layerPanelOpen, setLayerPanelOpen } = useGis();
  const groups = useMemo(() => {
    const m = new Map<string, LayerDef[]>();
    for (const l of [...catalog.layers].sort((a, b) => a.order - b.order)) m.set(l.group, [...(m.get(l.group) ?? []), l]);
    return GROUP_ORDER.filter((g) => m.has(g)).map((g) => [g, m.get(g)!] as const);
  }, [catalog.layers]);

  if (!layerPanelOpen) {
    return (
      <Tooltip title="Layers & colouring" placement="right">
        <Paper elevation={4} sx={{ position: 'absolute', top: 12, left: 12, zIndex: 1000 }}>
          <IconButton aria-label="Open layers panel" onClick={() => setLayerPanelOpen(true)}>
            <LayersIcon />
          </IconButton>
        </Paper>
      </Tooltip>
    );
  }

  return (
    <Paper
      elevation={6}
      aria-label="Map layers"
      sx={{ position: 'absolute', top: 12, left: 12, bottom: 12, width: 300, zIndex: 1000, display: 'flex', flexDirection: 'column', overflow: 'hidden', borderRadius: 2 }}
    >
      <Stack direction="row" alignItems="center" sx={{ px: 1.5, py: 1 }} spacing={1}>
        <LayersIcon fontSize="small" color="primary" />
        <Typography variant="subtitle2" sx={{ flex: 1 }}>
          Layers
        </Typography>
        <IconButton size="small" aria-label="Collapse layers panel" onClick={() => setLayerPanelOpen(false)}>
          <ChevronLeftIcon />
        </IconButton>
      </Stack>
      <Divider />
      <Box sx={{ px: 1.5, pt: 1.5 }}>
        <FormControl size="small" fullWidth>
          <InputLabel id="colour-by-label">Colour assets by</InputLabel>
          <Select labelId="colour-by-label" label="Colour assets by" value={colourBy} onChange={(e) => setColourBy(e.target.value as Metric)}>
            {catalog.colour_by.map((o) => (
              <MenuItem key={o.key} value={o.key}>
                {o.label}
              </MenuItem>
            ))}
          </Select>
        </FormControl>
        <Typography variant="caption" color="text.secondary" component="div" sx={{ mt: 1 }}>
          Opacity
        </Typography>
        <Slider size="small" min={0.2} max={1} step={0.05} value={opacity} onChange={(_, v) => setOpacity(v as number)} aria-label="Layer opacity" />
      </Box>
      <Box sx={{ flex: 1, overflowY: 'auto', px: 1.5, pb: 1.5 }}>
        {groups.map(([group, layers]) => {
          const keys = layers.map((l) => l.key);
          const allOn = keys.every((k) => visible[k]);
          return (
            <Box key={group} sx={{ mt: 1.5 }}>
              <Stack direction="row" alignItems="center">
                <Typography variant="overline" color="text.secondary" sx={{ flex: 1, lineHeight: 2 }}>
                  {group}
                </Typography>
                <Typography variant="caption" color="primary" sx={{ cursor: 'pointer' }} role="button" tabIndex={0} onClick={() => setGroupVisible(keys, !allOn)} onKeyDown={(e) => (e.key === 'Enter' || e.key === ' ') && setGroupVisible(keys, !allOn)}>
                  {allOn ? 'hide all' : 'show all'}
                </Typography>
              </Stack>
              {layers.map((l) => {
                const on = !!visible[l.key];
                const s = shown[l.key];
                const hiddenByZoom = on && zoom < l.min_zoom;
                return (
                  <Tooltip key={l.key} title={l.availability_note ? `${l.description} — ${l.availability_note}` : l.description} placement="right" enterDelay={500}>
                    <Stack direction="row" alignItems="center" sx={{ py: 0.1 }}>
                      <Switch size="small" checked={on} onChange={() => toggleLayer(l.key)} inputProps={{ 'aria-label': `Toggle ${l.name}` }} />
                      <Typography variant="body2" sx={{ flex: 1, opacity: on ? 1 : 0.7 }}>
                        {l.name}
                      </Typography>
                      {hiddenByZoom ? (
                        <Chip size="small" variant="outlined" label={`zoom ≥ ${l.min_zoom}`} sx={{ height: 20, fontSize: 11 }} />
                      ) : (
                        on &&
                        s && (
                          <Chip
                            size="small"
                            label={s.n}
                            color={s.busy ? 'default' : 'primary'}
                            variant="outlined"
                            sx={{ height: 20, fontSize: 11, minWidth: 28, opacity: s.busy ? 0.6 : 1 }}
                            aria-label={`${s.n} features shown`}
                          />
                        )
                      )}
                      {!on && l.feature_count != null && (
                        <Typography variant="caption" color="text.disabled" sx={{ pl: 0.5 }}>
                          {l.feature_count}
                        </Typography>
                      )}
                    </Stack>
                  </Tooltip>
                );
              })}
            </Box>
          );
        })}
      </Box>
    </Paper>
  );
}
