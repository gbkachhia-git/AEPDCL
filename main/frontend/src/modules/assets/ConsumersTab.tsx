import { Box, MenuItem, TextField } from '@mui/material';
import type { GridColDef } from '@mui/x-data-grid';
import { useState } from 'react';
import { AssetLink, ServerDataGrid } from '@/components';

interface Consumer {
  consumer_id: string;
  name: string | null;
  category: string | null;
  tariff: string | null;
  connected_load_kw: number | null;
  dt_id: string | null;
  feeder_id: string | null;
  substation_id: string | null;
  meter_id: string | null;
  status: string;
}

const cols: GridColDef<Consumer>[] = [
  { field: 'consumer_id', headerName: 'Consumer', width: 130 },
  { field: 'name', headerName: 'Name', flex: 1, minWidth: 200 },
  { field: 'category', headerName: 'Category', width: 120 },
  { field: 'tariff', headerName: 'Tariff', width: 160 },
  { field: 'connected_load_kw', headerName: 'Connected kW', width: 120, type: 'number' },
  { field: 'dt_id', headerName: 'DT', width: 100, renderCell: (p) => (p.row.dt_id ? <AssetLink asset={{ asset_id: p.row.dt_id, asset_type: 'distribution_transformer' }} showIcon={false} /> : <span>—</span>) },
  { field: 'feeder_id', headerName: 'Feeder', width: 130, renderCell: (p) => (p.row.feeder_id ? <AssetLink asset={{ asset_id: p.row.feeder_id, asset_type: 'feeder' }} showIcon={false} /> : <span>—</span>) },
  { field: 'meter_id', headerName: 'Meter', width: 120, renderCell: (p) => (p.row.meter_id ? <AssetLink asset={{ asset_id: p.row.meter_id, asset_type: 'smart_meter' }} showIcon={false} /> : <span>—</span>) },
  { field: 'status', headerName: 'Status', width: 100 },
];

/** Connected consumers (from the billing / CIS sync), filterable by category, feeder or DT. */
export function ConsumersTab() {
  const [q, setQ] = useState('');
  const [category, setCategory] = useState('');
  const [feeder, setFeeder] = useState('');
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 1.5 }}>
      <Box sx={{ display: 'flex', gap: 1.5, flexWrap: 'wrap' }}>
        <TextField size="small" label="Search consumer, name, meter" value={q} onChange={(e) => setQ(e.target.value)} sx={{ minWidth: 260 }} />
        <TextField size="small" select label="Category" value={category} onChange={(e) => setCategory(e.target.value)} sx={{ minWidth: 160 }}>
          <MenuItem value="">Any</MenuItem>
          {['residential', 'commercial', 'industrial', 'agricultural'].map((c) => <MenuItem key={c} value={c}>{c}</MenuItem>)}
        </TextField>
        <TextField size="small" label="Feeder ID" value={feeder} onChange={(e) => setFeeder(e.target.value)} sx={{ minWidth: 160 }} />
      </Box>
      <ServerDataGrid<Consumer> endpoint="/consumers" params={{ q: q || undefined, category: category || undefined, feeder_id: feeder || undefined }} columns={cols}
        getRowId={(r) => r.consumer_id} height={600} defaultPageSize={25} emptyMessage="No consumers match." />
    </Box>
  );
}
