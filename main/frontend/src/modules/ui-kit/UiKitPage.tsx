import { Alert, Box, Button, Card, CardContent, CardHeader, Grid, Stack, Typography } from '@mui/material';
import BoltIcon from '@mui/icons-material/Bolt';
import SpeedIcon from '@mui/icons-material/Speed';
import { useMemo, useState } from 'react';
import { CircleMarker, Polyline, Tooltip as MapTooltip } from 'react-leaflet';
import type { GridColDef } from '@mui/x-data-grid';
import { AssetLink } from '@/components/AssetLink';
import { ConfirmDialog } from '@/components/ConfirmDialog';
import { DataClassBadge, type DataClass } from '@/components/DataClassBadge';
import { DataGrid } from '@/components/DataGrid';
import { EChart } from '@/components/EChart';
import { FlowCanvas } from '@/components/flow/FlowCanvas';
import { JsonViewer } from '@/components/JsonViewer';
import { BaseMap } from '@/components/map/BaseMap';
import { EmptyState, ErrorState, LoadingState } from '@/components/States';
import { StatCard } from '@/components/StatCard';
import { StatusChip } from '@/components/StatusChip';
import { TimeRangePicker } from '@/components/TimeRangePicker';
import { useThresholds } from '@/hooks/useThresholds';
import { STATUS_COLORS, type StatusLevel } from '@/lib/status';
import { timeRangeParams, useTimeRange } from '@/stores/timeRange';

// ---- SAMPLE DATA: illustrative only, never presented as grid data ----------------------------------------------------
const SAMPLE_ROWS = Array.from({ length: 57 }, (_, i) => ({
  id: i + 1,
  asset_id: `SAMPLE-${String(i + 1).padStart(3, '0')}`,
  loading_pct: 40 + ((i * 17) % 75),
}));

const COLS: GridColDef<(typeof SAMPLE_ROWS)[number]>[] = [
  { field: 'asset_id', headerName: 'Asset', flex: 1, renderCell: (p) => <AssetLink asset={p.value as string} /> },
  { field: 'loading_pct', headerName: 'Loading %', width: 140, type: 'number' },
];

const Section = ({ title, children }: { title: string; children: React.ReactNode }) => (
  <Card>
    <CardHeader title={title} titleTypographyProps={{ variant: 'subtitle1' }} />
    <CardContent sx={{ pt: 0 }}>{children}</CardContent>
  </Card>
);

export default function UiKitPage() {
  const [confirm, setConfirm] = useState(false);
  const [page, setPage] = useState(0);
  const [pageSize, setPageSize] = useState(10);
  const [sort, setSort] = useState<{ field: string; dir: 'asc' | 'desc' } | null>(null);
  const tr = useTimeRange();
  const { thresholds, color, classify } = useThresholds();

  const rows = useMemo(() => {
    const sorted = [...SAMPLE_ROWS];
    if (sort) sorted.sort((a: any, b: any) => (sort.dir === 'asc' ? 1 : -1) * (a[sort.field] > b[sort.field] ? 1 : -1));
    return sorted.slice(page * pageSize, page * pageSize + pageSize);
  }, [page, pageSize, sort]);

  const option = useMemo(
    () => ({
      grid: { left: 40, right: 16, top: 24, bottom: 28 },
      tooltip: { trigger: 'axis' },
      xAxis: { type: 'category', data: Array.from({ length: 24 }, (_, h) => `${h}:00`) },
      yAxis: { type: 'value', name: '%', max: 120 },
      series: [
        {
          type: 'line',
          smooth: true,
          name: 'Sample loading',
          data: Array.from({ length: 24 }, (_, h) => Math.round(55 + 40 * Math.sin(((h - 6) / 24) * 2 * Math.PI))),
          markLine: { symbol: 'none', data: [{ yAxis: thresholds.loading.highMax, lineStyle: { color: STATUS_COLORS.critical } }], label: { formatter: 'overload' } },
        },
      ],
    }),
    [thresholds.loading.highMax],
  );

  const levels: StatusLevel[] = ['normal', 'warning', 'high', 'critical', 'nocomms', 'deenergised'];
  const dataClasses: DataClass[] = ['measured', 'calculated', 'forecast', 'ai_inferred', 'simulator'];

  return (
    // NOTE: not <Stack>: Stack zeroes the negative margins of child <Grid container>, causing horizontal overflow.
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
      <Alert severity="info">Component gallery (development builds only). All values here are sample data for visual verification.</Alert>
      <Grid container spacing={2}>
        <Grid item xs={12} md={4}>
          <StatCard label="Active demand" value="42.7" unit="MW" caption="sample value" icon={BoltIcon} dataClass="measured" trend={{ delta: 3.2, unit: '%', goodWhen: 'down' }} />
        </Grid>
        <Grid item xs={12} md={4}>
          <StatCard label="Overloaded transformers" value={3} status="critical" to="/system" icon={SpeedIcon} caption="clickable — drills down to /system" />
        </Grid>
        <Grid item xs={12} md={4}>
          <StatCard label="No data yet" value={null} caption="renders an em dash, never a fake zero" />
        </Grid>
      </Grid>

      <Section title="Status chips & data-class badges">
        <Stack direction="row" spacing={1} useFlexGap flexWrap="wrap" sx={{ mb: 1.5 }}>
          {levels.map((l) => (
            <StatusChip key={l} level={l} />
          ))}
          <StatusChip severity="critical" />
          <StatusChip severity="medium" />
        </Stack>
        <Stack direction="row" spacing={1} useFlexGap flexWrap="wrap">
          {dataClasses.map((d) => (
            <DataClassBadge key={d} dataClass={d} />
          ))}
          <DataClassBadge dataClass="measured" origin="simulator" />
        </Stack>
        <Typography variant="body2" sx={{ mt: 1.5 }} className="mono">
          loading 85% → {classify.loading(85)} ({color.loading(85)}) · loading 101% → {classify.loading(101)} · voltage 0.93 pu → {classify.voltage(0.93)} · frequency 49.4 Hz → {classify.frequency(49.4)}
        </Typography>
      </Section>

      <Section title="Time-range picker (global store)">
        <Stack direction="row" spacing={2} alignItems="center" flexWrap="wrap" useFlexGap>
          <TimeRangePicker />
          <TimeRangePicker variant="chips" />
        </Stack>
        <Typography variant="body2" className="mono" sx={{ mt: 1.5 }}>
          query params: {JSON.stringify(timeRangeParams(tr))}
        </Typography>
      </Section>

      <Section title="ECharts (theme-aware) — sample series">
        <EChart option={option} height={260} ariaLabel="Sample loading chart" />
      </Section>

      <Section title="Server-style DataGrid (controlled, sample rows)">
        <DataGrid
          columns={COLS}
          rows={rows}
          rowCount={SAMPLE_ROWS.length}
          page={page}
          pageSize={pageSize}
          onPageChange={setPage}
          onPageSizeChange={(s) => {
            setPageSize(s);
            setPage(0);
          }}
          sort={sort}
          onSortChange={setSort}
          height={470}
        />
      </Section>

      <Grid container spacing={2}>
        <Grid item xs={12} lg={6}>
          <Section title="Leaflet BaseMap (tiles from VITE_TILE_URL)">
            <BaseMap height={340} zoom={11}>
              <Polyline positions={[[23.0, 72.5], [23.05, 72.6], [23.1, 72.66]]} pathOptions={{ color: STATUS_COLORS.high, weight: 4 }} />
              <CircleMarker center={[23.05, 72.6]} radius={9} pathOptions={{ color: STATUS_COLORS.critical, fillOpacity: 0.8 }}>
                <MapTooltip>Sample marker</MapTooltip>
              </CircleMarker>
            </BaseMap>
          </Section>
        </Grid>
        <Grid item xs={12} lg={6}>
          <Section title="React Flow canvas">
            <FlowCanvas
              height={340}
              nodes={[
                { id: 'a', position: { x: 0, y: 0 }, data: { label: 'Bus A' } },
                { id: 'b', position: { x: 200, y: 80 }, data: { label: 'Feeder' } },
              ]}
              edges={[{ id: 'e', source: 'a', target: 'b' }]}
            />
          </Section>
        </Grid>
      </Grid>

      <Section title="States, dialogs, JSON">
        <Grid container spacing={2}>
          <Grid item xs={12} md={4}>
            <LoadingState message="Loading sample…" />
          </Grid>
          <Grid item xs={12} md={4}>
            <EmptyState title="No alerts" description="Nothing matches the current filters." />
          </Grid>
          <Grid item xs={12} md={4}>
            <ErrorState error={new Error('Sample error message')} onRetry={() => undefined} />
          </Grid>
        </Grid>
        <Box sx={{ mt: 2, display: 'flex', gap: 2, alignItems: 'flex-start', flexWrap: 'wrap' }}>
          <Button variant="outlined" color="error" onClick={() => setConfirm(true)}>
            Open confirm dialog
          </Button>
          <Box sx={{ flex: 1, minWidth: 280 }}>
            <JsonViewer data={{ asset_id: 'SAMPLE-001', values: { p_kw: 1250.5, pf: 0.96 }, tags: ['a', 'b'], note: null }} defaultExpandDepth={2} />
          </Box>
        </Box>
      </Section>

      <ConfirmDialog open={confirm} onClose={() => setConfirm(false)} title="Delete sample asset?" message="Type the asset id to confirm." danger requireText="SAMPLE-001" confirmLabel="Delete" onConfirm={() => undefined} />
    </Box>
  );
}
