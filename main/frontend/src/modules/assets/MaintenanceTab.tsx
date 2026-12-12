import { Box, Button, Chip, MenuItem, TextField } from '@mui/material';
import type { GridColDef } from '@mui/x-data-grid';
import AddIcon from '@mui/icons-material/Add';
import { useState } from 'react';
import { AssetLink, ConfirmDialog, ServerDataGrid, StatusChip } from '@/components';
import { useAuth } from '@/stores/auth';
import { useAssetMutations, type Maintenance } from './api';
import { MaintenanceDialog } from './MaintenanceDialog';

const today = () => new Date().toISOString().slice(0, 10);
const isOverdue = (r: Maintenance) => !!r.due_date && r.due_date < today() && (r.status === 'planned' || r.status === 'in_progress');

/** All maintenance records: pending work first, overdue highlighted. */
export function MaintenanceTab() {
  const can = useAuth((s) => s.can);
  const m = useAssetMutations();
  const [status, setStatus] = useState('open');
  const [edit, setEdit] = useState<Maintenance | null | 'new'>(null);
  const [del, setDel] = useState<Maintenance | null>(null);

  const cols: GridColDef<Maintenance>[] = [
    { field: 'id', headerName: '#', width: 70 },
    { field: 'asset_id', headerName: 'Asset', width: 150, renderCell: (p) => <AssetLink asset={{ asset_id: p.row.asset_id }} /> },
    { field: 'kind', headerName: 'Kind', width: 150 },
    { field: 'description', headerName: 'Description', flex: 1, minWidth: 220 },
    { field: 'status', headerName: 'Status', width: 140, renderCell: (p) => isOverdue(p.row) ? <StatusChip level="critical" label="overdue" /> : <StatusChip level={p.row.status === 'completed' ? 'normal' : p.row.status === 'cancelled' ? 'nocomms' : 'warning'} label={p.row.status.replace('_', ' ')} /> },
    { field: 'due_date', headerName: 'Due', width: 120 },
    { field: 'performed_by', headerName: 'Crew', width: 120 },
    { field: 'actions', headerName: '', width: 150, sortable: false, align: 'right',
      renderCell: (p) => can('assets:write') ? (
        <Box onClick={(e) => e.stopPropagation()}>
          <Button size="small" onClick={() => setEdit(p.row)}>Edit</Button>
          <Button size="small" color="error" onClick={() => setDel(p.row)}>Delete</Button>
        </Box>
      ) : null },
  ];
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 1.5 }}>
      <Box sx={{ display: 'flex', gap: 1.5, alignItems: 'center', flexWrap: 'wrap' }}>
        <TextField size="small" select label="Show" value={status} onChange={(e) => setStatus(e.target.value)} sx={{ minWidth: 190 }}>
          <MenuItem value="open">Pending (planned + in progress)</MenuItem>
          <MenuItem value="planned">Planned</MenuItem>
          <MenuItem value="in_progress">In progress</MenuItem>
          <MenuItem value="completed">Completed</MenuItem>
          <MenuItem value="cancelled">Cancelled</MenuItem>
          <MenuItem value="">All</MenuItem>
        </TextField>
        <Chip size="small" variant="outlined" label="overdue = due date passed and not completed" />
        <Box sx={{ flex: 1 }} />
        {can('assets:write') && <Button variant="contained" size="small" startIcon={<AddIcon />} onClick={() => setEdit('new')}>New record</Button>}
      </Box>
      <ServerDataGrid<Maintenance> endpoint="/maintenance" params={{ status: status === 'open' ? 'planned,in_progress' : status || undefined }}
        columns={cols} getRowId={(r) => r.id} height={560} defaultPageSize={25} emptyMessage="No maintenance records." />
      <MaintenanceDialog open={edit !== null} onClose={() => setEdit(null)} record={edit === 'new' ? null : edit} />
      <ConfirmDialog open={!!del} danger title="Delete maintenance record?" message={`Record #${del?.id} on ${del?.asset_id} will be removed.`} confirmLabel="Delete" onClose={() => setDel(null)}
        onConfirm={async () => { await m.deleteMaintenance.mutateAsync(del!.id); setDel(null); }} />
    </Box>
  );
}
