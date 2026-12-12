import { Alert, Box, Button, Checkbox, Chip, Dialog, DialogActions, DialogContent, DialogTitle, IconButton, Menu, MenuItem, Stack, TextField, ToggleButton, ToggleButtonGroup, Tooltip } from '@mui/material';
import ContentCopyIcon from '@mui/icons-material/ContentCopy';
import DeleteOutlineIcon from '@mui/icons-material/DeleteOutline';
import DownloadIcon from '@mui/icons-material/Download';
import FolderOpenIcon from '@mui/icons-material/FolderOpen';
import MergeIcon from '@mui/icons-material/CallMerge';
import { useState } from 'react';
import { ConfirmDialog } from '@/components/ConfirmDialog';
import { ErrorState } from '@/components/States';
import { errorMessage } from '@/lib/http';
import { useAuth } from '@/stores/auth';
import { downloadFile } from '../../loadflow/api';
import { ClientGrid } from '../../loadflow/components/ClientGrid';
import { Pane } from '../../loadflow/components/ResultTabs';
import { fmt } from '../../loadflow/helpers';
import { useWhatIfMutations, useWhatIfStudies, type WhatIfStudyOut } from '../api';

export function StudiesPanel({ onOpen }: { onOpen: (s: WhatIfStudyOut) => void }) {
  const q = useWhatIfStudies();
  const m = useWhatIfMutations();
  const can = useAuth((s) => s.can('whatif:run'));
  const [sel, setSel] = useState<string[]>([]);
  const [dup, setDup] = useState<WhatIfStudyOut | null>(null);
  const [name, setName] = useState('');
  const [del, setDel] = useState<WhatIfStudyOut | null>(null);
  const [merge, setMerge] = useState(false);
  const [policy, setPolicy] = useState<'first' | 'last'>('last');
  const [menu, setMenu] = useState<{ el: HTMLElement; s: WhatIfStudyOut } | null>(null);
  const rows = q.data?.items ?? [];
  const same = sel.length >= 2 && new Set(rows.filter((r) => sel.includes(r.study_id)).map((r) => `${r.scope}|${r.scope_id}`)).size === 1;
  return (
    <Pane title="Saved what-if studies" sub="named sandbox scenarios — edits only, never actual network data" action={
      <Stack direction="row" spacing={1}>
        <Tooltip describeChild title={same ? '' : 'Select two or more studies of the same scope'}><span><Button size="small" startIcon={<MergeIcon />} disabled={!can || !same} onClick={() => { setMerge(true); setName(''); }}>Merge selected ({sel.length})</Button></span></Tooltip>
        <Chip size="small" label={`${q.data?.total ?? 0} studies`} />
      </Stack>
    }>
      {q.isError ? <ErrorState error={q.error} onRetry={() => q.refetch()} /> : (
        <ClientGrid rows={rows} getRowId={(x) => x.study_id} loading={q.isLoading} height={440} empty="No what-if studies yet — build a scenario and click “Save as study”." columns={[
          { field: 'sel', headerName: '', width: 52, sortable: false, renderCell: (p) => <Checkbox size="small" checked={sel.includes(p.row.study_id)} onChange={(e) => setSel(e.target.checked ? [...sel, p.row.study_id] : sel.filter((x) => x !== p.row.study_id))} inputProps={{ 'aria-label': `Select ${p.row.name}` }} /> },
          { field: 'name', headerName: 'Name', flex: 1, minWidth: 220 }, { field: 'scope', headerName: 'Scope', width: 190, valueGetter: (_v, r) => `${r.scope}${r.scope_id ? ' ' + r.scope_id : ''}` },
          { field: 'n_mods', headerName: 'Edits', width: 70, type: 'number' },
          { field: 'min_v', headerName: 'Min V base→scen', width: 160, sortable: false, valueGetter: (_v, r) => (r.summary ? `${fmt(r.summary.base.min_vm_pu, 3)} → ${fmt(r.summary.scenario.min_vm_pu, 3)}` : '–') },
          { field: 'tr', headerName: 'Max trafo % base→scen', width: 190, sortable: false, valueGetter: (_v, r) => (r.summary ? `${fmt(r.summary.base.max_trafo_loading_pct, 0)} → ${fmt(r.summary.scenario.max_trafo_loading_pct, 0)}` : '–') },
          { field: 'status', headerName: 'Status', width: 90 }, { field: 'created_by', headerName: 'By', width: 100 },
          { field: 'updated_at', headerName: 'Updated', width: 160, valueFormatter: (v: string) => new Date(v).toLocaleString() },
          { field: 'actions', headerName: '', width: 170, sortable: false, renderCell: (p) => (
            <Stack direction="row">
              <Tooltip title="Open in the builder"><IconButton size="small" aria-label={`Open ${p.row.name}`} onClick={() => onOpen(p.row)}><FolderOpenIcon fontSize="small" /></IconButton></Tooltip>
              <Tooltip title="Copy to a new named study"><span><IconButton size="small" disabled={!can} aria-label="Duplicate" onClick={() => { setDup(p.row); setName(`${p.row.name} (copy)`); }}><ContentCopyIcon fontSize="small" /></IconButton></span></Tooltip>
              <Tooltip title="Export / download"><IconButton size="small" aria-label="Export" onClick={(e) => setMenu({ el: e.currentTarget, s: p.row })}><DownloadIcon fontSize="small" /></IconButton></Tooltip>
              <Tooltip title="Delete"><span><IconButton size="small" color="error" disabled={!can} aria-label="Delete" onClick={() => setDel(p.row)}><DeleteOutlineIcon fontSize="small" /></IconButton></span></Tooltip>
            </Stack>
          ) },
        ]} />
      )}
      <Menu anchorEl={menu?.el} open={!!menu} onClose={() => setMenu(null)}>
        {['xlsx', 'pdf', 'csv'].map((f) => <MenuItem key={f} onClick={() => { const id = menu!.s.study_id; setMenu(null); void downloadFile(`/whatif/studies/${id}/export`, { format: f }); }}>Comparison report ({f.toUpperCase()})</MenuItem>)}
        <MenuItem onClick={() => { const id = menu!.s.study_id; setMenu(null); void downloadFile(`/whatif/studies/${id}/model`); }}>Scenario network model (JSON)</MenuItem>
      </Menu>
      <Dialog open={!!dup} onClose={() => setDup(null)} maxWidth="xs" fullWidth>
        <DialogTitle>Copy study</DialogTitle>
        <DialogContent><TextField autoFocus fullWidth size="small" label="Name of the copy" value={name} onChange={(e) => setName(e.target.value)} sx={{ mt: 1 }} />{m.duplicate.isError && <Alert severity="error" sx={{ mt: 1 }}>{errorMessage(m.duplicate.error)}</Alert>}</DialogContent>
        <DialogActions><Button onClick={() => setDup(null)}>Cancel</Button><Button variant="contained" disabled={!name.trim() || m.duplicate.isPending} onClick={() => m.duplicate.mutate({ id: dup!.study_id, name: name.trim() }, { onSuccess: () => setDup(null) })}>Copy</Button></DialogActions>
      </Dialog>
      <Dialog open={merge} onClose={() => setMerge(false)} maxWidth="sm" fullWidth>
        <DialogTitle>Merge {sel.length} studies</DialogTitle>
        <DialogContent>
          <Alert severity="info" sx={{ mb: 2 }}>Combines the edits of the selected studies (e.g. two engineers working on the same area) into a new study. Identical edits collapse; edits to the same target with different values are reported as conflicts and resolved by the policy below.</Alert>
          <TextField autoFocus fullWidth size="small" label="Name of the merged study" value={name} onChange={(e) => setName(e.target.value)} sx={{ mb: 2 }} />
          <ToggleButtonGroup exclusive size="small" value={policy} onChange={(_, v) => v && setPolicy(v)}><ToggleButton value="last">On conflict keep the later study</ToggleButton><ToggleButton value="first">Keep the earlier study</ToggleButton></ToggleButtonGroup>
          {m.merge.isError && <Alert severity="error" sx={{ mt: 2 }}>{errorMessage(m.merge.error)}</Alert>}
          {m.merge.data && <Alert severity={m.merge.data.merge.conflicts.length ? 'warning' : 'success'} sx={{ mt: 2 }}>Merged {m.merge.data.merge.n_input.join(' + ')} edits into {m.merge.data.merge.n_merged}; {m.merge.data.merge.conflicts.length} conflict(s) resolved.</Alert>}
        </DialogContent>
        <DialogActions><Button onClick={() => setMerge(false)}>Close</Button><Button variant="contained" disabled={!name.trim() || m.merge.isPending} onClick={() => m.merge.mutate({ study_ids: sel, name: name.trim(), policy })}>Merge</Button></DialogActions>
      </Dialog>
      <ConfirmDialog open={!!del} title="Delete what-if study?" danger confirmLabel="Delete" message={`“${del?.name}” and its baseline/scenario results will be deleted. Actual network data is not affected.`}
        onClose={() => setDel(null)} onConfirm={() => { m.remove.mutate(del!.study_id); setDel(null); }} />
      <Box sx={{ display: 'none' }} />
    </Pane>
  );
}
