import { Box, Button, Card, CardContent, MenuItem, Stack, TextField, Typography } from '@mui/material';
import { useState } from 'react';
import { Link as RouterLink } from 'react-router-dom';
import { AssetLink } from '@/components/AssetLink';
import { DataClassBadge } from '@/components/DataClassBadge';
import { EmptyState, ErrorState } from '@/components/States';
import { useApiQuery } from '@/hooks/useApi';
import { SevChip, WindowBanner, fmtKwh, fmtPct, useAnalyticsRange } from './analytics';
import type { Hotspot, WindowInfo } from './types';

export function HotspotsTab() {
  const range = useAnalyticsRange();
  const [level, setLevel] = useState('feeder');
  const [minSev, setMinSev] = useState('warning');
  const r = useApiQuery<{ items: Hotspot[]; window: WindowInfo }>('/analytics/losses/hotspots', { ...range, level, min_severity: minSev, top_n: 12 });
  if (r.isError) return <ErrorState error={r.error} onRetry={() => r.refetch()} />;
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
      <Stack direction="row" spacing={1.5} sx={{ alignItems: 'center', flexWrap: 'wrap', rowGap: 1 }}>
        <TextField select size="small" label="Level" value={level} onChange={(e) => setLevel(e.target.value)} sx={{ width: 190 }}>
          <MenuItem value="feeder">Feeders</MenuItem><MenuItem value="dt">Distribution transformers</MenuItem><MenuItem value="substation">Substations</MenuItem>
        </TextField>
        <TextField select size="small" label="Minimum severity" value={minSev} onChange={(e) => setMinSev(e.target.value)} sx={{ width: 170 }}>
          <MenuItem value="warning">Warning and above</MenuItem><MenuItem value="critical">Critical only</MenuItem>
        </TextField>
        <DataClassBadge dataClass="calculated" />
      </Stack>
      <WindowBanner window={r.data?.window} />
      <Typography variant="body2" color="text.secondary">Ranked by excess loss above the warning threshold, weighted by severity (priority score). Each card states the evidence and the first checks to make.</Typography>
      {!r.isLoading && (r.data?.items.length ?? 0) === 0 && <EmptyState title="No hotspots" description="Nothing exceeds the warning threshold at this level in the selected window." />}
      <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', lg: 'repeat(2, 1fr)' }, gap: 1.5 }}>
        {(r.data?.items ?? []).map((h) => (
          <Card key={h.id} variant="outlined"><CardContent sx={{ display: 'flex', flexDirection: 'column', gap: 1 }}>
            <Stack direction="row" spacing={1} sx={{ alignItems: 'center' }}>
              <Typography variant="overline" color="text.secondary">#{h.rank}</Typography><AssetLink asset={{ asset_id: h.id, asset_type: h.level === 'dt' ? 'distribution_transformer' : h.level, name: h.name }} showName />
              <Box sx={{ flex: 1 }} /><SevChip severity={h.severity} />
            </Stack>
            <Typography variant="h6">{fmtPct(h.loss_pct)} <Typography component="span" variant="caption" color="text.secondary">total loss · {fmtKwh(h.loss_kwh)} · technical {fmtPct(h.technical_pct)} · commercial {fmtPct(h.commercial_pct)}</Typography></Typography>
            <Typography variant="body2">{h.evidence}</Typography>
            <Typography variant="caption" color="text.secondary"><b>Suspected cause:</b> {h.suspected_cause}. <b>Recommended checks:</b> {h.recommended_checks}</Typography>
            <Stack direction="row" spacing={1}><Button size="small" variant="outlined" component={RouterLink} to={h.gis_link}>Show on map</Button></Stack>
          </CardContent></Card>
        ))}
      </Box>
    </Box>
  );
}
