import { Box, Button, Chip, Divider, Drawer, IconButton, Stack, TextField, Tooltip, Typography } from '@mui/material';
import CloseIcon from '@mui/icons-material/Close';
import CompareArrowsIcon from '@mui/icons-material/CompareArrows';
import RestoreIcon from '@mui/icons-material/Restore';
import SaveIcon from '@mui/icons-material/Save';
import FolderOpenIcon from '@mui/icons-material/FolderOpen';
import SyncIcon from '@mui/icons-material/Sync';
import { useState } from 'react';
import { ConfirmDialog } from '@/components/ConfirmDialog';
import { errorMessage } from '@/lib/http';
import { useAuth } from '@/stores/auth';
import { sldApi } from './api';
import { CompareDialog } from './CompareDialog';
import { ReviewDialog } from './ReviewDialog';
import { useSld } from './store';
import type { VersionMeta } from './types';

const STATUS_COLOR: Record<VersionMeta['status'], 'default' | 'success' | 'warning' | 'error' | 'info'> = { draft: 'default', pending_approval: 'warning', approved: 'success', rejected: 'error', superseded: 'info' };

/** Version management: save, load into the editor, compare, restore, submit for approval, review, regenerate from topology. */
export function VersionsPanel({ open, onClose, onReload }: { open: boolean; onClose: () => void; onReload: () => void }) {
  const s = useSld();
  const can = useAuth((a) => a.can);
  const user = useAuth((a) => a.user);
  const [comment, setComment] = useState('');
  const [cmp, setCmp] = useState<{ from: number; to: number } | null>(null);
  const [review, setReview] = useState<number | null>(null);
  const [regen, setRegen] = useState(false);
  const id = s.diagramId;
  if (id == null || !s.meta) return null;
  const published = s.meta.published_version;
  const edit = can('sld:edit');
  const save = async () => { const v = await s.saveVersion(comment); if (v) setComment(''); };
  const act = async (fn: () => Promise<unknown>, ok: string) => {
    try { await fn(); s.say('success', ok); await s.refreshVersions(); onReload(); } catch (e) { s.say('error', errorMessage(e)); }
  };
  return (
    <Drawer anchor="right" open={open} onClose={onClose} PaperProps={{ sx: { width: { xs: '100%', sm: 440 }, p: 2 } }}>
      <Stack direction="row" alignItems="center" sx={{ mb: 1 }}>
        <Typography variant="h6" sx={{ flex: 1 }}>Versions &amp; approval</Typography>
        <IconButton onClick={onClose} aria-label="Close versions"><CloseIcon /></IconButton>
      </Stack>
      {edit && (
        <Stack spacing={1} sx={{ mb: 1.5 }}>
          <TextField size="small" label="Version comment" value={comment} onChange={(e) => setComment(e.target.value)} placeholder="What changed and why" />
          <Stack direction="row" spacing={1}>
            <Button variant="contained" startIcon={<SaveIcon />} disabled={!s.dirty} onClick={() => void save()}>Save as new version</Button>
            {s.meta.scope_type !== 'custom' && <Tooltip title="Re-draw the diagram from the current network registry (new approved version)"><span><Button startIcon={<SyncIcon />} onClick={() => setRegen(true)}>Refresh from topology</Button></span></Tooltip>}
          </Stack>
          {!s.dirty && <Typography variant="caption" color="text.secondary">No unsaved edits.</Typography>}
        </Stack>
      )}
      <Divider sx={{ mb: 1 }} />
      <Box sx={{ overflowY: 'auto', flex: 1 }}>
        {s.versions.map((v) => {
          const mine = v.submitted_by === user?.username;
          return (
            <Box key={v.version} sx={{ border: 1, borderColor: v.version === published ? 'success.main' : 'divider', borderRadius: 1, p: 1, mb: 1 }}>
              <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap" useFlexGap>
                <Typography variant="subtitle2">v{v.version}</Typography>
                <Chip size="small" color={STATUS_COLOR[v.status]} label={v.status.replace('_', ' ')} />
                {v.version === published && <Chip size="small" color="success" variant="outlined" label="published baseline" />}
                {v.validation && <Chip size="small" variant="outlined" color={v.validation.valid ? 'default' : 'error'} label={v.validation.valid ? 'valid' : `${v.validation.errors} error(s)`} />}
                <Typography variant="caption" color="text.secondary" sx={{ ml: 'auto' }}>{new Date(v.created_at).toLocaleString()}</Typography>
              </Stack>
              <Typography variant="body2" sx={{ mt: 0.5 }}>{v.comment || <i>no comment</i>}</Typography>
              <Typography variant="caption" color="text.secondary">{v.author} · {v.source} · {v.node_count} elements · {v.edge_count} links{v.parent_version ? ` · from v${v.parent_version}` : ''}</Typography>
              <Stack direction="row" spacing={0.75} sx={{ mt: 0.75 }} flexWrap="wrap" useFlexGap>
                <Button size="small" startIcon={<CompareArrowsIcon />} onClick={() => setCmp({ from: v.version === published || published == null ? Math.max(1, v.version - 1) : published, to: v.version })} disabled={s.versions.length < 2}>Compare</Button>
                {edit && <Button size="small" startIcon={<FolderOpenIcon />} onClick={() => void s.openVersion(v.version).then(onClose)}>Load</Button>}
                {edit && <Button size="small" startIcon={<RestoreIcon />} onClick={() => void act(() => sldApi.restore(id, v.version), `Restored v${v.version} as a new version`)}>Restore</Button>}
                {edit && (v.status === 'draft' || v.status === 'rejected') && <Button size="small" variant="outlined" onClick={() => setReview(v.version)}>Submit…</Button>}
                {v.status === 'pending_approval' && <Button size="small" variant="outlined" color="warning" onClick={() => setReview(v.version)}>{can('sld:approve') ? 'Review…' : 'View request'}</Button>}
                {v.status === 'pending_approval' && edit && (mine || can('sld:approve')) && <Button size="small" onClick={() => void act(() => sldApi.withdraw(id, v.version), 'Submission withdrawn')}>Withdraw</Button>}
              </Stack>
            </Box>
          );
        })}
      </Box>
      {cmp && <CompareDialog open onClose={() => setCmp(null)} diagramId={id} initialFrom={cmp.from} initialTo={cmp.to} />}
      {review != null && <ReviewDialog open onClose={() => setReview(null)} diagramId={id} version={review} onDone={() => { void s.refreshVersions(); onReload(); }} />}
      <ConfirmDialog open={regen} title="Refresh from topology?" message="A new version is drawn from the current network registry (new automatic layout) and published as the baseline. Your manual layout stays available in the earlier versions." confirmLabel="Refresh"
        onConfirm={async () => { await sldApi.regenerate(id); s.say('success', 'Diagram refreshed from the network topology'); onReload(); }} onClose={() => setRegen(false)} />
    </Drawer>
  );
}
