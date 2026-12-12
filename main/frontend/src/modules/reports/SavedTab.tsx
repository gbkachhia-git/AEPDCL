import { Alert, Box, Chip, IconButton, Paper, Stack, Table, TableBody, TableCell, TableContainer, TableHead, TableRow, Tooltip, Typography } from '@mui/material';
import DeleteOutlineIcon from '@mui/icons-material/DeleteOutline';
import OpenInNewIcon from '@mui/icons-material/OpenInNew';
import PlayArrowIcon from '@mui/icons-material/PlayArrow';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { EmptyState, ErrorState, LoadingState } from '@/components';
import { useApi, useApiQuery } from '@/hooks/useApi';
import { errorMessage } from '@/lib/http';
import { useAuth } from '@/stores/auth';
import { useGenerate } from './api';
import { SCOPE_LABELS } from './helpers';
import type { CatalogItem, ReportFormat, ReportParams, SavedReport } from './types';

export function SavedTab({ onOpen }: { onOpen: (s: SavedReport) => void }) {
  const api = useApi();
  const qc = useQueryClient();
  const can = useAuth((s) => s.can);
  const me = useAuth((s) => s.user?.username);
  const q = useApiQuery<{ items: SavedReport[] }>('/reports/saved');
  const cat = useApiQuery<{ items: CatalogItem[] }>('/reports/catalog');
  const gen = useGenerate();
  const [err, setErr] = useState<string | null>(null);
  const del = useMutation({
    mutationFn: (id: number) => api.del(`/reports/saved/${id}`),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['/reports/saved'] }),
    onError: (e) => setErr(errorMessage(e)),
  });
  const heavy = (id: string) => cat.data?.items.find((i) => i.id === id)?.heavy ?? false;
  const title = (id: string) => cat.data?.items.find((i) => i.id === id)?.title ?? id;
  const scope = (p: ReportParams) => (!p?.scope_type || p.scope_type === 'network' ? 'Entire network' : `${SCOPE_LABELS[p.scope_type] ?? p.scope_type} ${p.scope_id ?? ''}`);

  if (q.isLoading) return <LoadingState />;
  if (q.error) return <ErrorState error={q.error} onRetry={() => q.refetch()} />;
  const items = q.data?.items ?? [];
  if (!items.length) return <EmptyState title="No saved configurations" description="Set up a report in the Catalog tab and press “Save configuration” to keep its scope, window and options." />;
  return (
    <Stack spacing={1.5}>
      {err && <Alert severity="error" onClose={() => setErr(null)}>{err}</Alert>}
      {gen.state.phase === 'working' && <Alert severity="info">{gen.state.message}</Alert>}
      {gen.state.phase === 'done' && <Alert severity="success" onClose={gen.reset}>{gen.state.message}</Alert>}
      {gen.state.phase === 'error' && <Alert severity="error" onClose={gen.reset}>{gen.state.message}</Alert>}
      <TableContainer component={Paper} variant="outlined">
        <Table size="small" aria-label="Saved report configurations">
          <TableHead><TableRow><TableCell>Name</TableCell><TableCell>Report</TableCell><TableCell>Scope</TableCell><TableCell>Window</TableCell><TableCell>Format</TableCell><TableCell>Owner</TableCell><TableCell align="right">Actions</TableCell></TableRow></TableHead>
          <TableBody>
            {items.map((s) => (
              <TableRow key={s.id} hover>
                <TableCell>{s.name}{s.shared && <Chip size="small" sx={{ ml: 1 }} label="shared" />}</TableCell>
                <TableCell>{title(s.report_id)}</TableCell>
                <TableCell>{scope(s.params)}</TableCell>
                <TableCell>{s.params.range === 'custom' ? 'custom range' : `last ${s.params.range}`}</TableCell>
                <TableCell>{s.format.toUpperCase()}</TableCell>
                <TableCell>{s.owner}</TableCell>
                <TableCell align="right">
                  <Box sx={{ display: 'inline-flex', gap: 0.5 }}>
                    <Tooltip title="Open in the catalog (edit and preview)"><IconButton size="small" aria-label={`Open ${s.name}`} onClick={() => onOpen(s)}><OpenInNewIcon fontSize="small" /></IconButton></Tooltip>
                    {can('reports:generate') && <Tooltip title={`Generate ${s.format.toUpperCase()} now`}><IconButton size="small" aria-label={`Run ${s.name}`} onClick={() => gen.generate(s.report_id, s.params, s.format as ReportFormat, heavy(s.report_id))}><PlayArrowIcon fontSize="small" /></IconButton></Tooltip>}
                    {can('reports:generate') && s.owner === me && <Tooltip title="Delete"><IconButton size="small" aria-label={`Delete ${s.name}`} onClick={() => del.mutate(s.id)}><DeleteOutlineIcon fontSize="small" /></IconButton></Tooltip>}
                  </Box>
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </TableContainer>
      <Typography variant="caption" color="text.secondary">Saved configurations keep the window they were saved with; “Open” lets you change it.</Typography>
    </Stack>
  );
}
