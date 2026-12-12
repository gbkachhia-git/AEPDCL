import { Box, Button, MenuItem, Stack, TextField, Typography } from '@mui/material';
import L from 'leaflet';
import { useMemo, useState } from 'react';
import { GeoJSON } from 'react-leaflet';
import { Link as RouterLink } from 'react-router-dom';
import { DataClassBadge } from '@/components/DataClassBadge';
import { ErrorState } from '@/components/States';
import { BaseMap } from '@/components/map/BaseMap';
import { useApiQuery } from '@/hooks/useApi';
import { Caption, WindowBanner, fmtPct, useAnalyticsRange } from './analytics';
import type { GeoCollection, WindowInfo } from './types';

const LEGEND = [['Normal', '#2e9e5b'], ['Warning', '#e6c229'], ['Critical', '#d64545'], ['Unknown', '#8b95a1']] as const;

export function LossMapTab() {
  const range = useAnalyticsRange();
  const [level, setLevel] = useState('feeder');
  const r = useApiQuery<GeoCollection & { window: WindowInfo }>('/analytics/losses/geo', { ...range, level });
  const key = `${level}-${r.dataUpdatedAt}`;
  const style = useMemo(() => (f?: any) => ({ color: f?.properties?.color ?? '#8b95a1', weight: level === 'feeder' ? 4 : 2, opacity: 0.9, fillOpacity: 0.8 }), [level]);
  if (r.isError) return <ErrorState error={r.error} onRetry={() => r.refetch()} />;
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 1.5 }}>
      <Stack direction="row" spacing={1.5} sx={{ alignItems: 'center', flexWrap: 'wrap', rowGap: 1 }}>
        <TextField select size="small" label="Level" value={level} onChange={(e) => setLevel(e.target.value)} sx={{ width: 190 }}>
          <MenuItem value="feeder">Feeders (routes)</MenuItem><MenuItem value="dt">Distribution transformers</MenuItem><MenuItem value="substation">Substations</MenuItem>
        </TextField>
        <DataClassBadge dataClass="calculated" />
        {LEGEND.map(([n, c]) => <Stack key={n} direction="row" spacing={0.5} sx={{ alignItems: 'center' }}><Box sx={{ width: 12, height: 12, borderRadius: '50%', background: c }} /><Typography variant="caption">{n}</Typography></Stack>)}
        <Box sx={{ flex: 1 }} />
        <Button size="small" variant="outlined" component={RouterLink} to="/gis?layer=losses">Open in GIS</Button>
      </Stack>
      <WindowBanner window={r.data?.window} />
      <BaseMap height={540}>
        {r.data && (
          <GeoJSON key={key} data={r.data as any} style={style as any} pointToLayer={(f: any, latlng: any) => L.circleMarker(latlng, { radius: 6, ...style(f) })}
            onEachFeature={(f: any, layer: any) => {
              const p = f.properties;
              layer.bindTooltip(`<b>${p.name ?? p.asset_id}</b><br/>Total loss ${fmtPct(p.loss_pct)} · technical ${fmtPct(p.technical_pct)} · commercial ${fmtPct(p.commercial_pct)}<br/>${p.severity}`);
            }} />
        )}
      </BaseMap>
      <Caption>{r.data ? `${r.data.features.length} ${level}s drawn; colour = loss severity against the configured thresholds. Feeders without a stored route are shown at their reference point.` : 'Loading…'}</Caption>
    </Box>
  );
}
