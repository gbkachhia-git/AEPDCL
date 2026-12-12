import MapIcon from '@mui/icons-material/Map';
import { Box, Button, Chip, Paper, Stack, Tab, Tabs, Typography } from '@mui/material';
import type { GridColDef } from '@mui/x-data-grid';
import { useMemo } from 'react';
import { Link as RouterLink, useParams, useSearchParams } from 'react-router-dom';
import { AssetDetailPanel } from '@/components/asset/AssetDetailPanel';
import { assetTypeIcon, assetTypeLabel } from '@/components/AssetLink';
import { ServerDataGrid } from '@/components/DataGrid';
import { ErrorState, LoadingState } from '@/components/States';
import { useApiQuery } from '@/hooks/useApi';
import { CLASS_LABEL, FALLBACK_COLORS } from '@/modules/gis/mapStyle';
import type { PanelData } from '@/modules/gis/api';
import { useBreadcrumbLabel } from '@/stores/breadcrumbs';
import { ConnectivityTab } from './ConnectivityTab';
import { MaintenanceTab } from './MaintenanceTab';
import { HistoryTab, LiveRmsTab } from './TelemetryTabs';

const TABS = [
  { key: 'overview', label: 'Overview' },
  { key: 'rms', label: 'Live RMS' },
  { key: 'history', label: 'History' },
  { key: 'connectivity', label: 'Connectivity' },
  { key: 'maintenance', label: 'Maintenance' },
  { key: 'audit', label: 'Audit trail' },
] as const;

interface HistRow {
  id: number;
  ts: string;
  actor_name: string | null;
  action: string;
  note: string | null;
  before: unknown;
  after: unknown;
}

const histColumns: GridColDef<HistRow>[] = [
  { field: 'ts', headerName: 'When', width: 180, valueFormatter: (v: string) => (v ? new Date(v).toLocaleString() : '') },
  { field: 'actor_name', headerName: 'Who', width: 140 },
  { field: 'action', headerName: 'Action', width: 160 },
  { field: 'note', headerName: 'Note', flex: 1, minWidth: 220 },
  {
    field: 'after',
    headerName: 'Changed fields',
    flex: 1,
    minWidth: 220,
    sortable: false,
    valueGetter: (_v, row) => (row.after && typeof row.after === 'object' ? Object.keys(row.after as object).join(', ') : ''),
  },
];

/** Full-page asset view: `/assets/:assetId`. */
export default function AssetPage() {
  const { assetId = '' } = useParams();
  const [sp, setSp] = useSearchParams();
  const tab = (sp.get('tab') as (typeof TABS)[number]['key']) || 'overview';
  const panel = useApiQuery<PanelData>(`/gis/asset/${encodeURIComponent(assetId)}/panel`, undefined, { refetchInterval: 10_000, retry: false });
  const d = panel.data;
  useBreadcrumbLabel(d ? `${d.asset_id} · ${d.name}` : assetId);
  const telId = d?.live?.source_asset_id ?? assetId;
  const present = useMemo(() => Object.entries(d?.live?.values ?? {}).filter(([, v]) => typeof v === 'number').map(([k]) => k), [d?.live?.values]);

  if (panel.isLoading) return <LoadingState message="Loading asset…" minHeight={300} />;
  if (panel.isError || !d) return <ErrorState error={panel.error} title={`Could not load ${assetId}`} onRetry={() => panel.refetch()} />;

  const Icon = assetTypeIcon(d.asset_type);
  const snap = d.status_snapshot;
  const color = snap.color || FALLBACK_COLORS[snap.cls] || FALLBACK_COLORS.unknown;
  return (
    <Stack spacing={2}>
      <Paper variant="outlined" sx={{ p: 2 }}>
        <Stack direction={{ xs: 'column', sm: 'row' }} spacing={2} alignItems={{ sm: 'center' }}>
          <Box sx={{ width: 52, height: 52, borderRadius: 2, bgcolor: color, color: '#fff', display: 'grid', placeItems: 'center', flexShrink: 0 }} aria-hidden>
            <Icon fontSize="large" />
          </Box>
          <Box sx={{ flex: 1, minWidth: 0 }}>
            <Typography variant="h5" sx={{ fontWeight: 700 }}>
              {d.name}
            </Typography>
            <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap" useFlexGap sx={{ mt: 0.5 }}>
              <Typography variant="body2" sx={{ fontFamily: 'JetBrains Mono, monospace' }}>
                {d.asset_id}
              </Typography>
              <Chip size="small" variant="outlined" label={assetTypeLabel(d.asset_type)} />
              <Chip size="small" label={CLASS_LABEL[snap.cls] ?? snap.cls} sx={{ bgcolor: color, color: snap.cls === 'warning' ? '#1f2937' : '#fff', fontWeight: 600 }} />
              {d.status !== 'in_service' && <Chip size="small" color="warning" label={d.status.replace('_', ' ')} />}
            </Stack>
          </Box>
          {d.lat != null && (
            <Button variant="outlined" component={RouterLink} to={d.links.gis} startIcon={<MapIcon />}>
              Show on map
            </Button>
          )}
        </Stack>
      </Paper>

      <Paper variant="outlined">
        <Tabs value={tab} onChange={(_, v) => setSp((p) => { p.set('tab', v); return p; }, { replace: true })} variant="scrollable" scrollButtons="auto" aria-label="Asset sections" sx={{ borderBottom: 1, borderColor: 'divider', px: 1 }}>
          {TABS.map((t) => (
            <Tab key={t.key} value={t.key} label={t.label} id={`asset-tab-${t.key}`} aria-controls={`asset-tabpanel-${t.key}`} />
          ))}
        </Tabs>
        <Box role="tabpanel" id={`asset-tabpanel-${tab}`} aria-labelledby={`asset-tab-${tab}`} sx={{ p: { xs: 1.5, md: 2.5 } }}>
          {tab === 'overview' && <AssetDetailPanel assetId={assetId} variant="page" hideHeader />}
          {tab === 'rms' && <LiveRmsTab telemetryId={telId} />}
          {tab === 'history' && <HistoryTab telemetryId={telId} present={present} />}
          {tab === 'connectivity' && <ConnectivityTab assetId={assetId} />}
          {tab === 'maintenance' && <MaintenanceTab assetId={assetId} />}
          {tab === 'audit' && (
            <ServerDataGrid<HistRow> endpoint={`/assets/${encodeURIComponent(assetId)}/history`} columns={histColumns} height={420} emptyMessage="No recorded changes for this asset." />
          )}
        </Box>
      </Paper>
    </Stack>
  );
}
