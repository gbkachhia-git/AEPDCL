import { Alert, Chip, IconButton, Stack, Tooltip, Typography } from '@mui/material';
import DeleteOutlineIcon from '@mui/icons-material/DeleteOutline';
import DownloadIcon from '@mui/icons-material/Download';
import type { GridColDef } from '@mui/x-data-grid';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { ConfirmDialog, DataGrid } from '@/components';
import { useApi, usePagedQuery } from '@/hooks/useApi';
import { errorMessage } from '@/lib/http';
import { useAuth } from '@/stores/auth';
import { downloadRun } from './api';
import { formatBytes, SCOPE_LABELS, statusColor } from './helpers';
import type { RunRow } from './types';

const scopeText = (r: RunRow) => {
  const p = r.params;
  if (!p || !p.scope_type || p.scope_type === 'network') return 'Entire network';
  return `${SCOPE_LABELS[p.scope_type] ?? p.scope_type} ${p.scope_id ?? ''}`.trim();
};
const windowText = (r: RunRow) => (r.window_from && r.window_to ? `${r.window_from.slice(0, 16).replace('T', ' ')} → ${r.window_to.slice(0, 16).replace('T', ' ')}` : r.params?.range ?? '');

export function RunsTab() {
  const api = useApi();
  const qc = useQueryClient();
  const can = useAuth((s) => s.can);
  const [page, setPage] = useState(0);
  const [pageSize, setPageSize] = useState(25);
  const [confirm, setConfirm] = useState<RunRow | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const q = usePagedQuery<RunRow>('/reports/runs', { page, pageSize }, { refetchInterval: 5000 });
  const del = useMutation({
    mutationFn: (id: string) => api.del(`/reports/runs/${id}`),
    onSuccess: () => {
      setConfirm(null);
      qc.invalidateQueries({ queryKey: ['/reports/runs'] });
    },
    onError: (e) => setErr(errorMessage(e)),
  });

  const columns: GridColDef<RunRow>[] = [
    { field: 'created_at', headerName: 'Requested (local)', width: 170, valueGetter: (_v, r) => new Date(r.created_at).toLocaleString() },
    { field: 'title', headerName: 'Report', flex: 1, minWidth: 190 },
    { field: 'format', headerName: 'Format', width: 80, renderCell: (p) => <Chip size="small" variant="outlined" label={String(p.value).toUpperCase()} /> },
    { field: 'status', headerName: 'Status', width: 100, renderCell: (p) => <Tooltip title={p.row.error ?? ''}><Chip size="small" color={statusColor(p.row.status)} label={p.row.status} /></Tooltip> },
    { field: 'scope', headerName: 'Scope', width: 190, sortable: false, valueGetter: (_v, r) => scopeText(r) },
    { field: 'window', headerName: 'Window (UTC)', width: 250, sortable: false, valueGetter: (_v, r) => windowText(r) },
    { field: 'size_bytes', headerName: 'Size', width: 90, align: 'right', headerAlign: 'right', valueGetter: (_v, r) => formatBytes(r.size_bytes) },
    { field: 'checksum', headerName: 'SHA-256', width: 130, sortable: false, valueGetter: (_v, r) => (r.checksum ? `${r.checksum.slice(7, 19)}…` : '') },
    { field: 'requested_by', headerName: 'By', width: 110 },
    { field: 'duration_ms', headerName: 'Took', width: 80, align: 'right', headerAlign: 'right', valueGetter: (_v, r) => (r.duration_ms != null ? `${(r.duration_ms / 1000).toFixed(1)} s` : '') },
    {
      field: 'actions', headerName: '', width: 96, sortable: false, align: 'right',
      renderCell: (p) => (
        <Stack direction="row">
          <Tooltip title={p.row.downloadable ? 'Download again (integrity is verified)' : 'No file available'}>
            <span>
              <IconButton size="small" disabled={!p.row.downloadable} aria-label={`Download ${p.row.run_id}`} onClick={() => downloadRun(p.row.run_id).catch((e) => setErr(errorMessage(e)))}><DownloadIcon fontSize="small" /></IconButton>
            </span>
          </Tooltip>
          {can('reports:generate') && <Tooltip title="Delete run and file"><IconButton size="small" aria-label={`Delete ${p.row.run_id}`} onClick={() => setConfirm(p.row)}><DeleteOutlineIcon fontSize="small" /></IconButton></Tooltip>}
        </Stack>
      ),
    },
  ];

  return (
    <Stack spacing={1.5}>
      <Typography variant="body2" color="text.secondary">Every generated file is stored with its parameters, window and SHA-256 checksum; downloads re-verify the checksum. You see your own runs{can('audit:read') ? ' and everyone’s (audit permission)' : ''}.</Typography>
      {err && <Alert severity="error" onClose={() => setErr(null)}>{err}</Alert>}
      <DataGrid<RunRow>
        columns={columns} rows={q.data?.items ?? []} rowCount={q.data?.total ?? 0} loading={q.isLoading} page={page} pageSize={pageSize}
        onPageChange={setPage} onPageSizeChange={(s) => { setPageSize(s); setPage(0); }} getRowId={(r) => r.run_id} height={560} emptyMessage="No reports generated yet — generate one from the Catalog tab."
      />
      <ConfirmDialog open={!!confirm} title="Delete this run?" message={confirm ? `${confirm.title} (${confirm.format.toUpperCase()}) — the stored file is removed permanently.` : ''} confirmLabel="Delete" danger onConfirm={() => { if (confirm) del.mutate(confirm.run_id); }} onClose={() => setConfirm(null)} />
    </Stack>
  );
}
