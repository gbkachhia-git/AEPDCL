import { Box, Button, Chip, Dialog, DialogActions, DialogContent, DialogTitle, MenuItem, Stack, TextField, Typography } from '@mui/material';
import ReplayIcon from '@mui/icons-material/Replay';
import DeleteSweepIcon from '@mui/icons-material/DeleteSweep';
import { useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import type { GridColDef } from '@mui/x-data-grid';
import { JsonViewer, ServerDataGrid, StatusChip } from '@/components';
import { useApi } from '@/hooks/useApi';
import { errorMessage } from '@/lib/http';
import { useAuth } from '@/stores/auth';
import { fmtTime, useToast } from './common';
import type { DeadLetter } from './types';

export default function DeadLettersTab() {
  const api = useApi();
  const qc = useQueryClient();
  const toast = useToast();
  const canManage = useAuth((s) => s.can('integration:manage'));
  const [status, setStatus] = useState('open');
  const [entity, setEntity] = useState('');
  const [view, setView] = useState<DeadLetter | null>(null);
  const [busy, setBusy] = useState<number | null>(null);

  const refresh = () => {
    qc.invalidateQueries({ queryKey: ['/integration/dead-letters'] });
    qc.invalidateQueries({ queryKey: ['/integration/overview'] });
  };
  const act = async (d: DeadLetter, what: 'replay' | 'discard') => {
    setBusy(d.id);
    try {
      const r = await api.post<{ replayed?: boolean; error?: string; status: string }>(`/integration/dead-letters/${d.id}/${what}`);
      if (what === 'replay') toast(r.replayed ? `Record #${d.id} replayed successfully` : `Replay failed: ${r.error}`, r.replayed ? 'success' : 'warning');
      else toast(`Record #${d.id} discarded`);
    } catch (e) {
      toast(errorMessage(e), 'error');
    } finally {
      setBusy(null);
      refresh();
    }
  };

  const cols: GridColDef<DeadLetter>[] = [
    { field: 'created_at', headerName: 'Time', width: 165, valueFormatter: (v: string) => fmtTime(v) },
    { field: 'entity', headerName: 'Entity', width: 130 },
    { field: 'connector_key', headerName: 'Connector', width: 140 },
    { field: 'reason', headerName: 'Reason', flex: 1, minWidth: 320 },
    { field: 'status', headerName: 'Status', width: 105, renderCell: (p) => <StatusChip level={p.value === 'open' ? 'high' : p.value === 'replayed' ? 'normal' : 'nocomms'} label={String(p.value).toUpperCase()} /> },
    { field: 'attempts', headerName: 'Tries', width: 65 },
    {
      field: 'actions', headerName: 'Actions', width: 290, sortable: false,
      renderCell: (p) => (
        <Stack direction="row" spacing={0.5} alignItems="center" sx={{ height: '100%' }}>
          <Button size="small" onClick={(e) => { e.stopPropagation(); setView(p.row); }}>Payload</Button>
          {canManage && p.row.status === 'open' ? (
            <>
              <Button size="small" startIcon={<ReplayIcon />} disabled={busy === p.row.id} onClick={(e) => { e.stopPropagation(); act(p.row, 'replay'); }}>Replay</Button>
              <Button size="small" color="inherit" startIcon={<DeleteSweepIcon />} disabled={busy === p.row.id} onClick={(e) => { e.stopPropagation(); act(p.row, 'discard'); }}>Discard</Button>
            </>
          ) : null}
        </Stack>
      ),
    },
  ];

  return (
    <Stack spacing={1.5}>
      <Typography variant="body2" color="text.secondary">Records that failed validation, mapping or import are quarantined here (never silently dropped). Telemetry records can be replayed after fixing the mapping; rows from CSV imports must be corrected at the source and re-imported.</Typography>
      <Stack direction="row" spacing={1}>
        <TextField select size="small" label="Status" value={status} onChange={(e) => setStatus(e.target.value)} sx={{ minWidth: 140 }}>
          {['open', 'replayed', 'discarded', 'all'].map((s) => <MenuItem key={s} value={s}>{s}</MenuItem>)}
        </TextField>
        <TextField size="small" label="Entity (e.g. telemetry, csv:assets)" value={entity} onChange={(e) => setEntity(e.target.value)} sx={{ minWidth: 260 }} />
        <Chip label="Newest first" size="small" variant="outlined" sx={{ alignSelf: 'center' }} />
      </Stack>
      <ServerDataGrid<DeadLetter> endpoint="/integration/dead-letters" columns={cols} params={{ status, entity: entity || undefined }} height={560} defaultPageSize={25}
        emptyMessage="No dead letters — every record was accepted." refetchIntervalMs={15000} />
      <Dialog open={!!view} onClose={() => setView(null)} maxWidth="md" fullWidth>
        <DialogTitle>Quarantined record #{view?.id}</DialogTitle>
        <DialogContent>
          <Typography variant="body2" sx={{ mb: 1 }}><strong>Reason:</strong> {view?.reason}</Typography>
          <Box><JsonViewer data={view?.payload} defaultExpandDepth={3} maxHeight={420} /></Box>
        </DialogContent>
        <DialogActions><Button onClick={() => setView(null)}>Close</Button></DialogActions>
      </Dialog>
    </Stack>
  );
}
