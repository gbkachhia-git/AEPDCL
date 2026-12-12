import AddIcon from '@mui/icons-material/Add';
import { Alert, Button, Chip, Dialog, DialogActions, DialogContent, DialogTitle, MenuItem, Stack, TextField } from '@mui/material';
import { useQueryClient } from '@tanstack/react-query';
import type { GridColDef } from '@mui/x-data-grid';
import { useState } from 'react';
import { ServerDataGrid } from '@/components/DataGrid';
import { useApi } from '@/hooks/useApi';
import { errorMessage } from '@/lib/http';
import { useAuth } from '@/stores/auth';

interface Row {
  id: number;
  ts: string;
  kind: string;
  description: string | null;
  status: string;
  cost: number | null;
  performed_by: string | null;
  due_date: string | null;
  completed_at: string | null;
}

const KINDS = ['inspection', 'preventive', 'corrective', 'testing', 'replacement'];
const STATUSES = ['planned', 'in_progress', 'completed', 'cancelled'];
const STATUS_COLOR: Record<string, 'default' | 'info' | 'success' | 'warning'> = { planned: 'info', in_progress: 'warning', completed: 'success', cancelled: 'default' };

const columns: GridColDef<Row>[] = [
  { field: 'ts', headerName: 'Logged', width: 170, valueFormatter: (v: string) => (v ? new Date(v).toLocaleString() : '') },
  { field: 'kind', headerName: 'Type', width: 120 },
  { field: 'description', headerName: 'Description', flex: 1, minWidth: 220 },
  { field: 'status', headerName: 'Status', width: 120, renderCell: (p) => <Chip size="small" label={String(p.value).replace('_', ' ')} color={STATUS_COLOR[String(p.value)] ?? 'default'} /> },
  { field: 'due_date', headerName: 'Due', width: 110 },
  { field: 'performed_by', headerName: 'Performed by', width: 140 },
  { field: 'cost', headerName: 'Cost', width: 90, type: 'number' },
];

export function MaintenanceTab({ assetId }: { assetId: string }) {
  const can = useAuth((s) => s.can('assets:write'));
  const api = useApi();
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const [form, setForm] = useState({ kind: 'inspection', description: '', due_date: '', status: 'planned' });
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const save = async () => {
    setBusy(true);
    setErr(null);
    try {
      await api.post(`/assets/${encodeURIComponent(assetId)}/maintenance`, { kind: form.kind, description: form.description || null, status: form.status, due_date: form.due_date || null });
      setOpen(false);
      setForm({ kind: 'inspection', description: '', due_date: '', status: 'planned' });
      await qc.invalidateQueries({ queryKey: [`/assets/${encodeURIComponent(assetId)}/maintenance`] });
      await qc.invalidateQueries({ queryKey: ['grid-refresh'] });
    } catch (e) {
      setErr(errorMessage(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Stack spacing={1.5}>
      {can && (
        <Stack direction="row" justifyContent="flex-end">
          <Button size="small" variant="contained" startIcon={<AddIcon />} onClick={() => setOpen(true)}>
            Add maintenance record
          </Button>
        </Stack>
      )}
      <ServerDataGrid<Row> endpoint={`/assets/${encodeURIComponent(assetId)}/maintenance`} columns={columns} height={380} emptyMessage="No maintenance records for this asset." />
      <Dialog open={open} onClose={() => setOpen(false)} fullWidth maxWidth="sm">
        <DialogTitle>Add maintenance record — {assetId}</DialogTitle>
        <DialogContent>
          <Stack spacing={2} sx={{ mt: 1 }}>
            {err && <Alert severity="error">{err}</Alert>}
            <TextField select label="Type" value={form.kind} onChange={(e) => setForm({ ...form, kind: e.target.value })} size="small">
              {KINDS.map((k) => (
                <MenuItem key={k} value={k}>
                  {k}
                </MenuItem>
              ))}
            </TextField>
            <TextField label="Description" value={form.description} onChange={(e) => setForm({ ...form, description: e.target.value })} multiline minRows={2} size="small" />
            <TextField label="Due date" type="date" InputLabelProps={{ shrink: true }} value={form.due_date} onChange={(e) => setForm({ ...form, due_date: e.target.value })} size="small" />
            <TextField select label="Status" value={form.status} onChange={(e) => setForm({ ...form, status: e.target.value })} size="small">
              {STATUSES.map((k) => (
                <MenuItem key={k} value={k}>
                  {k.replace('_', ' ')}
                </MenuItem>
              ))}
            </TextField>
          </Stack>
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setOpen(false)}>Cancel</Button>
          <Button variant="contained" onClick={save} disabled={busy}>
            Save
          </Button>
        </DialogActions>
      </Dialog>
    </Stack>
  );
}
