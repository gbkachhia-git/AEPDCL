import { Alert, Box, Button, Checkbox, Chip, Dialog, DialogActions, DialogContent, DialogTitle, FormControlLabel, FormGroup, MenuItem, Paper, Snackbar, Stack, Tab, Tabs, TextField, ToggleButton, ToggleButtonGroup, Typography } from '@mui/material';
import AddIcon from '@mui/icons-material/Add';
import AutoFixHighIcon from '@mui/icons-material/AutoFixHigh';
import DeleteIcon from '@mui/icons-material/DeleteOutline';
import type { GridColDef } from '@mui/x-data-grid';
import { useQueryClient } from '@tanstack/react-query';
import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { ConfirmDialog } from '@/components/ConfirmDialog';
import { ServerDataGrid } from '@/components/DataGrid';
import { EmptyState } from '@/components/States';
import { useApiQuery } from '@/hooks/useApi';
import { errorMessage } from '@/lib/http';
import { useAuth } from '@/stores/auth';
import { sldApi, type ApprovalRow } from './api';
import { ReviewDialog } from './ReviewDialog';
import { useSld } from './store';
import type { DiagramMeta } from './types';

const STATUS_COLOR = { approved: 'success', pending_approval: 'warning', draft: 'default' } as const;

function GenerateDialog({ open, onClose, onDone }: { open: boolean; onClose: () => void; onDone: (id: number) => void }) {
  const [scope, setScope] = useState<'substation' | 'feeder' | 'network'>('substation');
  const [assetId, setAssetId] = useState('');
  const [name, setName] = useState('');
  const [opts, setOpts] = useState({ include_dts: true, include_loads: true, include_der: true, include_meters: false });
  const [maxDts, setMaxDts] = useState('');
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const assets = useApiQuery<{ items: { asset_id: string; name: string }[] }>('/assets', { type: scope, page_size: 300, sort: 'asset_id' }, { enabled: open && scope !== 'network' });
  useEffect(() => { setAssetId(''); setErr(null); }, [scope, open]);
  const go = async () => {
    setBusy(true); setErr(null);
    try {
      const r = await sldApi.generate({ scope: { type: scope, id: scope === 'network' ? null : assetId }, name: name || undefined, ...opts, max_dts_per_feeder: maxDts ? Number(maxDts) : null });
      onDone(r.diagram.id);
    } catch (e) { setErr(errorMessage(e)); } finally { setBusy(false); }
  };
  const none = scope !== 'network' && assets.isSuccess && assets.data.items.length === 0;
  return (
    <Dialog open={open} onClose={onClose} maxWidth="sm" fullWidth>
      <DialogTitle>Generate a single-line diagram from the network topology</DialogTitle>
      <DialogContent>
        <Stack spacing={2} sx={{ mt: 1 }}>
          <ToggleButtonGroup exclusive size="small" value={scope} onChange={(_, v) => v && setScope(v)}>
            <ToggleButton value="substation">Substation</ToggleButton>
            <ToggleButton value="feeder">Feeder</ToggleButton>
            <ToggleButton value="network">Whole network</ToggleButton>
          </ToggleButtonGroup>
          {scope !== 'network' && (
            <TextField select size="small" label={scope === 'substation' ? 'Substation' : 'Feeder'} value={assetId} onChange={(e) => setAssetId(e.target.value)} helperText={none ? `No ${scope}s in the registry yet — run the Integration Hub master-data sync first.` : undefined} error={none}>
              {(assets.data?.items ?? []).map((a) => <MenuItem key={a.asset_id} value={a.asset_id}>{a.asset_id} — {a.name}</MenuItem>)}
            </TextField>
          )}
          <TextField size="small" label="Diagram name (optional)" value={name} onChange={(e) => setName(e.target.value)} />
          <FormGroup row>
            <FormControlLabel control={<Checkbox checked={opts.include_dts} onChange={(e) => setOpts({ ...opts, include_dts: e.target.checked })} />} label="Distribution transformers" />
            <FormControlLabel control={<Checkbox checked={opts.include_loads} onChange={(e) => setOpts({ ...opts, include_loads: e.target.checked })} />} label="Aggregated loads" />
            <FormControlLabel control={<Checkbox checked={opts.include_der} onChange={(e) => setOpts({ ...opts, include_der: e.target.checked })} />} label="DER (solar / storage)" />
            <FormControlLabel control={<Checkbox checked={opts.include_meters} onChange={(e) => setOpts({ ...opts, include_meters: e.target.checked })} />} label="Meters" />
          </FormGroup>
          <TextField size="small" label="Max DTs shown per feeder (blank = all)" value={maxDts} onChange={(e) => setMaxDts(e.target.value.replace(/\D/g, ''))} sx={{ width: 280 }} />
          <Typography variant="caption" color="text.secondary">The layout is computed from the registered assets and their connectivity, then checked against the grid rules (valid diagrams are marked approved: they mirror the registry).</Typography>
          {err && <Alert severity="error">{err}</Alert>}
        </Stack>
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="contained" startIcon={<AutoFixHighIcon />} disabled={busy || (scope !== 'network' && !assetId)} onClick={() => void go()}>{busy ? 'Generating…' : 'Generate'}</Button>
      </DialogActions>
    </Dialog>
  );
}

function BlankDialog({ open, onClose, onDone }: { open: boolean; onClose: () => void; onDone: (id: number) => void }) {
  const [name, setName] = useState('');
  const [err, setErr] = useState<string | null>(null);
  return (
    <Dialog open={open} onClose={onClose} maxWidth="xs" fullWidth>
      <DialogTitle>New blank diagram</DialogTitle>
      <DialogContent><TextField autoFocus fullWidth size="small" label="Name" value={name} onChange={(e) => setName(e.target.value)} sx={{ mt: 1 }} />{err && <Alert severity="error" sx={{ mt: 1 }}>{err}</Alert>}</DialogContent>
      <DialogActions>
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="contained" disabled={!name.trim()} onClick={async () => { try { onDone((await sldApi.create(name.trim())).diagram.id); } catch (e) { setErr(errorMessage(e)); } }}>Create</Button>
      </DialogActions>
    </Dialog>
  );
}

export default function SldListPage() {
  const nav = useNavigate();
  const qc = useQueryClient();
  const can = useAuth((a) => a.can);
  const toast = useSld((s) => s.toast);
  const [tab, setTab] = useState<'diagrams' | 'approvals'>('diagrams');
  const [gen, setGen] = useState(false);
  const [blank, setBlank] = useState(false);
  const [del, setDel] = useState<DiagramMeta | null>(null);
  const [review, setReview] = useState<ApprovalRow | null>(null);
  const [q, setQ] = useState('');
  const approvals = useApiQuery<{ items: ApprovalRow[]; total: number }>('/sld/approvals', { decision: 'pending', page_size: 100 }, { enabled: can('sld:approve') || can('sld:edit'), refetchInterval: 20000 });
  const pending = approvals.data?.total ?? 0;
  const refresh = () => void qc.invalidateQueries();

  const cols: GridColDef<DiagramMeta>[] = [
    { field: 'name', headerName: 'Diagram', flex: 1.4, minWidth: 220 },
    { field: 'scope_type', headerName: 'Scope', width: 190, valueGetter: (_v, r) => `${r.scope_type}${r.scope_id ? ' · ' + r.scope_id : ''}` },
    { field: 'status', headerName: 'Status', width: 150, renderCell: (p) => <Chip size="small" color={STATUS_COLOR[p.row.status]} label={p.row.status.replace('_', ' ')} /> },
    { field: 'current_version', headerName: 'Version', width: 110, valueGetter: (_v, r) => `v${r.current_version}${r.published_version ? ` (pub v${r.published_version})` : ''}` },
    { field: 'created_by', headerName: 'Created by', width: 120 },
    { field: 'updated_at', headerName: 'Updated', width: 170, valueGetter: (_v, r) => new Date(r.updated_at).toLocaleString() },
    { field: 'actions', headerName: '', width: 170, sortable: false, renderCell: (p) => (
      <Stack direction="row" spacing={0.5}>
        <Button size="small" onClick={(e) => { e.stopPropagation(); nav(`/sld/${p.row.id}`); }}>Open</Button>
        {can('sld:edit') && <Button size="small" color="error" startIcon={<DeleteIcon />} onClick={(e) => { e.stopPropagation(); setDel(p.row); }}>Delete</Button>}
      </Stack>) },
  ];

  return (
    <Box>
      <Stack direction="row" alignItems="center" spacing={1} sx={{ mb: 1.5 }} flexWrap="wrap" useFlexGap>
        <Box sx={{ flex: 1 }}>
          <Typography variant="h5">Single-line diagrams</Typography>
          <Typography variant="body2" color="text.secondary">Generated from the registered network, editable with grid-rule validation, versioned, and applied to the network registry only after approval.</Typography>
        </Box>
        {can('sld:edit') && <Button variant="contained" startIcon={<AutoFixHighIcon />} onClick={() => setGen(true)}>Generate from topology</Button>}
        {can('sld:edit') && <Button startIcon={<AddIcon />} onClick={() => setBlank(true)}>New blank diagram</Button>}
      </Stack>
      <Tabs value={tab} onChange={(_, v) => setTab(v)} sx={{ mb: 1 }}>
        <Tab value="diagrams" label="Diagrams" />
        {(can('sld:approve') || can('sld:edit')) && <Tab value="approvals" label={`Approvals${pending ? ` (${pending})` : ''}`} />}
      </Tabs>
      {tab === 'diagrams' && (
        <>
          <TextField size="small" placeholder="Search diagrams…" value={q} onChange={(e) => setQ(e.target.value)} sx={{ mb: 1, width: 280 }} />
          <ServerDataGrid<DiagramMeta> endpoint="/sld" params={q ? { q } : undefined} columns={cols} onRowClick={(r) => nav(`/sld/${r.id}`)} height={520} getRowId={(r) => r.id}
            emptyMessage="No diagrams yet — generate one from the network topology." />
        </>
      )}
      {tab === 'approvals' && (
        <Paper variant="outlined" sx={{ p: 1 }}>
          {pending === 0 ? <EmptyState title="Nothing waiting for approval" description="Edited diagrams appear here after they are submitted; approving applies the topology change to the network registry." /> : (
            <Stack spacing={1}>
              {approvals.data!.items.map((a) => (
                <Stack key={a.id} direction="row" alignItems="center" spacing={1.5} sx={{ p: 1, border: 1, borderColor: 'divider', borderRadius: 1 }}>
                  <Box sx={{ flex: 1 }}>
                    <Typography variant="subtitle2">{a.diagram_name} · v{a.version}</Typography>
                    <Typography variant="caption" color="text.secondary">{a.scope_type}{a.scope_id ? ` ${a.scope_id}` : ''} · requested by {a.requested_by} · {new Date(a.requested_at).toLocaleString()} · {a.change_count} change(s)</Typography>
                  </Box>
                  <Button size="small" onClick={() => nav(`/sld/${a.diagram_id}`)}>Open</Button>
                  <Button size="small" variant="contained" color="warning" onClick={() => setReview(a)}>{can('sld:approve') ? 'Review' : 'View'}</Button>
                </Stack>
              ))}
            </Stack>
          )}
        </Paper>
      )}
      <GenerateDialog open={gen} onClose={() => setGen(false)} onDone={(id) => nav(`/sld/${id}`)} />
      <BlankDialog open={blank} onClose={() => setBlank(false)} onDone={(id) => nav(`/sld/${id}`)} />
      <ConfirmDialog open={!!del} danger title="Delete diagram?" message={del ? `“${del.name}” and its ${del.current_version} version(s) will be removed from the list. Network registry data is not affected.` : ''} confirmLabel="Delete"
        onConfirm={async () => { await sldApi.remove(del!.id); refresh(); }} onClose={() => setDel(null)} />
      {review && <ReviewDialog open onClose={() => setReview(null)} diagramId={review.diagram_id} version={review.version} onDone={refresh} />}
      <Snackbar key={toast?.key} open={!!toast} autoHideDuration={4000} onClose={() => useSld.setState({ toast: null })} anchorOrigin={{ vertical: 'bottom', horizontal: 'center' }}>
        {toast ? <Alert severity={toast.severity} variant="filled" onClose={() => useSld.setState({ toast: null })}>{toast.message}</Alert> : undefined}
      </Snackbar>
    </Box>
  );
}
