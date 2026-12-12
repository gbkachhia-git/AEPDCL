import { Alert, Box, Button, Chip, IconButton, MenuItem, TextField, Tooltip, Typography } from '@mui/material';
import type { GridColDef } from '@mui/x-data-grid';
import AddIcon from '@mui/icons-material/Add';
import DownloadIcon from '@mui/icons-material/Download';
import EditIcon from '@mui/icons-material/Edit';
import DeleteIcon from '@mui/icons-material/Delete';
import { useMemo, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { AssetLink, ServerDataGrid, StatusChip, assetTypeLabel } from '@/components';
import { useThresholds } from '@/hooks/useThresholds';
import { errorMessage } from '@/lib/http';
import { useAuth } from '@/stores/auth';
import { fmtAge } from '../dashboard/helpers';
import { downloadCsv, type AssetItem } from './api';
import { AssetFormDialog } from './AssetFormDialog';
import { DeleteAssetFlow } from './DeleteAssetFlow';
import { ASSET_TYPES, STATUSES } from './assetFields';

const FILTER_KEYS = ['q', 'type', 'status', 'health', 'comm', 'feeder_id', 'substation_id', 'org_unit', 'loading_gt', 'loading_lt', 'voltage_lt', 'voltage_gt', 'de_energised'] as const;
const LIVE_LABEL: Record<string, (v: string) => string> = {
  loading_gt: (v) => `loading > ${v}%`, loading_lt: (v) => `loading < ${v}%`, voltage_lt: (v) => `voltage < ${v} pu`, voltage_gt: (v) => `voltage > ${v} pu`,
  de_energised: () => 'de-energised', comm: (v) => `comms: ${v}`, health: (v) => `health: ${v}`, feeder_id: (v) => `feeder ${v}`, substation_id: (v) => `substation ${v}`, org_unit: (v) => `org ${v}`,
};

interface Props {
  onOpen: (id: string) => void;
}

export function RegistryTab({ onOpen }: Props) {
  const [sp, setSp] = useSearchParams();
  const can = useAuth((s) => s.can);
  const { classify } = useThresholds();
  const [create, setCreate] = useState(false);
  const [edit, setEdit] = useState<AssetItem | null>(null);
  const [del, setDel] = useState<AssetItem | null>(null);
  const [exportErr, setExportErr] = useState<string | null>(null);

  const filters = useMemo(() => Object.fromEntries(FILTER_KEYS.filter((k) => sp.get(k)).map((k) => [k, sp.get(k)!])), [sp]);
  const setFilter = (k: string, v: string | null) => {
    const n = new URLSearchParams(sp);
    if (v) n.set(k, v);
    else n.delete(k);
    setSp(n, { replace: true });
  };
  const types = (filters.type ?? '').split(',').filter(Boolean);
  const chips = Object.entries(filters).filter(([k]) => LIVE_LABEL[k]);

  const cols: GridColDef<AssetItem>[] = [
    { field: 'asset_id', headerName: 'Asset ID', width: 170, renderCell: (p) => <AssetLink asset={p.row} showIcon /> },
    { field: 'name', headerName: 'Name', flex: 1, minWidth: 220 },
    { field: 'asset_type', headerName: 'Type', width: 170, valueGetter: (_v, r) => assetTypeLabel(r.asset_type) },
    { field: 'status', headerName: 'Status', width: 120, sortable: false, renderCell: (p) => <StatusChip level={p.row.status === 'in_service' ? 'normal' : 'nocomms'} label={p.row.status.replace('_', ' ')} /> },
    { field: 'substation_id', headerName: 'Substation', width: 100, sortable: false },
    { field: 'feeder_id', headerName: 'Feeder', width: 130, sortable: false },
    { field: 'org_unit_name', headerName: 'Org unit', width: 150, sortable: false },
    { field: 'voltage_kv', headerName: 'kV', width: 70, type: 'number' },
    { field: 'rated_kva', headerName: 'Rated kVA', width: 100, type: 'number' },
    { field: 'loading_pct', headerName: 'Loading', width: 110, align: 'right', headerAlign: 'right',
      renderCell: (p) => { const l = p.row.live; return l && !l.stale && !l.de_energised && l.loading_pct != null ? <StatusChip level={classify.loading(l.loading_pct)} label={`${l.loading_pct.toFixed(1)} %`} /> : <span>—</span>; } },
    { field: 'v_pu', headerName: 'Voltage', width: 110, align: 'right', headerAlign: 'right',
      renderCell: (p) => { const l = p.row.live; return l && !l.stale && !l.de_energised && l.v_pu != null ? <StatusChip level={classify.voltage(l.v_pu)} label={`${l.v_pu.toFixed(3)} pu`} /> : <span>—</span>; } },
    { field: 'health_score', headerName: 'Health', width: 100, renderCell: (p) => p.row.health_score == null ? <span>—</span> : <StatusChip level={p.row.health_class === 'good' ? 'normal' : p.row.health_class === 'fair' ? 'warning' : 'critical'} label={`${p.row.health_score.toFixed(0)} ${p.row.health_class}`} /> },
    { field: 'comm', headerName: 'Comms', width: 120, sortable: false,
      renderCell: (p) => p.row.live?.de_energised ? <StatusChip level="deenergised" /> : p.row.comm === 'ok' ? <StatusChip level="normal" label={`ok · ${fmtAge(p.row.live?.age_s)}`} /> : p.row.comm === 'stale' ? <StatusChip level="nocomms" label={`silent ${fmtAge(p.row.live?.age_s)}`} /> : p.row.comm === 'never' ? <StatusChip level="warning" label="never reported" /> : <span>—</span> },
    { field: 'actions', headerName: '', width: 96, sortable: false, align: 'right',
      renderCell: (p) => (
        <Box onClick={(e) => e.stopPropagation()}>
          {can('assets:write') && <Tooltip title="Edit"><IconButton size="small" aria-label={`Edit ${p.row.asset_id}`} onClick={() => setEdit(p.row)}><EditIcon fontSize="small" /></IconButton></Tooltip>}
          {can('assets:delete') && <Tooltip title="Delete"><IconButton size="small" aria-label={`Delete ${p.row.asset_id}`} onClick={() => setDel(p.row)}><DeleteIcon fontSize="small" /></IconButton></Tooltip>}
        </Box>
      ) },
  ];

  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 1.5 }}>
      <Box sx={{ display: 'flex', gap: 1.5, flexWrap: 'wrap', alignItems: 'center' }}>
        <TextField size="small" label="Search id, name, feeder, location" value={filters.q ?? ''} onChange={(e) => setFilter('q', e.target.value)} sx={{ minWidth: 280 }} />
        <TextField size="small" select label="Type" value={types} onChange={(e) => setFilter('type', (e.target.value as unknown as string[]).join(',') || null)} sx={{ minWidth: 200 }}
          slotProps={{ select: { multiple: true, renderValue: (v: any) => (v as string[]).map(assetTypeLabel).join(', ') } }}>
          {ASSET_TYPES.map((t) => <MenuItem key={t} value={t}>{assetTypeLabel(t)}</MenuItem>)}
        </TextField>
        <TextField size="small" select label="Status" value={filters.status ?? ''} onChange={(e) => setFilter('status', e.target.value)} sx={{ minWidth: 140 }}>
          <MenuItem value="">Any</MenuItem>{STATUSES.map((s) => <MenuItem key={s} value={s}>{s.replace('_', ' ')}</MenuItem>)}
        </TextField>
        <TextField size="small" select label="Health" value={filters.health ?? ''} onChange={(e) => setFilter('health', e.target.value)} sx={{ minWidth: 120 }}>
          <MenuItem value="">Any</MenuItem>{['good', 'fair', 'poor', 'critical', 'unknown'].map((s) => <MenuItem key={s} value={s}>{s}</MenuItem>)}
        </TextField>
        <TextField size="small" select label="Communication" value={filters.comm ?? ''} onChange={(e) => setFilter('comm', e.target.value)} sx={{ minWidth: 150 }}>
          <MenuItem value="">Any</MenuItem><MenuItem value="ok">Reporting</MenuItem><MenuItem value="stale">Silent / failed</MenuItem><MenuItem value="never">Never reported</MenuItem>
        </TextField>
        <Box sx={{ flex: 1 }} />
        <Button size="small" variant="outlined" startIcon={<DownloadIcon />} onClick={() => downloadCsv('/dashboard/assets/export', filters, 'assets.csv').catch((e) => setExportErr(errorMessage(e)))}>Export CSV</Button>
        {can('assets:write') && <Button size="small" variant="contained" startIcon={<AddIcon />} onClick={() => setCreate(true)}>Add asset</Button>}
      </Box>
      {chips.length > 0 && (
        <Box sx={{ display: 'flex', gap: 1, flexWrap: 'wrap', alignItems: 'center' }}>
          <Typography variant="caption" color="text.secondary">Active filters:</Typography>
          {chips.map(([k, v]) => <Chip key={k} size="small" label={LIVE_LABEL[k](v)} onDelete={() => setFilter(k, null)} />)}
          <Button size="small" onClick={() => setSp({}, { replace: true })}>Clear all</Button>
        </Box>
      )}
      {exportErr && <Alert severity="error" onClose={() => setExportErr(null)}>Export failed: {exportErr}</Alert>}
      <ServerDataGrid<AssetItem>
        endpoint="/dashboard/assets"
        params={filters}
        columns={cols}
        defaultPageSize={25}
        defaultSort={{ field: 'asset_id', dir: 'asc' }}
        onRowClick={(r) => onOpen(r.asset_id)}
        getRowId={(r) => r.asset_id}
        height={620}
        refetchIntervalMs={15000}
        emptyMessage="No assets match the current filters."
      />
      <AssetFormDialog open={create} onClose={() => setCreate(false)} asset={null} defaultType={types[0]} onSaved={onOpen} />
      <AssetFormDialog open={!!edit} onClose={() => setEdit(null)} asset={edit} />
      <DeleteAssetFlow asset={del} onClose={() => setDel(null)} />
    </Box>
  );
}
